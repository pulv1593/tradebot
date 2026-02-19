import os
import time
import csv
import requests
from datetime import datetime, date
from dotenv import load_dotenv

from report import format_full_report

load_dotenv()

WEBHOOK_TRADE = os.getenv("DISCORD_WEBHOOK_TRADE", "")
WEBHOOK_ALERT = os.getenv("DISCORD_WEBHOOK_ALERT", "")

POLL_SECONDS = int(os.getenv("POLL_SECONDS", "60"))
KILL_SWITCH_FILE = os.getenv("KILL_SWITCH_FILE", "STOP.txt")

UNIVERSE_REFRESH_SEC = int(os.getenv("UNIVERSE_REFRESH_SEC", "600"))
TOP_N = int(os.getenv("TOP_N", "10"))
COOLDOWN_SEC = int(os.getenv("COOLDOWN_SEC", str(15 * 60)))

FEE_RATE = float(os.getenv("FEE_RATE", "0.0005"))
ROUNDTRIP_FEE_RATE = FEE_RATE * 2

TP_PCT = float(os.getenv("TP_PCT", "1.2"))
SL_PCT = float(os.getenv("SL_PCT", "0.8"))

MIN_SCORE_PCT = float(os.getenv("MIN_SCORE_PCT", "0.25"))
MAX_SCORE_PCT = float(os.getenv("MAX_SCORE_PCT", "1.20"))

DAILY_MAX_LOSS_PCT = float(os.getenv("DAILY_MAX_LOSS_PCT", "2.0"))

TRADES_CSV = os.getenv("TRADES_CSV", "trades.csv")
SNAPSHOT_CSV = os.getenv("SNAPSHOT_CSV", "snapshots.csv")

REPORT_RECENT_N = int(os.getenv("REPORT_RECENT_N", "20"))
REPORT_LAST_DAYS = int(os.getenv("REPORT_LAST_DAYS", "7"))
REPORT_TOPK_SETTINGS = int(os.getenv("REPORT_TOPK_SETTINGS", "5"))

# 연속 손절 제한 + 쿨다운
MAX_CONSECUTIVE_SL = int(os.getenv("MAX_CONSECUTIVE_SL", "3"))
SL_COOLDOWN_SEC = int(os.getenv("SL_COOLDOWN_SEC", "3600"))  # 1시간

LAST_SENT: dict[tuple[str, str], float] = {}
session = requests.Session()


def _post(webhook: str, msg: str) -> None:
    if not webhook:
        return
    session.post(
        webhook,
        json={"content": msg},
        headers={"Content-Type": "application/json; charset=utf-8"},
        timeout=5,
    )


def trade(msg: str) -> None:
    _post(WEBHOOK_TRADE, msg)


def alert(msg: str) -> None:
    _post(WEBHOOK_ALERT, msg)


# -----------------------
# CSV logging
# -----------------------

def _ensure_csv_header(path: str, header: list[str]) -> None:
    if not os.path.exists(path):
        with open(path, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(header)


def log_trade(row: dict) -> None:
    header = [
        "ts_kst", "date_kst", "market", "reason",
        "entry_time_kst", "exit_time_kst",
        "entry_price", "exit_price",
        "net_pnl_pct", "hold_minutes",
        "fee_roundtrip_pct",
        "tp_pct", "sl_pct",
        "min_score_pct", "max_score_pct",
        "consecutive_sl", "sl_cooldown_sec",
    ]
    _ensure_csv_header(TRADES_CSV, header)
    with open(TRADES_CSV, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([row.get(h, "") for h in header])


def log_snapshot(row: dict) -> None:
    header = [
        "ts_kst", "date_kst", "holding", "market",
        "entry_price", "current_price", "net_pnl_pct",
        "top_markets", "consecutive_sl", "cooldown_active",
        "candidates_count", "best_market", "best_score_pct",
    ]
    _ensure_csv_header(SNAPSHOT_CSV, header)
    with open(SNAPSHOT_CSV, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([row.get(h, "") for h in header])


def now_kst_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_kst_str() -> str:
    return date.today().isoformat()


# -----------------------
# Upbit public REST
# -----------------------

def get_krw_markets() -> list[str]:
    url = "https://api.upbit.com/v1/market/all"
    r = session.get(url, params={"isDetails": "false"}, timeout=10)
    r.raise_for_status()
    return [m["market"] for m in r.json() if m["market"].startswith("KRW-")]


def get_tickers(markets: list[str]) -> list[dict]:
    url = "https://api.upbit.com/v1/ticker"
    r = session.get(url, params={"markets": ",".join(markets)}, timeout=10)
    r.raise_for_status()
    return r.json()


def get_ticker_one(market: str) -> dict:
    url = "https://api.upbit.com/v1/ticker"
    r = session.get(url, params={"markets": market}, timeout=10)
    r.raise_for_status()
    return r.json()[0]


def get_15m_candles(market: str, count: int = 50) -> list[dict]:
    url = "https://api.upbit.com/v1/candles/minutes/15"
    r = session.get(url, params={"market": market, "count": count}, timeout=10)
    r.raise_for_status()
    return list(reversed(r.json()))


# -----------------------
# Strategy: EMA20 + ranked strength
# -----------------------

def calculate_ema(prices: list[float], period: int = 20) -> float:
    k = 2 / (period + 1)
    ema = prices[0]
    for p in prices[1:]:
        ema = p * k + ema * (1 - k)
    return ema


def check_buy_signal_ranked(market: str) -> dict | None:
    candles = get_15m_candles(market, 50)
    closes = [c["trade_price"] for c in candles]
    if len(closes) < 20:
        return None

    ema20 = calculate_ema(closes, 20)
    price = closes[-1]

    if price <= ema20:
        return None

    score = (price - ema20) / ema20
    score_pct = score * 100.0

    if score_pct < MIN_SCORE_PCT:
        return None
    if score_pct > MAX_SCORE_PCT:
        return None

    return {
        "market": market,
        "price": price,
        "ema20": round(ema20, 2),
        "score": score,
        "score_pct": round(score_pct, 4),
    }


def should_send(market: str, action: str) -> bool:
    now = time.time()
    key = (market, action)
    last = LAST_SENT.get(key, 0)
    if now - last >= COOLDOWN_SEC:
        LAST_SENT[key] = now
        return True
    return False


# -----------------------
# Virtual position + stats
# -----------------------

position = {
    "holding": False,
    "market": None,
    "entry_price": None,
    "entry_time_kst": None,
    "entry_epoch": None,
}

stats = {
    "trades": 0,
    "wins": 0,
    "losses": 0,
    "realized_sum_pct_today": 0.0,
    "date_kst": today_kst_str(),
    "consecutive_sl": 0,
    "cooldown_until": 0.0,  # epoch
}


def net_pnl_pct(entry: float, current: float) -> float:
    gross = (current / entry) - 1.0
    net = gross - ROUNDTRIP_FEE_RATE
    return net * 100.0


def reset_position():
    position["holding"] = False
    position["market"] = None
    position["entry_price"] = None
    position["entry_time_kst"] = None
    position["entry_epoch"] = None


def rollover_if_new_day():
    d = today_kst_str()
    if stats["date_kst"] != d:
        stats["date_kst"] = d
        stats["realized_sum_pct_today"] = 0.0
        stats["trades"] = 0
        stats["wins"] = 0
        stats["losses"] = 0
        stats["consecutive_sl"] = 0
        stats["cooldown_until"] = 0.0
        alert(f"📅 날짜 변경 감지 → 일일 통계/연속SL 리셋: {d}")


def daily_loss_guard() -> bool:
    if stats["realized_sum_pct_today"] <= -abs(DAILY_MAX_LOSS_PCT):
        alert(
            f"🛑 일일 손실 제한 도달(DRY RUN): {stats['realized_sum_pct_today']:.3f}% "
            f"(limit -{DAILY_MAX_LOSS_PCT:.2f}%) → 봇 중단"
        )
        return True
    return False


def cooldown_active(now: float) -> bool:
    return now < float(stats["cooldown_until"])


def maybe_send_full_report():
    text = format_full_report(
        TRADES_CSV,
        recent_n=REPORT_RECENT_N,
        last_days=REPORT_LAST_DAYS,
        top_k_settings=REPORT_TOPK_SETTINGS,
    )
    if text:
        print(text)
        alert(text)


def run():
    trade(
        "🚀 전략 봇 시작 (DRY RUN | RANKED + filters + TP/SL + CSV + reports + SL-streak-guard)\n"
        f"poll={POLL_SECONDS}s | top={TOP_N} | universe_refresh={UNIVERSE_REFRESH_SEC}s | cooldown={COOLDOWN_SEC}s\n"
        f"fee_roundtrip≈{ROUNDTRIP_FEE_RATE*100:.2f}% | TP={TP_PCT:.2f}% | SL=-{SL_PCT:.2f}% | daily_max_loss=-{DAILY_MAX_LOSS_PCT:.2f}%\n"
        f"strength filter: MIN_SCORE_PCT={MIN_SCORE_PCT:.2f}% | MAX_SCORE_PCT={MAX_SCORE_PCT:.2f}%\n"
        f"SL streak: max={MAX_CONSECUTIVE_SL} | cooldown={SL_COOLDOWN_SEC}s"
    )

    top_markets: list[str] = []
    next_universe_refresh = 0.0

    while True:
        try:
            if os.path.exists(KILL_SWITCH_FILE):
                alert(f"🛑 KILL SWITCH 감지: {KILL_SWITCH_FILE} 존재 → 봇 종료")
                break

            rollover_if_new_day()
            if daily_loss_guard():
                break

            now = time.time()

            # Universe refresh
            if now >= next_universe_refresh or not top_markets:
                all_krw = get_krw_markets()
                tickers = get_tickers(all_krw)
                tickers.sort(key=lambda x: x.get("acc_trade_price_24h", 0), reverse=True)
                top_markets = [t["market"] for t in tickers[:TOP_N]]
                next_universe_refresh = now + UNIVERSE_REFRESH_SEC
                trade("📌 Universe 갱신: " + ", ".join(top_markets))

            # HOLDING: TP/SL
            if position["holding"]:
                m = position["market"]
                t = get_ticker_one(m)
                cur = float(t["trade_price"])
                entry = float(position["entry_price"])

                pnl = net_pnl_pct(entry, cur)
                print(f"[HOLDING] {m} entry={entry} cur={cur} net_pnl≈{pnl:.3f}% (fees included)")

                log_snapshot({
                    "ts_kst": now_kst_str(),
                    "date_kst": today_kst_str(),
                    "holding": True,
                    "market": m,
                    "entry_price": entry,
                    "current_price": cur,
                    "net_pnl_pct": f"{pnl:.6f}",
                    "top_markets": "|".join(top_markets),
                    "consecutive_sl": stats["consecutive_sl"],
                    "cooldown_active": cooldown_active(now),
                    "candidates_count": "",
                    "best_market": "",
                    "best_score_pct": "",
                })

                reason = None
                if pnl >= TP_PCT:
                    reason = "TP"
                elif pnl <= -SL_PCT:
                    reason = "SL"

                if reason:
                    exit_time = now_kst_str()
                    hold_min = int((time.time() - float(position["entry_epoch"])) / 60)

                    stats["trades"] += 1
                    if reason == "TP":
                        stats["wins"] += 1
                        stats["consecutive_sl"] = 0
                    else:
                        stats["losses"] += 1
                        stats["consecutive_sl"] += 1

                    stats["realized_sum_pct_today"] += pnl

                    cooldown_msg = ""
                    if reason == "SL" and stats["consecutive_sl"] >= MAX_CONSECUTIVE_SL:
                        stats["cooldown_until"] = time.time() + SL_COOLDOWN_SEC
                        cooldown_msg = f"\n🧊 연속 SL {stats['consecutive_sl']}회 → {SL_COOLDOWN_SEC}s 휴식 시작"

                    trade(
                        f"{'🟩' if reason=='TP' else '🟥'} VIRTUAL SELL ({reason})\n"
                        f"{m}\n"
                        f"진입: {entry} → 청산: {cur}\n"
                        f"실현 net_pnl≈{pnl:.3f}% (수수료 포함)\n"
                        f"오늘 누적≈{stats['realized_sum_pct_today']:.3f}% | "
                        f"trades={stats['trades']} W={stats['wins']} L={stats['losses']}\n"
                        f"연속 SL={stats['consecutive_sl']}"
                        f"{cooldown_msg}"
                    )

                    log_trade({
                        "ts_kst": exit_time,
                        "date_kst": today_kst_str(),
                        "market": m,
                        "reason": reason,
                        "entry_time_kst": position["entry_time_kst"],
                        "exit_time_kst": exit_time,
                        "entry_price": entry,
                        "exit_price": cur,
                        "net_pnl_pct": f"{pnl:.6f}",
                        "hold_minutes": hold_min,
                        "fee_roundtrip_pct": f"{ROUNDTRIP_FEE_RATE*100:.3f}",
                        "tp_pct": f"{TP_PCT:.3f}",
                        "sl_pct": f"{SL_PCT:.3f}",
                        "min_score_pct": f"{MIN_SCORE_PCT:.3f}",
                        "max_score_pct": f"{MAX_SCORE_PCT:.3f}",
                        "consecutive_sl": stats["consecutive_sl"],
                        "sl_cooldown_sec": SL_COOLDOWN_SEC,
                    })

                    # 청산 후 리포트 자동 전송
                    maybe_send_full_report()

                    reset_position()

                time.sleep(POLL_SECONDS)
                continue

            # NOT HOLDING: ranked scan (쿨다운 중에도 관찰은 계속, 진입만 막음)
            candidates = []
            for m in top_markets:
                sig = check_buy_signal_ranked(m)
                if sig:
                    candidates.append(sig)

            found = max(candidates, key=lambda x: x["score"]) if candidates else None
            cd = cooldown_active(now)

            # 스냅샷(후보/최상 후보 기록)
            log_snapshot({
                "ts_kst": now_kst_str(),
                "date_kst": today_kst_str(),
                "holding": False,
                "market": "",
                "entry_price": "",
                "current_price": "",
                "net_pnl_pct": "",
                "top_markets": "|".join(top_markets),
                "consecutive_sl": stats["consecutive_sl"],
                "cooldown_active": cd,
                "candidates_count": len(candidates),
                "best_market": (found["market"] if found else ""),
                "best_score_pct": (found["score_pct"] if found else ""),
            })

            if found:
                m = found["market"]

                if cd:
                    remaining = int(stats["cooldown_until"] - now)
                    print(f"[COOLDOWN] 진입 스킵 (남은 {remaining}s) | best={m} score={found['score_pct']}% | 후보 {len(candidates)}/{len(top_markets)}")
                else:
                    if should_send(m, "BUY"):
                        position["holding"] = True
                        position["market"] = m
                        position["entry_price"] = found["price"]
                        position["entry_time_kst"] = now_kst_str()
                        position["entry_epoch"] = time.time()

                        trade(
                            "🟢 VIRTUAL BUY (DRY RUN | RANKED)\n"
                            f"{m}\n"
                            f"진입가: {found['price']} | EMA20: {found['ema20']}\n"
                            f"강도(score): {found['score_pct']}% (EMA 괴리율)\n"
                            f"필터: {MIN_SCORE_PCT:.2f}% ≤ score ≤ {MAX_SCORE_PCT:.2f}% | 후보수: {len(candidates)}/{len(top_markets)}\n"
                            f"TP={TP_PCT:.2f}% | SL=-{SL_PCT:.2f}% | 수수료(왕복): {ROUNDTRIP_FEE_RATE*100:.2f}%\n"
                            f"연속 SL={stats['consecutive_sl']}"
                        )
            else:
                if cd:
                    remaining = int(stats["cooldown_until"] - now)
                    print(f"[COOLDOWN] 진입 스킵 (남은 {remaining}s) | 후보 0")
                else:
                    print("신호 없음(후보 0)")

        except Exception as e:
            alert(f"⚠️ 예외: {type(e).__name__}: {e}")

        time.sleep(POLL_SECONDS)

    alert("🛑 tradebot 종료")


if __name__ == "__main__":
    run()

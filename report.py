import csv
import os
from dataclasses import dataclass
from datetime import date
from typing import Optional, List, Dict, Any, Tuple


@dataclass
class Report:
    total: int
    wins: int
    losses: int
    win_rate: float
    avg_win: float
    avg_loss: float
    expectancy: float
    avg_hold_min: float
    sum_pnl: float
    sum_pnl_today: float
    recent_n: int
    recent_sum_pnl: float
    recent_win_rate: float


def _to_float(x: str, default: float = 0.0) -> float:
    try:
        return float(x)
    except Exception:
        return default


def _to_int(x: str, default: int = 0) -> int:
    try:
        return int(float(x))
    except Exception:
        return default


def load_trades(trades_csv: str) -> List[Dict[str, Any]]:
    if not os.path.exists(trades_csv):
        return []
    with open(trades_csv, "r", newline="", encoding="utf-8") as f:
        r = csv.DictReader(f)
        return list(r)


def summarize(trades: List[Dict[str, Any]], recent_n: int = 20) -> Optional[Report]:
    if not trades:
        return None

    for t in trades:
        t["net_pnl_pct_f"] = _to_float(t.get("net_pnl_pct", "0"))
        t["hold_minutes_i"] = _to_int(t.get("hold_minutes", "0"))
        t["date_kst"] = t.get("date_kst", "")

    total = len(trades)
    wins = sum(1 for t in trades if t["net_pnl_pct_f"] > 0)
    losses = total - wins
    win_rate = (wins / total) * 100.0 if total else 0.0

    win_vals = [t["net_pnl_pct_f"] for t in trades if t["net_pnl_pct_f"] > 0]
    loss_vals = [t["net_pnl_pct_f"] for t in trades if t["net_pnl_pct_f"] <= 0]

    avg_win = sum(win_vals) / len(win_vals) if win_vals else 0.0
    avg_loss = sum(loss_vals) / len(loss_vals) if loss_vals else 0.0  # negative/0

    expectancy = ((wins / total) * avg_win + (losses / total) * avg_loss) if total else 0.0

    holds = [t["hold_minutes_i"] for t in trades]
    avg_hold_min = sum(holds) / len(holds) if holds else 0.0

    sum_pnl = sum(t["net_pnl_pct_f"] for t in trades)

    today = date.today().isoformat()
    sum_pnl_today = sum(t["net_pnl_pct_f"] for t in trades if t.get("date_kst") == today)

    rn = min(recent_n, total)
    recent = trades[-rn:]
    recent_sum_pnl = sum(t["net_pnl_pct_f"] for t in recent)
    recent_wins = sum(1 for t in recent if t["net_pnl_pct_f"] > 0)
    recent_win_rate = (recent_wins / rn) * 100.0 if rn else 0.0

    return Report(
        total=total,
        wins=wins,
        losses=losses,
        win_rate=win_rate,
        avg_win=avg_win,
        avg_loss=avg_loss,
        expectancy=expectancy,
        avg_hold_min=avg_hold_min,
        sum_pnl=sum_pnl,
        sum_pnl_today=sum_pnl_today,
        recent_n=rn,
        recent_sum_pnl=recent_sum_pnl,
        recent_win_rate=recent_win_rate,
    )


def daily_summary(trades: List[Dict[str, Any]], last_days: int = 7) -> str:
    if not trades:
        return "📅 일자별 요약: 데이터 없음"

    by_date: Dict[str, Dict[str, Any]] = {}
    for t in trades:
        d = t.get("date_kst", "")
        pnl = _to_float(t.get("net_pnl_pct", "0"))
        hold = _to_int(t.get("hold_minutes", "0"))
        if d not in by_date:
            by_date[d] = {"n": 0, "wins": 0, "sum": 0.0, "hold_sum": 0}
        by_date[d]["n"] += 1
        by_date[d]["wins"] += 1 if pnl > 0 else 0
        by_date[d]["sum"] += pnl
        by_date[d]["hold_sum"] += hold

    dates = sorted(by_date.keys())
    dates = dates[-min(last_days, len(dates)):]  # 최근 N일만

    lines = ["📅 일자별 요약(최근 {}일)".format(len(dates))]
    for d in dates:
        n = by_date[d]["n"]
        wins = by_date[d]["wins"]
        win_rate = (wins / n) * 100.0 if n else 0.0
        s = by_date[d]["sum"]
        avg_hold = (by_date[d]["hold_sum"] / n) if n else 0.0
        lines.append(f"- {d}: n={n}, 승률={win_rate:.1f}%, 합={s:.3f}%, 평균보유={avg_hold:.1f}분")
    return "\n".join(lines)


def settings_summary(trades: List[Dict[str, Any]], top_k: int = 5) -> str:
    if not trades:
        return "🧪 설정별 요약: 데이터 없음"

    by_set: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for t in trades:
        tp = str(t.get("tp_pct", "")).strip()
        sl = str(t.get("sl_pct", "")).strip()
        key = (tp, sl)
        pnl = _to_float(t.get("net_pnl_pct", "0"))
        if key not in by_set:
            by_set[key] = {"n": 0, "wins": 0, "sum": 0.0, "win_sum": 0.0, "loss_sum": 0.0, "win_n": 0, "loss_n": 0}
        st = by_set[key]
        st["n"] += 1
        st["sum"] += pnl
        if pnl > 0:
            st["wins"] += 1
            st["win_sum"] += pnl
            st["win_n"] += 1
        else:
            st["loss_sum"] += pnl
            st["loss_n"] += 1

    rows = []
    for (tp, sl), st in by_set.items():
        n = st["n"]
        wins = st["wins"]
        win_rate = (wins / n) * 100.0 if n else 0.0
        avg_win = (st["win_sum"] / st["win_n"]) if st["win_n"] else 0.0
        avg_loss = (st["loss_sum"] / st["loss_n"]) if st["loss_n"] else 0.0
        expectancy = (wins / n) * avg_win + ((n - wins) / n) * avg_loss if n else 0.0
        rows.append((st["sum"], f"TP={tp}%/SL=-{sl}%", n, win_rate, expectancy, avg_win, avg_loss))

    rows.sort(key=lambda x: x[0], reverse=True)
    rows = rows[:min(top_k, len(rows))]

    lines = ["🧪 설정별 요약(상위 {})".format(len(rows))]
    for total_sum, label, n, win_rate, exp, avg_win, avg_loss in rows:
        lines.append(
            f"- {label}: n={n}, 승률={win_rate:.1f}%, 합={total_sum:.3f}%, 기대값={exp:.3f}%/trade "
            f"(avg_win={avg_win:.3f} avg_loss={avg_loss:.3f})"
        )
    return "\n".join(lines)


def format_report(rep: Report) -> str:
    return (
        "📊 DRY RUN 리포트(trades.csv)\n"
        f"- 총 거래: {rep.total} | 승: {rep.wins} | 패: {rep.losses} | 승률: {rep.win_rate:.1f}%\n"
        f"- 평균익절: {rep.avg_win:.3f}% | 평균손절: {rep.avg_loss:.3f}% | 기대값(간이): {rep.expectancy:.3f}%/trade\n"
        f"- 평균 보유시간: {rep.avg_hold_min:.1f}분\n"
        f"- 누적 실현합: {rep.sum_pnl:.3f}% | 오늘: {rep.sum_pnl_today:.3f}%\n"
        f"- 최근 {rep.recent_n}건: {rep.recent_sum_pnl:.3f}% | 승률: {rep.recent_win_rate:.1f}%"
    )


def format_full_report(trades_csv: str, recent_n: int = 20, last_days: int = 7, top_k_settings: int = 5) -> Optional[str]:
    trades = load_trades(trades_csv)
    rep = summarize(trades, recent_n=recent_n)
    if not rep:
        return None
    parts = [
        format_report(rep),
        daily_summary(trades, last_days=last_days),
        settings_summary(trades, top_k=top_k_settings),
    ]
    return "\n\n".join(parts)


if __name__ == "__main__":
    text = format_full_report("trades.csv", recent_n=20, last_days=7, top_k_settings=5)
    if not text:
        print("trades.csv 데이터가 없습니다.")
    else:
        print(text)

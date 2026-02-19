import requests

def get_krw_markets():
    url = "https://api.upbit.com/v1/market/all"
    r = requests.get(url, params={"isDetails": "false"}, timeout=10)
    r.raise_for_status()
    markets = r.json()
    return [m["market"] for m in markets if m["market"].startswith("KRW-")]

def get_tickers(markets: list[str]):
    url = "https://api.upbit.com/v1/ticker"
    # 업비트는 markets를 콤마로 연결해서 보냄
    r = requests.get(url, params={"markets": ",".join(markets)}, timeout=10)
    r.raise_for_status()
    return r.json()

def top_by_acc_trade_price_24h(n=10):
    mkts = get_krw_markets()
    tickers = get_tickers(mkts)
    # acc_trade_price_24h: 24시간 누적 거래대금(원화 기준)
    tickers.sort(key=lambda x: x.get("acc_trade_price_24h", 0), reverse=True)
    return tickers[:n]

if __name__ == "__main__":
    top10 = top_by_acc_trade_price_24h(10)
    for t in top10:
        print(t["market"], int(t["acc_trade_price_24h"]))

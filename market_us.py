"""
KIS 해외주식(미국) 시세·잔고·주문.
통합증거금 가정 — 원화 예수금으로 자동 환전 매수.
"""
import os
import datetime as dt
from zoneinfo import ZoneInfo

import requests
import pandas as pd

from config import KIS_BASE_URL, KIS_ACCOUNT, KIS_AC_CODE
from kis_auth import kiwoom_headers

# 미국 거래소 코드 (시세용): NAS=나스닥, NYS=뉴욕, AMS=아멕스
EXCD_LIST = ["NAS", "NYS", "AMS"]
# 주문용 거래소 코드
ORD_EXCG = {"NAS": "NASD", "NYS": "NYSE", "AMS": "AMEX"}

# 종목→거래소 캐시 (시세 조회 성공한 거래소 기억)
_excd_cache: dict[str, str] = {}

US_MAX_USD = float(os.environ.get("US_MAX_USD", "300"))   # 1회 매수 상한($)


def _detect_excd(symbol: str) -> str | None:
    """종목이 상장된 거래소 코드 탐지 (캐시)."""
    if symbol in _excd_cache:
        return _excd_cache[symbol]
    for excd in EXCD_LIST:
        try:
            p = _price_raw(symbol, excd)
            if p > 0:
                _excd_cache[symbol] = excd
                return excd
        except Exception:
            continue
    return None


def _price_raw(symbol: str, excd: str) -> float:
    url = f"{KIS_BASE_URL}/uapi/overseas-price/v1/quotations/price"
    params = {"AUTH": "", "EXCD": excd, "SYMB": symbol}
    js = requests.get(url, headers=kiwoom_headers("HHDFS00000300"),
                      params=params, timeout=10).json()
    out = js.get("output") or {}
    return float(out.get("last") or 0)


def get_price_us(symbol: str) -> float:
    excd = _detect_excd(symbol)
    if not excd:
        raise ValueError(f"{symbol} 거래소 탐지 실패")
    price = _price_raw(symbol, excd)
    if price <= 0:
        raise ValueError(f"{symbol} 시세 없음")
    return price


def get_minute_candle_us(symbol: str, nmin: int = 1,
                         cnt: int = 120) -> pd.DataFrame:
    """미국주식 분봉 조회."""
    excd = _detect_excd(symbol)
    if not excd:
        raise ValueError(f"{symbol} 거래소 탐지 실패")
    url = f"{KIS_BASE_URL}/uapi/overseas-price/v1/quotations/inquire-time-itemchartprice"
    params = {
        "AUTH": "", "EXCD": excd, "SYMB": symbol,
        "NMIN": str(nmin), "PINC": "1",
        "NEXT": "", "NREC": str(min(cnt, 120)),
        "FILL": "", "KEYB": "",
    }
    js = requests.get(url, headers=kiwoom_headers("HHDFS76950200"),
                      params=params, timeout=10).json()
    if js.get("rt_cd") != "0" or not js.get("output2"):
        raise ValueError(f"{symbol} 분봉 없음 | {js.get('msg1')}")

    df = pd.DataFrame(js["output2"])
    df[["open", "high", "low", "last"]] = \
        df[["open", "high", "low", "last"]].astype(float)
    df["datetime"] = pd.to_datetime(df["xymd"] + df["xhms"],
                                    format="%Y%m%d%H%M%S")
    df = df.rename(columns={"last": "close", "evol": "volume"})
    return (df[["datetime", "open", "high", "low", "close", "volume"]]
            .set_index("datetime").sort_index())


def get_balance_us() -> dict:
    """미국주식 잔고. {'positions':[{'ticker','name','qty','avg','price','value'}]}"""
    url = f"{KIS_BASE_URL}/uapi/overseas-stock/v1/trading/inquire-balance"
    params = {
        "CANO": KIS_ACCOUNT, "ACNT_PRDT_CD": KIS_AC_CODE,
        "OVRS_EXCG_CD": "NASD",     # NASD=미국전체 조회
        "TR_CRCY_CD": "USD",
        "CTX_AREA_FK200": "", "CTX_AREA_NK200": "",
    }
    js = requests.get(url, headers=kiwoom_headers("TTTS3012R"),
                      params=params, timeout=10).json()
    if js.get("rt_cd") != "0":
        raise RuntimeError(f"US balance error ➜ {js.get('msg1')}")

    positions = []
    for d in js.get("output1", []):
        qty = int(float(d.get("ovrs_cblc_qty", "0")))
        if qty == 0:
            continue
        avg   = float(d.get("pchs_avg_pric", "0"))
        price = float(d.get("now_pric2", "0"))
        positions.append({
            "ticker": d.get("ovrs_pdno", "").strip(),
            "name":   d.get("ovrs_item_name", "").strip(),
            "qty":    qty,
            "avg":    avg,
            "price":  price,
            "value":  qty * price,
        })
    return {"positions": positions}


def order_us(side: str, symbol: str, qty: int, price: float) -> bool:
    """미국주식 지정가 주문 (시장가 미지원 → 현재가 ±1% 지정가)."""
    from sheets import log_trade, alert

    if os.environ.get("TRADING_ENABLED", "true").strip().lower() in ("false", "off", "0", "no"):
        alert(f"[정지중] US {symbol} {side.upper()} 주문 차단", level="INFO")
        return False

    excd = _detect_excd(symbol)
    if not excd:
        alert(f"US 주문실패 {symbol}: 거래소 탐지 실패", level="ERROR")
        return False

    # 체결 확률을 위해 매수는 +1%, 매도는 -1% 지정가
    limit = round(price * (1.01 if side == "buy" else 0.99), 2)

    url = f"{KIS_BASE_URL}/uapi/overseas-stock/v1/trading/order"
    tr_id = "TTTT1002U" if side == "buy" else "TTTT1006U"
    payload = {
        "CANO": KIS_ACCOUNT, "ACNT_PRDT_CD": KIS_AC_CODE,
        "OVRS_EXCG_CD": ORD_EXCG[excd],
        "PDNO": symbol,
        "ORD_QTY": str(qty),
        "OVRS_ORD_UNPR": f"{limit:.2f}",
        "ORD_SVR_DVSN_CD": "0",
        "ORD_DVSN": "00",           # 지정가
    }
    res = requests.post(url, headers=kiwoom_headers(tr_id),
                        json=payload, timeout=10).json()

    log_trade([dt.datetime.now(ZoneInfo("Asia/Seoul")).isoformat(),
               symbol, f"US_{side}", qty,
               res.get("rt_cd"), res.get("msg1")])

    if res.get("rt_cd") != "0":
        alert(f"US 주문실패 {symbol}: {res.get('msg1')}",
              level="ERROR", critical=True)
        return False
    alert(f"🇺🇸 {symbol} {side.upper()} {qty}주 @ ${limit} 주문완료")
    return True


def is_us_market_open(now_kst: dt.datetime) -> bool:
    """미국 정규장 여부 (미 동부시간 09:30~16:00)."""
    et = now_kst.astimezone(ZoneInfo("America/New_York"))
    if et.weekday() >= 5:
        return False
    t = et.time()
    return dt.time(9, 30) <= t < dt.time(16, 0)

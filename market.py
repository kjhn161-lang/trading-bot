"""
KIS API 시세·잔고·주문 함수 모음.
"""
import datetime as dt
import time
from zoneinfo import ZoneInfo
import requests
import pandas as pd


def _get_with_retry(url, tr_id, params, timeout=10, tries=4):
    """KIS 조회 GET — '초당 거래건수 초과' 등 일시 오류 시 backoff 재시도."""
    last = {}
    for i in range(tries):
        try:
            last = requests.get(url, headers=kiwoom_headers(tr_id),
                                params=params, timeout=timeout).json()
        except Exception:
            time.sleep(0.7 * (i + 1)); continue
        if last.get("rt_cd") == "0":
            return last
        msg = last.get("msg1", "")
        if "초당" in msg or "거래건수" in msg:   # rate limit → 대기 후 재시도
            time.sleep(0.7 * (i + 1)); continue
        return last   # 다른 오류는 즉시 반환
    return last
from config import KIS_BASE_URL, KIS_ACCOUNT, KIS_AC_CODE
from kis_auth import kiwoom_headers


# ── 현재가 ───────────────────────────────────────────
def get_price(ticker: str) -> float:
    url = f"{KIS_BASE_URL}/uapi/domestic-stock/v1/quotations/inquire-price"
    params = {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": ticker}
    res = requests.get(url, headers=kiwoom_headers("FHKST01010100"),
                       params=params, timeout=10).json()
    return float(res["output"]["stck_prpr"])


# ── 1분봉 ────────────────────────────────────────────
def get_minute_candle(ticker: str,
                      start: dt.datetime,
                      cnt: int = 300) -> pd.DataFrame:
    url = f"{KIS_BASE_URL}/uapi/domestic-stock/v1/quotations/inquire-time-itemchartprice"
    params = {
        "FID_COND_MRKT_DIV_CODE": "J",
        "FID_INPUT_ISCD":         ticker,
        # 한국시간 현재 시각 기준 과거 분봉 조회 (서버는 UTC라 now()를 쓰면 장전 시각이 됨)
        "FID_INPUT_HOUR_1":       dt.datetime.now(ZoneInfo("Asia/Seoul")).strftime("%H%M%S"),
        "FID_PW_DATA_INCU_YN":    "N",
        "FID_ETC_CLS_CODE":       "",
    }
    # KIS 서버 간헐 5xx 대비 최대 3회 재시도
    import time as _time
    last_err = None
    for attempt in range(3):
        try:
            r = requests.get(url, headers=kiwoom_headers("FHKST03010200"),
                             params=params, timeout=10)
            if r.status_code >= 500:
                raise requests.HTTPError(f"{r.status_code} Server Error")
            r.raise_for_status()
            break
        except (requests.HTTPError, requests.RequestException) as e:
            last_err = e
            if attempt < 2:
                _time.sleep(1)
    else:
        raise last_err
    js = r.json()
    if js.get("rt_cd") != "0" or not js.get("output2"):
        raise ValueError(f"{ticker} 분봉 없음 | {js.get('msg1')}")

    df = pd.DataFrame(js["output2"])
    df[["stck_oprc","stck_hgpr","stck_lwpr","stck_prpr"]] = \
        df[["stck_oprc","stck_hgpr","stck_lwpr","stck_prpr"]].astype(float)
    df["datetime"] = pd.to_datetime(
        df["stck_bsop_date"] + df["stck_cntg_hour"], format="%Y%m%d%H%M%S")
    df = df.rename(columns={
        "stck_oprc": "open", "stck_hgpr": "high",
        "stck_lwpr": "low",  "stck_prpr": "close",
        "cntg_vol":  "volume",
    })
    return (df[["datetime","open","high","low","close","volume"]]
            .set_index("datetime").sort_index())


# ── 종목명 조회 (네이버, 캐시) ───────────────────────
_name_cache: dict[str, str] = {}


def get_stock_name(code: str) -> str:
    """6자리 코드 → 종목명. 실패 시 코드 그대로 반환."""
    code = str(code).strip()
    if code in _name_cache:
        return _name_cache[code]
    try:
        r = requests.get(f"https://m.stock.naver.com/api/stock/{code}/basic",
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
        name = (r.json() or {}).get("stockName") or code
    except Exception:
        name = code
    _name_cache[code] = name
    return name


def get_stock_names(codes) -> dict:
    """여러 코드 → {code: name} (캐시 우선)."""
    return {c: get_stock_name(c) for c in codes}


# ── 일봉 (스윙용) ────────────────────────────────────
def get_daily_candle(ticker: str, days: int = 100) -> pd.DataFrame:
    """최근 일봉 조회 (스윙 트레이딩용)."""
    end = dt.datetime.now(ZoneInfo("Asia/Seoul"))
    start = end - dt.timedelta(days=days * 2 + 10)   # 휴장일 감안 여유
    url = f"{KIS_BASE_URL}/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice"
    params = {
        "FID_COND_MRKT_DIV_CODE": "J",
        "FID_INPUT_ISCD":         ticker,
        "FID_INPUT_DATE_1":       start.strftime("%Y%m%d"),
        "FID_INPUT_DATE_2":       end.strftime("%Y%m%d"),
        "FID_PERIOD_DIV_CODE":    "D",      # D=일 W=주 M=월
        "FID_ORG_ADJ_PRC":        "0",      # 0=수정주가
    }
    r = requests.get(url, headers=kiwoom_headers("FHKST03010100"),
                     params=params, timeout=10)
    r.raise_for_status()
    js = r.json()
    if js.get("rt_cd") != "0" or not js.get("output2"):
        raise ValueError(f"{ticker} 일봉 없음 | {js.get('msg1')}")
    df = pd.DataFrame([d for d in js["output2"] if d.get("stck_clpr")])
    df[["stck_oprc", "stck_hgpr", "stck_lwpr", "stck_clpr"]] = \
        df[["stck_oprc", "stck_hgpr", "stck_lwpr", "stck_clpr"]].astype(float)
    df["datetime"] = pd.to_datetime(df["stck_bsop_date"], format="%Y%m%d")
    df = df.rename(columns={
        "stck_oprc": "open", "stck_hgpr": "high",
        "stck_lwpr": "low", "stck_clpr": "close",
        "acml_vol": "volume",
    })
    return (df[["datetime", "open", "high", "low", "close", "volume"]]
            .set_index("datetime").sort_index().tail(days))


# ── 잔고 조회 ────────────────────────────────────────
def get_balance(account: str = KIS_ACCOUNT,
                code: str = KIS_AC_CODE) -> list[dict]:
    url = f"{KIS_BASE_URL}/uapi/domestic-stock/v1/trading/inquire-balance"
    params = {
        "CANO": account, "ACNT_PRDT_CD": code,
        "AFHR_FLPR_YN": "N", "OFL_YN": "",
        "INQR_DVSN": "02", "UNPR_DVSN": "01",
        "PRCS_DVSN": "01", "FUND_STTL_ICLD_YN": "N",
        "FNCG_AMT_AUTO_RDPT_YN": "N",
        "CTX_AREA_FK100": "", "CTX_AREA_NK100": "",
    }
    js = _get_with_retry(url, "TTTC8434R", params)
    if js.get("rt_cd") != "0":
        raise RuntimeError(f"balance error ➜ {js.get('msg1')}")
    return [
        {"ticker": d["pdno"].strip(),
         "name":   d.get("prdt_name", "").strip(),
         "qty":    int(d["hldg_qty"]),
         "avg":    float(d["pchs_avg_pric"])}
        for d in js["output1"]
    ]


def get_portfolio_snapshot(account: str = KIS_ACCOUNT,
                           code: str = KIS_AC_CODE) -> dict:
    url = f"{KIS_BASE_URL}/uapi/domestic-stock/v1/trading/inquire-balance"
    params = {
        "CANO": account, "ACNT_PRDT_CD": code,
        "AFHR_FLPR_YN": "N", "OFL_YN": "",
        "INQR_DVSN": "02", "UNPR_DVSN": "01",
        "PRCS_DVSN": "01", "FUND_STTL_ICLD_YN": "N",
        "FNCG_AMT_AUTO_RDPT_YN": "N",
        "CTX_AREA_FK100": "", "CTX_AREA_NK100": "",
    }
    js = _get_with_retry(url, "TTTC8434R", params)
    if js.get("rt_cd") != "0":
        raise RuntimeError(f"balance error ➜ {js.get('msg1')}")

    out2 = js["output2"][0]
    # D+2 예수금(결제 반영) 우선, 없으면 예수금총액
    cash = float(out2.get("prvs_rcdl_excc_amt") or out2.get("dnca_tot_amt") or 0)
    positions_list, equity_val = [], 0.0
    for d in js["output1"]:
        qty = int(d["hldg_qty"])
        if qty == 0:
            continue
        price = float(d["prpr"])
        val   = qty * price
        equity_val += val
        positions_list.append({
            "ticker": d["pdno"], "qty": qty,
            "name": d.get("prdt_name", "").strip(),
            "price": price, "value": val,
            "avg": float(d["pchs_avg_pric"]),
        })
    # 총평가금액: API 제공값(tot_evlu_amt) 우선 — T+2 이중계산 방지
    total = float(out2.get("tot_evlu_amt") or 0)
    if total <= 0:
        total = cash + equity_val
    return {"cash": cash, "positions": positions_list,
            "total_val": total}


# ── 실제 매수가능금액 조회 ───────────────────────────
def get_orderable_cash(ticker: str = "005930") -> float:
    """
    KIS 매수가능조회(inquire-psbl-order) → 실제 주문가능현금(원).
    예수금이 아니라 '지금 당장 매수에 쓸 수 있는 돈'. 실패 시 -1.
    """
    url = f"{KIS_BASE_URL}/uapi/domestic-stock/v1/trading/inquire-psbl-order"
    params = {
        "CANO": KIS_ACCOUNT, "ACNT_PRDT_CD": KIS_AC_CODE,
        "PDNO": ticker, "ORD_UNPR": "0",
        "ORD_DVSN": "01",              # 시장가 기준 조회
        "CMA_EVLU_AMT_ICLD_YN": "N",
        "OVRS_ICLD_YN": "N",
    }
    try:
        js = _get_with_retry(url, "TTTC8908R", params)
        if js.get("rt_cd") != "0":
            return -1
        out = js.get("output") or {}
        # nrcvb_buy_amt(미수없는 매수금액) 우선, 없으면 ord_psbl_cash
        return float(out.get("nrcvb_buy_amt") or out.get("ord_psbl_cash") or 0)
    except Exception:
        return -1


# ── 시장가 주문 ──────────────────────────────────────
def order_market(side: str, ticker: str, qty: int,
                 account_no: str = KIS_ACCOUNT,
                 prod_code: str = KIS_AC_CODE) -> bool:
    import os, datetime as dt
    from sheets import log_trade, alert

    # 매매 일시정지 스위치 (명확히 false/off/0 일 때만 차단. 공백·미설정=켜짐)
    if os.environ.get("TRADING_ENABLED", "true").strip().lower() in ("false", "off", "0", "no"):
        alert(f"[정지중] {ticker} {side.upper()} {qty}주 주문 차단", level="INFO")
        return False

    url = f"{KIS_BASE_URL}/uapi/domestic-stock/v1/trading/order-cash"
    payload = {
        "CANO": account_no, "ACNT_PRDT_CD": prod_code,
        "PDNO": ticker, "ORD_DVSN": "03",
        "ORD_QTY": str(qty), "ORD_UNPR": "0",
    }
    # 매수 TTTC0802U / 매도 TTTC0801U — tr_id가 다르다!
    tr_id = "TTTC0802U" if side.lower() == "buy" else "TTTC0801U"
    res = requests.post(url, headers=kiwoom_headers(tr_id),
                        json=payload, timeout=10).json()

    log_trade([dt.datetime.now(ZoneInfo("Asia/Seoul")).isoformat(),
               ticker, side, qty,
               res.get("rt_cd"), res.get("msg1")])

    if res.get("rt_cd") != "0":
        alert(f"주문실패 {ticker}: {res.get('msg1')}", level="ERROR", critical=True)
        return False

    alert(f"{ticker} {side.upper()} {qty}주 주문완료", level="INFO")

    # 매도 체결 시 학습 저널에 결과 기록 (진입가 대비 수익률)
    if side.lower() == "sell":
        try:
            from journal import record_close
            record_close(ticker, get_price(ticker))
        except Exception:
            pass
    return True


# ── 거래량 상위 종목 스크리닝 (종목 탐색용) ────────────
def get_volume_leaders(market: str = "J", top_n: int = 20) -> list[dict]:
    """거래량 상위 종목 [{'ticker','name'}] 반환. market='J'(코스피) 'Q'(코스닥)"""
    url = f"{KIS_BASE_URL}/uapi/domestic-stock/v1/quotations/volume-rank"
    params = {
        "FID_COND_MRKT_DIV_CODE": market,
        "FID_COND_SCR_DIV_CODE":  "20171",
        "FID_INPUT_ISCD":         "0000",
        "FID_DIV_CLS_CODE":       "0",
        "FID_BLNG_CLS_CODE":      "0",
        "FID_TRGT_CLS_CODE":      "111111111",
        "FID_TRGT_EXLS_CLS_CODE": "000000",
        "FID_INPUT_PRICE_1":      "",
        "FID_INPUT_PRICE_2":      "",
        "FID_VOL_CNT":            "",
        "FID_INPUT_DATE_1":       "",
    }
    r = requests.get(url, headers=kiwoom_headers("FHPST01710000"),
                     params=params, timeout=10)
    r.raise_for_status()
    js = r.json()
    if js.get("rt_cd") != "0":
        return []
    return [{"ticker": d["stck_shrn_iscd"],
             "name": d.get("hts_kor_isnm", "").strip()}
            for d in js.get("output", [])[:top_n]]

"""
주문 배치 처리 및 리스크 관리.
"""
import json
from collections import defaultdict
from config import KIS_ACCOUNT, KIS_AC_CODE, DEFAULT_STOP_PCT, DEFAULT_TAKE_PCT
from market import (get_price, get_balance, get_portfolio_snapshot,
                    order_market, get_orderable_cash)
from sheets import alert, update_portfolio_sheet, get_manual_tickers


def get_portfolio_value() -> float:
    return get_portfolio_snapshot()["total_val"]


def get_position_value(ticker: str) -> float:
    snap = get_portfolio_snapshot()
    for p in snap["positions"]:
        if p["ticker"] == ticker:
            return p["value"]
    return 0.0


def check_risk_exit(stop_pct: float = DEFAULT_STOP_PCT,
                    tp_pct: float = DEFAULT_TAKE_PCT):
    """손절·익절 검사 후 기준 충족 시 전량 매도."""
    try:
        bal = get_balance()
    except RuntimeError as e:
        alert(f"잔고 조회 실패: {e}", level="WARN")
        return

    import time
    # 스윙·수동 보유 종목은 단타가 청산하지 않음
    try:
        from swing import get_swing_tickers
        swing_set = get_swing_tickers()
    except Exception:
        swing_set = set()
    manual_set = get_manual_tickers()

    prices = {}
    for pos in bal:
        time.sleep(0.3)   # KIS 초당 호출 제한 보호
        ticker, qty, avg = pos["ticker"], pos["qty"], pos["avg"]
        if qty == 0 or ticker in swing_set or ticker in manual_set:
            continue
        try:
            cur = get_price(ticker)
            prices[ticker] = cur
        except Exception:
            continue
        pnl = (cur / avg - 1) * 100
        if pnl <= stop_pct or pnl >= tp_pct:
            tag = "손절" if pnl <= stop_pct else "익절"
            alert(f"{ticker} {tag} → 전량 매도 ({pnl:.2f}%)", critical=True)
            try:
                order_market("sell", ticker, qty)
            except Exception as e:
                alert(f"{ticker} 청산 실패: {e}", level="ERROR", critical=True)

    # Portfolio 시트 갱신 (앞서 조회한 잔고·가격 재활용 — 중복 호출 제거)
    try:
        update_portfolio_sheet(bal, prices)
    except Exception:
        pass


def liquidate_all(include_manual: bool = True) -> bool:
    """
    보유 종목 전량 시장가 매도 (청산).
    include_manual=True 면 수동관리(H열)·스윙 종목까지 전부 매도.
    반환: 청산 시도 완료 여부
    """
    import time
    try:
        bal = get_balance()
    except Exception as e:
        alert(f"[청산] 잔고 조회 실패: {e}", level="ERROR", critical=True)
        return False

    targets = [p for p in bal if p["qty"] > 0]
    if not targets:
        alert("[청산] 보유 종목 없음 — 청산 완료", critical=True)
        return True

    if not include_manual:
        skip = get_manual_tickers()
        targets = [p for p in targets if p["ticker"] not in skip]

    alert(f"[청산] 전량 매도 시작: {[p['ticker'] for p in targets]}",
          critical=True)
    ok = True
    for p in targets:
        time.sleep(0.6)   # KIS 초당 호출 제한 보호
        if not order_market("sell", p["ticker"], p["qty"]):
            ok = False
            alert(f"[청산] {p['ticker']} 매도 실패", level="ERROR", critical=True)
    alert("[청산] 전량 매도 주문 완료" if ok else "[청산] 일부 매도 실패 — 확인 필요",
          critical=True)
    return ok


def process_order_batch(orders: list[dict] | str,
                        max_pct: float = 0.20,
                        sources: dict | None = None):
    """
    GPT가 반환한 주문 리스트를 실행.
    max_pct: 종목당 포트폴리오 최대 비율
    sources: {ticker: '리딩방'/'박세익VIP'/'트레이딩뷰'} — 학습 저널 소스 태깅
    """
    import time
    sources = sources or {}

    if isinstance(orders, str):
        orders = json.loads(orders)

    # 잔고는 배치 시작 시 1회만 조회 (KIS 초당 호출 제한 보호)
    snap         = get_portfolio_snapshot()
    port_total   = snap["total_val"]
    pos_val      = {p["ticker"]: p["value"] for p in snap["positions"]}
    held_qty     = {p["ticker"]: p["qty"] for p in snap["positions"]}
    # 실제 매수가능금액(주문가능현금) 우선. 조회 실패 시 예수금으로 폴백
    cash_left    = get_orderable_cash()
    if cash_left < 0:
        cash_left = snap["cash"]
    pending_val  = defaultdict(float)
    try:
        from swing import get_swing_tickers
        swing_set = get_swing_tickers()
    except Exception:
        swing_set = set()
    manual_set = get_manual_tickers()

    # 예수금이 최소 매수금 미만이면 매수 주문은 아예 건너뜀 (토큰·API 낭비 방지)
    MIN_CASH = 50000
    skip_buys = cash_left <= MIN_CASH
    if skip_buys:
        alert(f"예수금 {cash_left:,.0f}원 ≤ {MIN_CASH:,}원 → 매수 스킵", level="INFO")

    for od in orders:
        side   = od.get("side", "").lower()
        ticker = od.get("ticker", "")
        qty    = int(od.get("qty", 0))

        if side not in ("buy", "sell") or not ticker or qty <= 0:
            alert(f"잘못된 주문 형식 ➜ {od}", level="WARN")
            continue

        if side == "buy" and skip_buys:
            continue   # 현금 부족 → 매수 주문 자체를 던지지 않음

        time.sleep(0.5)   # KIS 초당 거래건수 제한 보호

        if ticker in swing_set:
            alert(f"{ticker} 스윙 보유 종목 → 단타 주문 스킵", level="INFO")
            continue

        if ticker in manual_set:
            alert(f"{ticker} 수동 관리 종목 → 봇 주문 스킵", level="INFO")
            continue

        if side == "sell":
            # 보유하지 않은 종목은 매도 시도 자체를 안 함 (헛주문 방지)
            owned = held_qty.get(ticker, 0)
            if owned <= 0:
                alert(f"{ticker} 미보유 → 매도 스킵", level="INFO")
                continue
            order_market("sell", ticker, min(qty, owned))
            continue

        # 매수: 포지션 한도 + 잔여 현금 둘 다 충족할 때만
        cur_val   = pos_val.get(ticker, 0.0)
        allow_max = port_total * max_pct
        price     = get_price(ticker)
        need_val  = qty * price

        # 1) 포지션 한도(MAX_PCT) 체크
        if cur_val + pending_val[ticker] + need_val > allow_max:
            qty = int((allow_max - cur_val - pending_val[ticker]) // price)
        # 2) 잔여 현금 체크
        if qty > 0 and qty * price > cash_left:
            qty = int(cash_left // price)
        if qty <= 0:
            alert(f"{ticker} 한도/현금 부족 → 매수 스킵", level="INFO")
            continue
        need_val = qty * price

        if order_market("buy", ticker, qty):
            pending_val[ticker] += need_val
            cash_left -= need_val
            try:
                from journal import record_open
                record_open(ticker, "", sources.get(ticker, "지표GPT"),
                            price, qty)
            except Exception:
                pass
        else:
            # 매수 실패(대개 자금 부족) → 이후 매수 시도 중단 (헛주문 방지)
            skip_buys = True
            alert("매수 실패 → 이번 배치 나머지 매수 중단", level="INFO")

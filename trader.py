"""
주문 배치 처리 및 리스크 관리.
"""
import json
from collections import defaultdict
from config import KIS_ACCOUNT, KIS_AC_CODE, DEFAULT_STOP_PCT, DEFAULT_TAKE_PCT
from market import get_price, get_balance, get_portfolio_snapshot, order_market
from sheets import alert, update_portfolio_sheet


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
    # 스윙 보유 종목은 단타가 청산하지 않음
    try:
        from swing import get_swing_tickers
        swing_set = get_swing_tickers()
    except Exception:
        swing_set = set()

    prices = {}
    for pos in bal:
        time.sleep(0.3)   # KIS 초당 호출 제한 보호
        ticker, qty, avg = pos["ticker"], pos["qty"], pos["avg"]
        if qty == 0 or ticker in swing_set:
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

    # Portfolio 시트 갱신 (수집한 가격 재활용)
    try:
        bal_fresh = get_balance()
        update_portfolio_sheet(bal_fresh, prices)
    except Exception:
        pass


def process_order_batch(orders: list[dict] | str,
                        max_pct: float = 0.20):
    """
    GPT가 반환한 주문 리스트를 실행.
    max_pct: 종목당 포트폴리오 최대 비율
    """
    import time

    if isinstance(orders, str):
        orders = json.loads(orders)

    # 잔고는 배치 시작 시 1회만 조회 (KIS 초당 호출 제한 보호)
    snap         = get_portfolio_snapshot()
    port_total   = snap["total_val"]
    pos_val      = {p["ticker"]: p["value"] for p in snap["positions"]}
    pending_val  = defaultdict(float)
    try:
        from swing import get_swing_tickers
        swing_set = get_swing_tickers()
    except Exception:
        swing_set = set()

    for od in orders:
        time.sleep(0.5)   # KIS 초당 거래건수 제한 보호
        side   = od.get("side", "").lower()
        ticker = od.get("ticker", "")
        qty    = int(od.get("qty", 0))

        if side not in ("buy", "sell") or not ticker or qty <= 0:
            alert(f"잘못된 주문 형식 ➜ {od}", level="WARN")
            continue

        if ticker in swing_set:
            alert(f"{ticker} 스윙 보유 종목 → 단타 주문 스킵", level="INFO")
            continue

        if side == "sell":
            order_market("sell", ticker, qty)
            continue

        # 매수 한도 체크
        cur_val   = pos_val.get(ticker, 0.0)
        allow_max = port_total * max_pct
        price     = get_price(ticker)
        need_val  = qty * price
        total_after = cur_val + pending_val[ticker] + need_val

        if total_after > allow_max:
            avail_qty = int((allow_max - cur_val - pending_val[ticker]) // price)
            if avail_qty <= 0:
                alert(f"{ticker} 한도 초과 → 매수 스킵", level="INFO")
                continue
            alert(f"{ticker} 수량 조정 → {avail_qty}주 (한도 {max_pct*100:.0f}%)")
            qty      = avail_qty
            need_val = qty * price

        if order_market("buy", ticker, qty):
            pending_val[ticker] += need_val

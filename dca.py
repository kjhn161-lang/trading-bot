"""
월 적립식 자동매수 (DCA).
매달 지정일 이후 첫 거래일에 지정 금액으로 지수 ETF 를 매수. 절대 매도 안 함.
재배포로 인한 이중 매수는 DCA 시트(마지막 매수 월) 로 방지.

환경변수:
  DCA_MODE=true
  DCA_TICKER=069500     # 기본 KODEX200
  DCA_AMOUNT=200000     # 1회 매수 금액(원)
  DCA_DAY=1             # 매월 이 날짜(이후 첫 거래일)에 매수
"""
import os
import datetime as dt
from zoneinfo import ZoneInfo

from market import get_price, get_orderable_cash, order_market
from sheets import _get_or_create_ws, _retry, alert

DCA_TICKER = os.environ.get("DCA_TICKER", "069500").strip()
DCA_AMOUNT = float(os.environ.get("DCA_AMOUNT", "200000"))
DCA_DAY    = int(os.environ.get("DCA_DAY", "1"))

DCA_WS = "DCA"
HEADER = ["Date", "Ticker", "Qty", "Price", "Amount"]
_ready = False
_mem_last_month = None       # 메모리 캐시 (프로세스 내 이중매수 방지)


def _ws():
    global _ready
    ws = _get_or_create_ws(DCA_WS, rows=1000, cols=len(HEADER))
    if not _ready:
        _retry(ws.update, values=[HEADER], range_name="A1")
        _retry(ws.freeze, rows=1)
        _ready = True
    return ws


def _last_bought_month():
    """마지막 매수 '연-월'(YYYY-MM). 없으면 None."""
    global _mem_last_month
    if _mem_last_month:
        return _mem_last_month
    try:
        rows = _retry(_ws().get_all_values)[1:]
        months = [r[0][:7] for r in rows if r and len(r[0]) >= 7]
        _mem_last_month = max(months) if months else None
    except Exception:
        pass
    return _mem_last_month


def run_dca(now: dt.datetime):
    """이번 달 적립을 아직 안 했고 조건이 맞으면 1회 매수."""
    global _mem_last_month
    ym = now.strftime("%Y-%m")
    if now.day < DCA_DAY:
        return
    if _last_bought_month() == ym:
        return

    try:
        price = get_price(DCA_TICKER)
    except Exception as e:
        alert(f"[적립] {DCA_TICKER} 시세 실패: {e}", level="WARN")
        return
    if price <= 0:
        return

    # 매수 가능 현금 확인
    cash = get_orderable_cash(DCA_TICKER)
    if cash < 0:
        cash = DCA_AMOUNT      # 조회 실패 시 목표금액 가정
    budget = min(DCA_AMOUNT, cash)
    qty = int(budget // price)
    if qty <= 0:
        alert(f"[적립] 예수금 부족({cash:,.0f}원) → 이번 달 적립 보류", level="WARN")
        return

    if order_market("buy", DCA_TICKER, qty):
        _mem_last_month = ym
        try:
            _retry(_ws().append_row,
                   [now.strftime("%Y-%m-%d %H:%M"), DCA_TICKER, qty,
                    round(price), round(qty * price)],
                   value_input_option="USER_ENTERED")
        except Exception:
            pass
        try:
            from notify import send_telegram
            send_telegram(
                f"💰 월 적립 매수 완료\n{DCA_TICKER} {qty}주 "
                f"@ {price:,.0f}원 (약 {qty*price:,.0f}원)\n※ 적립 원칙: 팔지 않고 계속 모읍니다.")
        except Exception:
            pass
        alert(f"[적립] {DCA_TICKER} {qty}주 매수 완료 ({ym})", level="INFO",
              critical=True)

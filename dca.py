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
import os, re, json
import datetime as dt
import requests
from zoneinfo import ZoneInfo

from market import get_price, get_orderable_cash, order_market
from sheets import _get_or_create_ws, _retry, alert

DCA_TICKER = os.environ.get("DCA_TICKER", "069500").strip()
DCA_AMOUNT = float(os.environ.get("DCA_AMOUNT", "200000"))
DCA_DAY    = int(os.environ.get("DCA_DAY", "1"))
# 알림 전용 모드: true 면 실제 주문 없이 텔레그램 알림만 (ISA 수동매수용)
DCA_ALERT_ONLY = os.environ.get("DCA_ALERT_ONLY", "false").lower() == "true"

# ── B: 하락 구간 추가매수 ────────────────────────────
# 고점 대비 하락률(%) 구간들. 각 구간 첫 통과 시 DIP_AMOUNT 매수
DIP_LEVELS = [int(x) for x in
              os.environ.get("DIP_LEVELS", "30,40,50,60").split(",") if x.strip()]
DIP_AMOUNT = float(os.environ.get("DIP_AMOUNT", "250000"))
# 고점 산정 기준일 수(거래일). 이 기간 최고가를 '고점'으로 봄
DIP_PEAK_DAYS = int(os.environ.get("DIP_PEAK_DAYS", "250"))

DCA_WS = "DCA"
HEADER = ["Date", "Ticker", "Qty", "Price", "Amount", "Type"]
_ready = False
_mem_last_month = None       # 메모리 캐시 (프로세스 내 이중매수 방지)
_mem_dip_done: set = set()   # 이미 매수한 하락 구간 (예: {30,40})


def _ws():
    global _ready
    ws = _get_or_create_ws(DCA_WS, rows=1000, cols=len(HEADER))
    if not _ready:
        _retry(ws.update, values=[HEADER], range_name="A1")
        _retry(ws.freeze, rows=1)
        _ready = True
    return ws


def _load_history():
    """DCA 시트에서 마지막 매수월·완료된 하락구간 로드 (1회)."""
    global _mem_last_month, _mem_dip_done
    try:
        rows = _retry(_ws().get_all_values)[1:]
        months = [r[0][:7] for r in rows if r and len(r[0]) >= 7]
        if months:
            _mem_last_month = max(months)
        for r in rows:
            if len(r) >= 6 and r[5].startswith("하락"):
                m = re.search(r"-(\d+)%", r[5])
                if m:
                    _mem_dip_done.add(int(m.group(1)))
    except Exception:
        pass


def _recent_peak(code: str, days: int) -> float:
    """네이버 일봉에서 최근 days 거래일의 최고 종가(고점)."""
    end = dt.date.today()
    start = end - dt.timedelta(days=days * 2)
    url = (f"https://api.finance.naver.com/siseJson.naver?symbol={code}"
           f"&requestType=1&startTime={start:%Y%m%d}&endTime={end:%Y%m%d}"
           f"&timeframe=day")
    try:
        rows = json.loads(requests.get(
            url, headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
            .text.replace("'", '"'))
        closes = [float(r[4]) for r in rows[1:]]
        return max(closes[-days:]) if closes else 0
    except Exception:
        return 0


def _stock_name():
    from market import get_stock_names
    try:
        return get_stock_names([DCA_TICKER]).get(DCA_TICKER, DCA_TICKER)
    except Exception:
        return DCA_TICKER


def _buy(now, amount, buy_type):
    """공통 매수. 알림전용 모드면 주문 없이 텔레그램 안내만 하고 성공 처리."""
    try:
        price = get_price(DCA_TICKER)
    except Exception as e:
        alert(f"[적립] {DCA_TICKER} 시세 실패: {e}", level="WARN")
        return None
    if price <= 0:
        return None

    # ── 알림 전용 (ISA 수동매수) ──
    if DCA_ALERT_ONLY:
        est_qty = int(amount // price)
        try:
            from notify import send_telegram
            send_telegram(
                f"🔔 [{buy_type}] 매수 타이밍입니다\n"
                f"{_stock_name()}({DCA_TICKER}) 현재가 {price:,.0f}원\n"
                f"→ ISA 계좌에서 약 {amount:,.0f}원(≈{est_qty}주) 직접 매수하세요.\n"
                f"※ 팔지 말고 계속 모으는 게 원칙!")
        except Exception:
            pass
        try:
            _retry(_ws().append_row,
                   [now.strftime("%Y-%m-%d %H:%M"), DCA_TICKER, est_qty,
                    round(price), round(est_qty * price), buy_type + "(알림)"],
                   value_input_option="USER_ENTERED")
        except Exception:
            pass
        alert(f"[적립] {buy_type} 알림 발송 (수동매수)", level="INFO")
        return (est_qty, price)

    cash = get_orderable_cash(DCA_TICKER)
    if cash < 0:
        cash = amount
    qty = int(min(amount, cash) // price)
    if qty <= 0:
        alert(f"[적립] 예수금 부족({cash:,.0f}원) → {buy_type} 보류", level="WARN")
        return None
    if not order_market("buy", DCA_TICKER, qty):
        return None
    try:
        _retry(_ws().append_row,
               [now.strftime("%Y-%m-%d %H:%M"), DCA_TICKER, qty,
                round(price), round(qty * price), buy_type],
               value_input_option="USER_ENTERED")
    except Exception:
        pass
    try:
        from notify import send_telegram
        send_telegram(
            f"💰 {buy_type} 매수 완료\n{DCA_TICKER} {qty}주 @ {price:,.0f}원 "
            f"(약 {qty*price:,.0f}원)\n※ 팔지 않고 계속 모읍니다.")
    except Exception:
        pass
    alert(f"[적립] {buy_type} {DCA_TICKER} {qty}주 매수 완료", level="INFO",
          critical=True)
    return (qty, price)


def run_dca(now: dt.datetime):
    """A(월 적립) + B(하락 구간 추가매수)."""
    global _mem_last_month, _mem_dip_done
    if _mem_last_month is None and not _mem_dip_done:
        _load_history()

    # ── A. 월 적립 (매월 DCA_DAY 이후 1회) ──
    ym = now.strftime("%Y-%m")
    if now.day >= DCA_DAY and _mem_last_month != ym:
        if _buy(now, DCA_AMOUNT, "월적립"):
            _mem_last_month = ym

    # ── B. 하락 구간 추가매수 (고점 대비 -X% 첫 통과 시) ──
    if DIP_LEVELS:
        peak = _recent_peak(DCA_TICKER, DIP_PEAK_DAYS)
        if peak > 0:
            try:
                cur = get_price(DCA_TICKER)
            except Exception:
                cur = 0
            if cur > 0:
                drop = (cur / peak - 1) * 100   # 음수
                # 조건을 만족하는 가장 깊은(아직 안 산) 구간 1개만 이번에 매수
                for lvl in sorted(DIP_LEVELS):
                    if drop <= -lvl and lvl not in _mem_dip_done:
                        if _buy(now, DIP_AMOUNT, f"하락-{lvl}%"):
                            _mem_dip_done.add(lvl)
                        break

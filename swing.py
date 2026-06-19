"""
스윙 트레이딩 모듈 (단타와 분리).
- 일봉 + 기술적 지표 + 재무/애널리스트 데이터로 GPT가 판단
- 보유는 'SwingBook' 시트로 단타와 분리 추적 (서로 청산 안 함)
- 하루 1회(장 초반) 판단, 수일~수주 보유
- 손절/익절은 단타보다 넓게 (SWING_STOP/SWING_TAKE)
"""
import os, json, re, ast
import datetime as dt
from zoneinfo import ZoneInfo

import gspread

from config import OPENAI_API_KEY, OPENAI_MODEL, SPREAD_ID
from market import get_price, get_daily_candle, get_portfolio_snapshot, order_market
from indicators import add_indicators, latest_record
from fundamentals import fundamentals_summary
from sheets import alert, _get_or_create_ws, _retry

from openai import OpenAI
_client = OpenAI(api_key=OPENAI_API_KEY)

SWING_BUDGET = float(os.environ.get("SWING_BUDGET", "1000000"))  # 스윙 총 한도(원)
SWING_STOP   = float(os.environ.get("SWING_STOP", "-12"))        # 손절(%)
SWING_TAKE   = float(os.environ.get("SWING_TAKE", "30"))         # 익절(%)
SWING_MAX_POS = int(os.environ.get("SWING_MAX_POS", "5"))        # 동시 보유 종목 수
BOOK_WS = "SwingBook"
BOOK_HEADER = ["Ticker", "Name", "Qty", "Entry", "EntryDate", "Note"]


_book_ready = False


def _book_ws():
    global _book_ready
    ws = _get_or_create_ws(BOOK_WS, rows=200, cols=len(BOOK_HEADER))
    if not _book_ready:
        _retry(ws.update, values=[BOOK_HEADER], range_name="A1")
        _retry(ws.freeze, rows=1)
        _book_ready = True
    return ws


# read_book 캐시 (분당 호출 줄이기 — 단타 risk-exit가 매분 호출)
_book_cache = None
_book_cache_ts = 0.0


def read_book() -> list[dict]:
    """현재 스윙 보유 목록 (30초 캐시)."""
    global _book_cache, _book_cache_ts
    import time as _t
    if _book_cache is not None and _t.time() - _book_cache_ts < 30:
        return _book_cache
    try:
        rows = _retry(_book_ws().get_all_values)[1:]
    except Exception:
        return _book_cache or []
    book = []
    for r in rows:
        if len(r) >= 5 and r[0].strip():
            book.append({"ticker": r[0].strip(), "name": r[1],
                         "qty": int(r[2] or 0), "entry": float(r[3] or 0),
                         "date": r[4], "note": r[5] if len(r) > 5 else ""})
    _book_cache = book
    _book_cache_ts = _t.time()
    return book


def get_swing_tickers() -> set:
    """단타 루프가 건드리면 안 되는 스윙 보유 종목."""
    return {b["ticker"] for b in read_book()}


def _write_book(book: list[dict]):
    global _book_cache, _book_cache_ts
    ws = _book_ws()
    _retry(ws.batch_clear, ["A2:F200"])
    if book:
        rows = [[b["ticker"], b["name"], b["qty"], b["entry"],
                 b["date"], b.get("note", "")] for b in book]
        _retry(ws.update, values=rows, range_name=f"A2:F{1+len(rows)}",
               value_input_option="RAW")
    import time as _t
    _book_cache = book
    _book_cache_ts = _t.time()


def _add_to_book(ticker, name, qty, entry, note):
    book = read_book()
    for b in book:
        if b["ticker"] == ticker:   # 추가 매수 → 평단 갱신
            tot = b["qty"] + qty
            b["entry"] = (b["entry"] * b["qty"] + entry * qty) / tot
            b["qty"] = tot
            _write_book(book)
            return
    book.append({"ticker": ticker, "name": name, "qty": qty, "entry": entry,
                 "date": dt.datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d"),
                 "note": note})
    _write_book(book)


def _remove_from_book(ticker):
    _write_book([b for b in read_book() if b["ticker"] != ticker])


def check_swing_exits():
    """스윙 보유 손절/익절 검사 → 청산."""
    for b in read_book():
        if b["entry"] <= 0:
            continue
        try:
            cur = get_price(b["ticker"])
        except Exception:
            continue
        pnl = (cur / b["entry"] - 1) * 100
        if pnl <= SWING_STOP or pnl >= SWING_TAKE:
            tag = "손절" if pnl <= SWING_STOP else "익절"
            alert(f"[스윙] {b['ticker']} {tag} → 전량 매도 ({pnl:.2f}%)",
                  critical=True)
            if order_market("sell", b["ticker"], b["qty"]):
                _remove_from_book(b["ticker"])


def _swing_pool(param_ws) -> list[str]:
    """Param 시트 E6:E = 스윙 후보 종목."""
    return [c[0].strip() for c in param_ws.get("E6:E") if c and c[0].strip()]


def run_swing_cycle(param_ws):
    """하루 1회 호출: 후보 분석 → GPT 판단 → 매매 → 북 갱신."""
    check_swing_exits()

    pool = _swing_pool(param_ws)
    if not pool:
        return
    alert(f"[스윙] 분석 시작: {pool}", level="INFO")

    payload = []
    for tk in pool:
        try:
            df = add_indicators(get_daily_candle(tk, 120))
            rec = latest_record(tk, df)
        except Exception as e:
            alert(f"[스윙] {tk} 일봉 실패: {e}", level="WARN")
            continue
        rec["fundamentals"] = fundamentals_summary(tk)
        payload.append(rec)

    if not payload:
        return

    book = read_book()
    held = {b["ticker"]: b for b in book}
    guidelines = [c[0] for c in param_ws.get("D7:D") if c]

    prompt = f"""
너는 스윙 트레이딩(수일~수주 보유) 전문가야. 일봉 지표와 재무·애널리스트 데이터를 보고 판단해.
보유 가능 종목 수는 최대 {SWING_MAX_POS}개, 스윙 총 예산은 {SWING_BUDGET:,.0f}원이야.

현재 스윙 보유: {json.dumps([{k: b[k] for k in ('ticker','qty','entry')} for b in book], ensure_ascii=False)}

종목별 데이터(일봉 지표 + fundamentals):
{json.dumps(payload, ensure_ascii=False)}

매매 지침: {guidelines}

재무가 부실(적자 지속, 부채비율 과다)하거나 고평가(목표주가 하회 여력 없음)면 매수하지 마.
저평가 + 실적 성장 + 일봉 추세 양호한 종목을 우선 매수해.
응답은 반드시 아래 JSON 배열만 (마크다운 금지):
[{{"side":"BUY","ticker":"005930","qty":3}}, {{"side":"SELL","ticker":"000660","qty":2}}]
관망이면 []
"""
    try:
        chat = _client.chat.completions.create(
            model=OPENAI_MODEL, messages=[{"role": "user", "content": prompt}])
        txt = re.sub(r"```[^\n]*\n|\n```", "",
                     (chat.choices[0].message.content or "").strip()).strip()
        orders = json.loads(txt)
    except Exception:
        try:
            orders = ast.literal_eval(txt)
        except Exception:
            orders = []

    if not orders:
        alert("[스윙] 관망 – 주문 없음", level="INFO")
        return

    # 예산·종목수 체크
    snap = get_portfolio_snapshot()
    swing_used = sum(b["entry"] * b["qty"] for b in book)

    for od in orders:
        side = od.get("side", "").lower()
        tk   = str(od.get("ticker", "")).strip()
        qty  = int(od.get("qty", 0))
        if side not in ("buy", "sell") or not tk or qty <= 0:
            continue

        if side == "sell":
            if tk in held:
                sell_qty = min(qty, held[tk]["qty"])
                if order_market("sell", tk, sell_qty):
                    rem = held[tk]["qty"] - sell_qty
                    if rem <= 0:
                        _remove_from_book(tk)
                    else:
                        held[tk]["qty"] = rem
                        _write_book(list(held.values()))
            continue

        # 매수
        if tk not in held and len(held) >= SWING_MAX_POS:
            alert(f"[스윙] 종목수 한도({SWING_MAX_POS}) → {tk} 매수 스킵", level="INFO")
            continue
        try:
            price = get_price(tk)
        except Exception:
            continue
        need = price * qty
        if swing_used + need > SWING_BUDGET:
            avail = int((SWING_BUDGET - swing_used) // price)
            if avail <= 0:
                alert(f"[스윙] 예산 초과 → {tk} 매수 스킵", level="INFO")
                continue
            qty, need = avail, price * avail
        if qty <= 0:
            continue
        name = next((p.get("name", "") for p in payload
                     if p["ticker"] == tk), "")
        if order_market("buy", tk, qty):
            _add_to_book(tk, name, qty, price, od.get("note", "swing"))
            swing_used += need
            held[tk] = {"ticker": tk, "qty": qty, "entry": price}

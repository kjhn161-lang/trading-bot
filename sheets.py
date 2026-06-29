"""
Google Sheets 연동.
service_account.json 을 파일 대신 환경변수(GOOGLE_SA_JSON)에서 로드.
"""
import json, time, datetime as dt
import gspread
from gspread.exceptions import APIError
from google.oauth2.service_account import Credentials
from zoneinfo import ZoneInfo
from config import SPREAD_ID, load_sa_info

_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

def _build_gc():
    creds = Credentials.from_service_account_info(load_sa_info(), scopes=_SCOPES)
    return gspread.authorize(creds)

gc = _build_gc()


def _retry(fn, *a, **k):
    """구글 시트 API 호출 — 429(분당 한도 초과) 시 backoff 재시도."""
    for i in range(5):
        try:
            return fn(*a, **k)
        except APIError as e:
            if "429" in str(e) or "Quota" in str(e):
                time.sleep(2 * (i + 1))
                continue
            raise
    return fn(*a, **k)


# ── 핸들 캐싱 (open_by_key·worksheet 메타데이터 읽기 최소화) ──
_sh = None
_ws_cache: dict[str, gspread.Worksheet] = {}


def _spreadsheet():
    global _sh
    if _sh is None:
        _sh = _retry(gc.open_by_key, SPREAD_ID)
    return _sh


def open_sheet(title: str) -> gspread.Worksheet:
    if title not in _ws_cache:
        _ws_cache[title] = _retry(_spreadsheet().worksheet, title)
    return _ws_cache[title]


def _get_or_create_ws(title: str, rows: int = 1000, cols: int = 10):
    try:
        return open_sheet(title)
    except gspread.WorksheetNotFound:
        ws = _retry(_spreadsheet().add_worksheet, title=title, rows=rows, cols=cols)
        _ws_cache[title] = ws
        return ws


# ── 오늘 날짜 거래 로그 시트 ────────────────────────
def today_ws() -> gspread.Worksheet:
    return _get_or_create_ws(dt.date.today().isoformat())


def log_trade(message: list):
    _retry(today_ws().append_row, message, value_input_option="USER_ENTERED")


# ── Alert 시트 ───────────────────────────────────────
_alert_count: dict[str, int] = {}   # 시트별 기록 행 수(메모리 추적)


def _get_today_alert_ws() -> gspread.Worksheet:
    today    = dt.datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y%m%d")
    ws_title = f"Alert_{today}"
    new = ws_title not in _ws_cache
    ws  = _get_or_create_ws(ws_title, rows=4000, cols=10)
    if new and ws_title not in _alert_count:
        _retry(ws.update, "A1", [["Time", "Level", "Message"]])
        _retry(ws.freeze, rows=1)
        _alert_count[ws_title] = 1   # 헤더 행
    return ws


def alert(message: str, critical: bool = False, level: str = "INFO"):
    now = dt.datetime.now(ZoneInfo("Asia/Seoul")).strftime("%H:%M:%S")
    print(f"[{level}] {now} {message}")
    try:
        title = f"Alert_{dt.datetime.now(ZoneInfo('Asia/Seoul')).strftime('%Y%m%d')}"
        ws = _get_today_alert_ws()
        _retry(ws.append_row, [now, level, message],
               value_input_option="USER_ENTERED")
        _alert_count[title] = _alert_count.get(title, 1) + 1
        if critical:
            _retry(ws.format, f"B{_alert_count[title]}", {
                "backgroundColor": {"red": 1, "green": 0.7, "blue": 0.7}})
    except Exception as e:
        print(f"[WARN] alert 시트 기록 실패: {e}")


# ── 수동 보유 종목 (봇이 건드리지 않음) ──────────────
_manual_cache: set = set()
_manual_ts: float = 0.0


def get_manual_tickers() -> set:
    """Param 시트 H6:H = 수동 관리 종목(봇 매수·매도·손절 제외). 60초 캐시."""
    global _manual_cache, _manual_ts
    now = time.time()
    if now - _manual_ts < 60:
        return _manual_cache
    try:
        col = _retry(open_sheet("Param").get, "H6:H")
        _manual_cache = {c[0].strip() for c in col if c and c[0].strip()}
        _manual_ts = now
    except Exception:
        pass
    return _manual_cache


# ── Param 시트 ───────────────────────────────────────
def load_params(param_ws: gspread.Worksheet) -> dict:
    headers = param_ws.row_values(3)[1:]
    values  = param_ws.row_values(4)[1:]
    defaults = {
        "RSI_LOW": 30, "RSI_HIGH": 70,
        "STOP_PCT": -7, "TAKE_PCT": 15,
        "MAX_LEV": 1.3, "MAX_POS_PCT": 20,
    }
    params = {}
    for h, v in zip(headers, values):
        if v == "":
            params[h] = defaults.get(h)
        else:
            try:
                params[h] = int(v) if v.replace("-", "").isdigit() else float(v)
            except ValueError:
                params[h] = v
    return params


# ── Signal 시트 ──────────────────────────────────────
SIGNAL_HEADER = [
    "Ticker", "Time", "Close",
    "RSI", "TRIX", "TRIX_SIG", "MACD_DIFF",
    "SMA20", "EMA20", "SMA60", "EMA60",
]

_signal_ready = False


def _ensure_signal_sheet() -> gspread.Worksheet:
    global _signal_ready
    ws = _get_or_create_ws("signal", rows=1000, cols=len(SIGNAL_HEADER))
    if not _signal_ready:
        _retry(ws.update, values=[SIGNAL_HEADER], range_name="A1")
        _retry(ws.freeze, rows=1)
        _signal_ready = True
    return ws


def update_signal_sheet(rows: list[list]):
    ws = _ensure_signal_sheet()
    _retry(ws.append_rows, rows, value_input_option="USER_ENTERED")


# ── Portfolio 시트 ───────────────────────────────────
def update_portfolio_sheet(bal: list[dict], prices: dict):
    port_ws = _get_or_create_ws("Portfolio", rows=1000, cols=20)

    # 이전 데이터 잔재가 남지 않도록 항상 전체 클리어 후 다시 쓴다
    _retry(port_ws.batch_clear, ["A1:Z100"])

    if not bal:
        _retry(port_ws.update, values=[["보유종목이 없습니다"]], range_name="A1")
        return

    rows = [["Ticker", "Name", "Qty", "AvgPrice", "CurPrice", "PnL(%)"]]
    for r in bal:
        if r["qty"] == 0:
            continue
        cur = prices.get(r["ticker"], r["avg"])
        pnl = (cur / r["avg"] - 1) * 100 if r["avg"] else 0
        rows.append([r["ticker"], r.get("name", ""),
                     r["qty"], r["avg"], cur, round(pnl, 2)])

    rng = f"A1:F{len(rows)}"
    # RAW: 티커 '000660' 이 숫자 660 으로 변환되지 않게
    _retry(port_ws.update, values=rows, range_name=rng, value_input_option="RAW")
    _retry(port_ws.format, "A1:F1", {
        "backgroundColor": {"red": 0.9, "green": 0.9, "blue": 0.9},
        "textFormat": {"bold": True},
    })
    _retry(port_ws.freeze, rows=1)

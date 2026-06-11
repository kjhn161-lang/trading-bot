"""
Google Sheets 연동.
service_account.json 을 파일 대신 환경변수(GOOGLE_SA_JSON)에서 로드.
"""
import json, datetime as dt
import gspread
from google.oauth2.service_account import Credentials
from zoneinfo import ZoneInfo
from config import SPREAD_ID, GOOGLE_SA_JSON

_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

def _build_gc():
    raw = GOOGLE_SA_JSON.strip()
    # base64 로 넣은 경우도 지원 ('{' 로 시작하지 않으면 디코드 시도)
    if not raw.startswith("{"):
        import base64
        try:
            raw = base64.b64decode(raw).decode("utf-8")
        except Exception:
            pass
    try:
        sa_info = json.loads(raw)
    except json.JSONDecodeError as e:
        raise RuntimeError(
            "GOOGLE_SA_JSON 환경변수가 올바른 JSON이 아닙니다. "
            "service_account.json 파일 전체 내용을 그대로 붙여넣거나 "
            f"base64 인코딩 값을 넣어주세요. (파싱 오류: {e})"
        ) from e
    creds = Credentials.from_service_account_info(sa_info, scopes=_SCOPES)
    return gspread.authorize(creds)

gc = _build_gc()


def open_sheet(title: str) -> gspread.Worksheet:
    return gc.open_by_key(SPREAD_ID).worksheet(title)


# ── 오늘 날짜 거래 로그 시트 ────────────────────────
def today_ws() -> gspread.Worksheet:
    date_str = dt.date.today().isoformat()
    try:
        return open_sheet(date_str)
    except gspread.WorksheetNotFound:
        return gc.open_by_key(SPREAD_ID).add_worksheet(
            title=date_str, rows=1000, cols=10)


def log_trade(message: list):
    today_ws().append_row(message, value_input_option="USER_ENTERED")


# ── Alert 시트 ───────────────────────────────────────
def _get_today_alert_ws() -> gspread.Worksheet:
    tz       = ZoneInfo("Asia/Seoul")
    today    = dt.datetime.now(tz).strftime("%Y%m%d")
    ws_title = f"Alert_{today}"
    sh = gc.open_by_key(SPREAD_ID)
    try:
        return sh.worksheet(ws_title)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=ws_title, rows=2000, cols=10)
        ws.update("A1", [["Time", "Level", "Message"]])
        ws.freeze(rows=1)
        return ws


def alert(message: str, critical: bool = False, level: str = "INFO"):
    tz  = ZoneInfo("Asia/Seoul")
    now = dt.datetime.now(tz).strftime("%H:%M:%S")
    ws  = _get_today_alert_ws()
    ws.append_row([now, level, message], value_input_option="USER_ENTERED")
    print(f"[{level}] {now} {message}")
    if critical:
        last_row = len(ws.get_all_values())
        ws.format(f"B{last_row}", {
            "backgroundColor": {"red": 1, "green": 0.7, "blue": 0.7}
        })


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

def _ensure_signal_sheet() -> gspread.Worksheet:
    sh = gc.open_by_key(SPREAD_ID)
    try:
        ws = sh.worksheet("signal")
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title="signal", rows=1000,
                              cols=len(SIGNAL_HEADER))
    ws.update(values=[SIGNAL_HEADER], range_name="A1")
    ws.freeze(rows=1)
    return ws


def update_signal_sheet(rows: list[list]):
    ws = _ensure_signal_sheet()
    ws.append_rows(rows, value_input_option="USER_ENTERED")


# ── Portfolio 시트 ───────────────────────────────────
def update_portfolio_sheet(bal: list[dict], prices: dict):
    try:
        port_ws = open_sheet("Portfolio")
    except gspread.WorksheetNotFound:
        port_ws = gc.open_by_key(SPREAD_ID).add_worksheet(
            title="Portfolio", rows=1000, cols=20)

    if not bal:
        port_ws.update(values=[["보유종목이 없습니다"]], range_name="A1")
        return

    rows = [["Ticker", "Qty", "AvgPrice", "CurPrice", "PnL(%)"]]
    for r in bal:
        cur = prices.get(r["ticker"], r["avg"])
        pnl = (cur / r["avg"] - 1) * 100
        rows.append([r["ticker"], r["qty"], r["avg"], cur, round(pnl, 2)])

    rng = f"A1:E{len(rows)}"
    port_ws.batch_clear([rng])
    port_ws.update(values=rows, range_name=rng, value_input_option="USER_ENTERED")
    port_ws.format("A1:E1", {
        "backgroundColor": {"red": 0.9, "green": 0.9, "blue": 0.9},
        "textFormat": {"bold": True},
    })
    port_ws.freeze(rows=1)

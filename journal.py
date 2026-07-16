"""
거래 저널 & 학습 메모리.
- 매수 시 '소스(리딩방/박세익VIP/트레이딩뷰/지표GPT)'와 진입가를 기록
- 매도 시 결과(수익률) 확정
- learning_summary(): 소스별 승률·평균수익률을 요약 → GPT 프롬프트에 주입
  → 봇이 자기 성적을 보고 다음 판단을 조정(피드백 학습 + 소스 가중치)
"""
import time
import datetime as dt
from zoneinfo import ZoneInfo

from sheets import _get_or_create_ws, _retry

JOURNAL_WS = "TradeJournal"
HEADER = ["EntryTime", "Ticker", "Name", "Source",
          "EntryPrice", "Qty", "ExitTime", "ExitPrice", "PnL%", "Status"]
_ready = False

_summary_cache = ""
_summary_ts = 0.0


def _ws():
    global _ready
    ws = _get_or_create_ws(JOURNAL_WS, rows=4000, cols=len(HEADER))
    if not _ready:
        _retry(ws.update, values=[HEADER], range_name="A1")
        _retry(ws.freeze, rows=1)
        _ready = True
    return ws


def record_open(ticker: str, name: str, source: str,
                entry_price: float, qty: int):
    """매수 기록 (Status=OPEN)."""
    now = dt.datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d %H:%M")
    try:
        _retry(_ws().append_row,
               [now, ticker, name, source, entry_price, qty,
                "", "", "", "OPEN"],
               value_input_option="USER_ENTERED")
    except Exception:
        pass


def record_close(ticker: str, exit_price: float):
    """해당 종목의 가장 최근 OPEN 행을 찾아 매도 결과 기록."""
    try:
        ws = _ws()
        rows = _retry(ws.get_all_values)
        # 아래에서 위로 훑어 최근 OPEN 매칭
        for i in range(len(rows) - 1, 0, -1):
            r = rows[i]
            if len(r) >= 10 and r[1] == ticker and r[9] == "OPEN":
                entry = float(r[4] or 0)
                pnl = round((exit_price / entry - 1) * 100, 2) if entry else 0
                now = dt.datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d %H:%M")
                _retry(ws.update, values=[[now, exit_price, pnl, "CLOSED"]],
                       range_name=f"G{i+1}:J{i+1}",
                       value_input_option="USER_ENTERED")
                return
    except Exception:
        pass


def learning_summary() -> str:
    """소스별 승률·평균수익률 요약 (10분 캐시)."""
    global _summary_cache, _summary_ts
    now = time.time()
    if _summary_cache and now - _summary_ts < 600:
        return _summary_cache
    try:
        rows = _retry(_ws().get_all_values)[1:]
    except Exception:
        return _summary_cache
    stats: dict[str, list] = {}   # source -> [pnl, ...]
    for r in rows:
        if len(r) >= 10 and r[9] == "CLOSED" and r[8] not in ("", None):
            try:
                stats.setdefault(r[3] or "기타", []).append(float(r[8]))
            except ValueError:
                continue
    if not stats:
        _summary_cache, _summary_ts = "", now
        return ""
    parts = []
    for src, pnls in stats.items():
        n = len(pnls)
        win = sum(1 for p in pnls if p > 0) / n * 100
        avg = sum(pnls) / n
        parts.append(f"{src} {n}건 승률{win:.0f}% 평균{avg:+.1f}%")
    txt = ("[학습 메모리] 지금까지 소스별 매매 성적: "
           + " / ".join(parts)
           + ". 성적 나쁜 소스의 신호는 신중히, 좋은 소스는 더 신뢰해서 판단해.")
    _summary_cache, _summary_ts = txt, now
    return txt

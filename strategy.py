"""
매매 방법(전략) 노트.
박세익 등 VIP가 말하는 '매매 규칙'(손절/익절 기준, 진입 타이밍, 분할매수,
시장 대응법 등 종목과 무관한 방법론)을 누적 저장하고, GPT 판단에 주입.
StrategyNotes 시트에 쌓이며 사용자가 직접 편집·삭제도 가능.
"""
import time
import datetime as dt
from zoneinfo import ZoneInfo

from sheets import _get_or_create_ws, _retry

STRAT_WS = "StrategyNotes"
HEADER = ["Time", "Source", "Rule"]
_ready = False

_cache = ""
_cache_ts = 0.0
_known: set = set()          # 중복 방지용 기존 규칙


def _ws():
    global _ready
    ws = _get_or_create_ws(STRAT_WS, rows=2000, cols=len(HEADER))
    if not _ready:
        _retry(ws.update, values=[HEADER], range_name="A1")
        _retry(ws.freeze, rows=1)
        _ready = True
    return ws


def _load_known():
    try:
        rows = _retry(_ws().get_all_values)[1:]
        for r in rows:
            if len(r) >= 3 and r[2].strip():
                _known.add(r[2].strip())
    except Exception:
        pass


def add_rules(rules: list[str], source: str = "박세익"):
    """새 매매 규칙 추가 (중복 제외)."""
    if not _known:
        _load_known()
    now = dt.datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d %H:%M")
    new_rows = []
    for r in rules:
        r = (r or "").strip()
        if r and r not in _known:
            _known.add(r)
            new_rows.append([now, source, r])
    if new_rows:
        try:
            _retry(_ws().append_rows, new_rows,
                   value_input_option="USER_ENTERED")
            global _cache_ts
            _cache_ts = 0.0    # 캐시 무효화
        except Exception:
            pass


def get_strategy_notes() -> str:
    """누적된 매매법을 GPT 프롬프트용 텍스트로 (10분 캐시)."""
    global _cache, _cache_ts
    now = time.time()
    if _cache and now - _cache_ts < 600:
        return _cache
    try:
        rows = _retry(_ws().get_all_values)[1:]
    except Exception:
        return _cache
    rules = [r[2].strip() for r in rows if len(r) >= 3 and r[2].strip()]
    if not rules:
        _cache, _cache_ts = "", now
        return ""
    # 너무 길어지지 않게 최근 30개
    rules = rules[-30:]
    _cache = "박세익 매매법(아래 규칙을 우선 준수해서 판단):\n- " + "\n- ".join(rules)
    _cache_ts = now
    return _cache

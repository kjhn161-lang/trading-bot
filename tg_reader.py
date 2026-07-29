"""
텔레그램 채널/리딩방 수집 → GPT 요약 → 'TelegramFeed' 시트 기록.
사용자 계정 세션(StringSession) 사용. TG_ENABLED=true 일 때만 동작.

필요 환경변수: TG_API_ID, TG_API_HASH, TG_SESSION
채널 목록: Param 시트 G6:G (@username 또는 t.me 링크)
"""
import os, re, json, time, asyncio, threading
import datetime as dt
from collections import deque
from zoneinfo import ZoneInfo

from config import OPENAI_API_KEY, OPENAI_MODEL
from sheets import _get_or_create_ws, _retry, open_sheet, alert
from openai import OpenAI

TG_ENABLED  = os.environ.get("TG_ENABLED", "false").lower() == "true"
_API_ID     = os.environ.get("TG_API_ID", "")
_API_HASH   = os.environ.get("TG_API_HASH", "")
_SESSION    = os.environ.get("TG_SESSION", "")
POLL_MIN    = int(os.environ.get("TG_POLL_MIN", "20"))   # 수집 주기(분)
MAX_PER_CH  = int(os.environ.get("TG_MAX_PER_CH", "15"))  # 채널별 1회 최대 메시지
# 특정 인물 추적: 쉼표구분 username (예: "Theodosia88"). 비면 기능 off
VIP_USERS = [u.strip().lstrip("@").lower()
             for u in os.environ.get("TG_VIP_USERS", "").split(",") if u.strip()]

# 출석체크 감지 키워드
ATTEND_KEYWORDS = ["출석체크", "출석 체크", "출석", "출첵", "출석부", "참석체크"]
_attend_alert_date: dt.date | None = None   # 출석 알림 발송일(하루 1회)

FEED_WS  = "TelegramFeed"
FEED_HEADER = ["Time", "Channel", "Tickers", "Summary", "Raw"]
_feed_ready = False
_last_id: dict[str, int] = {}          # 채널별 마지막 처리 message_id

# 매매 루프가 읽어가는 리딩방 신호 (스레드 공유)
#   tg_picks_kr: {6자리코드: 의견}   tg_picks_us: {심볼: 의견}
tg_picks_kr: dict[str, str] = {}
tg_picks_us: dict[str, str] = {}


def drain_tg_picks():
    """현재 리딩방 신호 스냅샷 반환 (KR, US)."""
    return dict(tg_picks_kr), dict(tg_picks_us)


# 박세익(VIP) 매수/매도 실행 큐 (추종 모드에서 main 이 소비)
vip_orders: deque = deque(maxlen=50)


def drain_vip_orders():
    """대기 중인 VIP 매매 신호를 꺼내 반환하고 큐를 비운다."""
    out = list(vip_orders)
    vip_orders.clear()
    return out


def clear_tg_picks():
    tg_picks_kr.clear()
    tg_picks_us.clear()

_client = OpenAI(api_key=OPENAI_API_KEY)


def _channels() -> list[str]:
    """Param 시트 G6:G 채널 목록."""
    try:
        return [c[0].strip() for c in _retry(open_sheet("Param").get, "G6:G")
                if c and c[0].strip()]
    except Exception:
        return []


def _feed_sheet():
    global _feed_ready
    ws = _get_or_create_ws(FEED_WS, rows=4000, cols=len(FEED_HEADER))
    if not _feed_ready:
        _retry(ws.update, values=[FEED_HEADER], range_name="A1")
        _retry(ws.freeze, rows=1)
        _feed_ready = True
    return ws


def _summarize(channel: str, texts: list[str]) -> list[dict]:
    """메시지 묶음 → [{tickers, codes, us, sentiment, summary, raw}] 추출."""
    joined = "\n---\n".join(texts)[:6000]
    prompt = f"""
다음은 한국/미국 주식 리딩방·채널의 최근 메시지야. 종목 관련 정보만 정리해.
각 항목을 JSON 배열로 출력:
[{{"tickers":"삼성전자(005930), NVDA",
   "codes":["005930"],          // 한국 종목 6자리 코드(아는 것만, 모르면 빈 배열)
   "us":["NVDA"],               // 미국 심볼(아는 것만)
   "sentiment":"매수",          // 매수/매도/관망 중 하나
   "summary":"한 줄 요지",
   "raw":"핵심 원문 일부"}}]
종목 언급이 없는 잡담은 제외. 없으면 [] 만 출력. 마크다운 금지.

메시지:
{joined}
"""
    try:
        chat = _client.chat.completions.create(
            model=OPENAI_MODEL, messages=[{"role": "user", "content": prompt}])
        txt = re.sub(r"```[^\n]*\n|\n```", "",
                     (chat.choices[0].message.content or "").strip()).strip()
        data = json.loads(txt)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _vip_beginner_summary(name: str, texts: list[str]) -> str:
    """특정 인물 글을 주식 완전 초보용으로 정리."""
    joined = "\n---\n".join(texts)[:6000]
    prompt = f"""
다음은 주식 전문가 '{name}'가 텔레그램에 올린 분석 글이야.
주식을 처음 접하는 완전 초보도 이해할 수 있게 한국어로 쉽게 정리해줘.
- 어려운 용어는 괄호로 풀어서 설명
- 어떤 종목을 왜 주목하는지
- 사라는 건지/팔라는 건지/지켜보라는 건지 명확히
- 초보가 주의할 점 한 줄
마크다운 기호(#,*) 쓰지 말고 이모지로 가독성만. 너무 길지 않게.

원문:
{joined}
"""
    try:
        chat = _client.chat.completions.create(
            model=OPENAI_MODEL, messages=[{"role": "user", "content": prompt}])
        return (chat.choices[0].message.content or "").strip()
    except Exception as e:
        return f"(요약 실패: {e})\n원문:\n{joined[:800]}"


def _extract_rules(texts: list[str]) -> list[str]:
    """VIP 글에서 '매매 방법/규칙'만 추출 (종목 추천 제외)."""
    joined = "\n---\n".join(texts)[:6000]
    prompt = f"""
다음 글에서 '매매 방법·규칙'만 짧은 문장으로 뽑아줘.
(예: 손절 기준, 익절 기준, 진입/청산 타이밍, 분할매수, 비중 관리,
시장 상황별 대응법 등 — 특정 종목 추천은 제외)
JSON 문자열 배열로만 출력. 규칙이 없으면 [] 만. 마크다운 금지.

글:
{joined}
"""
    try:
        chat = _client.chat.completions.create(
            model=OPENAI_MODEL, messages=[{"role": "user", "content": prompt}])
        txt = re.sub(r"```[^\n]*\n|\n```", "",
                     (chat.choices[0].message.content or "").strip()).strip()
        data = json.loads(txt)
        return [str(x).strip() for x in data if str(x).strip()] \
            if isinstance(data, list) else []
    except Exception:
        return []


async def _msg_username(m) -> str:
    """메시지 작성자 username(소문자) — 채널/그룹 모두 대응."""
    try:
        s = await m.get_sender()
        if s is not None and getattr(s, "username", None):
            return s.username.lower()
    except Exception:
        pass
    # 채널 글은 작성자명이 post_author 로만 올 수 있음
    return (getattr(m, "post_author", "") or "").lower()


async def _poll_once(client):
    from telethon import functions  # noqa
    channels = _channels()
    if not channels:
        return
    tz = ZoneInfo("Asia/Seoul")
    for ch in channels:
        try:
            # 비공개 채널 숫자 ID(-100...)는 int 로 변환, 공개는 @username 그대로
            target = int(ch) if re.fullmatch(r"-?\d+", ch) else ch
            msgs = []
            min_id = _last_id.get(ch, 0)
            async for m in client.iter_messages(target, limit=MAX_PER_CH):
                if m.id <= min_id or not (m.message or "").strip():
                    continue
                msgs.append(m)
            if not msgs:
                continue
            _last_id[ch] = max(m.id for m in msgs)
            ordered = list(reversed(msgs))
            texts = [m.message for m in ordered]

            # 특정 인물(VIP) 글만 분리 → 초보용 요약 + 전략 반영
            if VIP_USERS:
                vip_texts = []
                for m in ordered:
                    uname = await _msg_username(m)
                    if uname and uname in VIP_USERS:
                        vip_texts.append(m.message)
                if vip_texts:
                    vip = VIP_USERS[0]
                    summary = _vip_beginner_summary(vip, vip_texts)
                    try:
                        from notify import send_telegram
                        send_telegram(f"📊 {vip} 분석 정리\n\n{summary}")
                    except Exception:
                        pass
                    # 매매 방법(규칙) 추출 → StrategyNotes 누적
                    try:
                        from strategy import add_rules
                        rules = _extract_rules(vip_texts)
                        if rules:
                            add_rules(rules, source=vip)
                            alert(f"[TG] {vip} 매매법 {len(rules)}개 학습", level="INFO")
                    except Exception:
                        pass

                    # 전략 반영: 종목 코드/의견 추출 → tg_picks + 매매 실행 큐
                    for it in _summarize(ch, vip_texts):
                        sentiment = str(it.get("sentiment", "")).strip()
                        note = f"VIP({vip}) {sentiment}: {it.get('summary','')}"[:120]
                        action = ("buy" if "매수" in sentiment
                                  else "sell" if "매도" in sentiment else "")
                        for code in it.get("codes", []) or []:
                            code = str(code).strip()
                            if re.fullmatch(r"\d{6}", code):
                                tg_picks_kr[code] = note
                                if action:   # 매수/매도 신호만 실행 큐에 적재
                                    vip_orders.append(
                                        {"ticker": code, "action": action,
                                         "note": note})
                        for sym in it.get("us", []) or []:
                            if re.fullmatch(r"[A-Z]{1,5}", str(sym).strip().upper()):
                                tg_picks_us[str(sym).strip().upper()] = note
                    _retry(_feed_sheet().append_rows,
                           [[dt.datetime.now(tz).strftime("%Y-%m-%d %H:%M"),
                             f"{ch} (VIP:{vip})", "", summary[:300], ""]],
                           value_input_option="USER_ENTERED")

            # 출석체크 감지 → 18:30 이후 하루 1회만 알림
            global _attend_alert_date
            _now = dt.datetime.now(tz)
            if (_attend_alert_date != _now.date()
                    and _now.time() >= dt.time(18, 30)):
                for t in texts:
                    if any(k in t for k in ATTEND_KEYWORDS):
                        try:
                            from notify import send_telegram
                            send_telegram(f"📌 출석체크 알림 [{ch}]\n{t[:200]}")
                            _attend_alert_date = _now.date()
                        except Exception:
                            pass
                        break

            items = _summarize(ch, texts)
            if not items:
                continue
            now = dt.datetime.now(tz).strftime("%Y-%m-%d %H:%M")
            rows = [[now, ch, it.get("tickers", ""),
                     it.get("summary", ""), it.get("raw", "")[:300]]
                    for it in items]
            _retry(_feed_sheet().append_rows, rows,
                   value_input_option="USER_ENTERED")

            # 매매 루프로 신호 전달 (코드/심볼 + 의견)
            for it in items:
                note = f"{it.get('sentiment','')}: {it.get('summary','')}"[:120]
                for code in it.get("codes", []) or []:
                    code = str(code).strip()
                    if re.fullmatch(r"\d{6}", code):
                        tg_picks_kr[code] = note
                for sym in it.get("us", []) or []:
                    sym = str(sym).strip().upper()
                    if re.fullmatch(r"[A-Z]{1,5}", sym):
                        tg_picks_us[sym] = note
            alert(f"[TG] {ch} {len(rows)}건 기록", level="INFO")
        except Exception as e:
            alert(f"[TG] {ch} 수집 실패: {e}", level="WARN")


async def _runner():
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    client = TelegramClient(StringSession(_SESSION), int(_API_ID), _API_HASH)
    await client.start()
    print("[✓] 텔레그램 리더 시작")
    while True:
        try:
            await _poll_once(client)
        except Exception as e:
            print(f"[TG] poll error: {e}")
        await asyncio.sleep(POLL_MIN * 60)


def start_tg_reader():
    """전용 스레드에서 텔레그램 리더 기동 (TG_ENABLED=true 일 때만)."""
    if not (TG_ENABLED and _API_ID and _API_HASH and _SESSION):
        return
    def _run():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(_runner())
    threading.Thread(target=_run, daemon=True).start()

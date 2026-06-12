"""
환경변수에서 모든 설정을 로드.
Railway 환경변수 또는 로컬 .env 파일에서 읽음.
"""
import os
from dotenv import load_dotenv

load_dotenv()

# ── KIS API ─────────────────────────────────────────
KIS_APP_KEY    = os.environ["KIS_APP_KEY"]
KIS_APP_SECRET = os.environ["KIS_APP_SECRET"]
KIS_ACCOUNT    = os.environ["KIS_ACCOUNT"]     # 앞 8자리
KIS_AC_CODE    = os.environ.get("KIS_AC_CODE", "01")
KIS_BASE_URL   = "https://openapi.koreainvestment.com:9443"

# ── OpenAI ───────────────────────────────────────────
OPENAI_API_KEY = os.environ["OPENAI_API_KEY"]
OPENAI_MODEL   = os.environ.get("OPENAI_MODEL", "gpt-4o")

# ── Google Sheets ────────────────────────────────────
SPREAD_ID      = os.environ["SPREAD_ID"]
# service_account.json 내용을 통째로 환경변수로 저장 (JSON 또는 base64)
GOOGLE_SA_JSON = os.environ["GOOGLE_SA_JSON"]


def load_sa_info() -> dict:
    """GOOGLE_SA_JSON(JSON 문자열 또는 base64)을 dict로 파싱."""
    import json, base64
    raw = GOOGLE_SA_JSON.strip()
    if not raw.startswith("{"):
        try:
            raw = base64.b64decode(raw).decode("utf-8")
        except Exception:
            pass
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise RuntimeError(
            "GOOGLE_SA_JSON 환경변수가 올바른 JSON이 아닙니다. "
            "service_account.json 파일 전체 내용 또는 base64 인코딩 값을 넣어주세요. "
            f"(파싱 오류: {e})"
        ) from e

# ── 트레이딩 파라미터 기본값 ─────────────────────────
DEFAULT_STOP_PCT   = float(os.environ.get("STOP_PCT",  "-7"))
DEFAULT_TAKE_PCT   = float(os.environ.get("TAKE_PCT",  "15"))
DEFAULT_MAX_PCT    = float(os.environ.get("MAX_PCT",   "0.20"))  # 종목당 최대 포트비율
MIN_CANDLE_LEN     = 20
LOOP_INTERVAL_SEC  = 60

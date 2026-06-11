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
# service_account.json 내용을 통째로 환경변수로 저장
GOOGLE_SA_JSON = os.environ["GOOGLE_SA_JSON"]   # JSON 문자열

# ── 트레이딩 파라미터 기본값 ─────────────────────────
DEFAULT_STOP_PCT   = float(os.environ.get("STOP_PCT",  "-7"))
DEFAULT_TAKE_PCT   = float(os.environ.get("TAKE_PCT",  "15"))
DEFAULT_MAX_PCT    = float(os.environ.get("MAX_PCT",   "0.20"))  # 종목당 최대 포트비율
MIN_CANDLE_LEN     = 20
LOOP_INTERVAL_SEC  = 60

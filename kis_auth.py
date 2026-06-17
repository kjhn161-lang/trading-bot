"""
KIS OpenAPI 토큰 관리.
토큰을 구글 시트의 '_token' 워크시트에 저장해 Railway 재배포 후에도 재사용.
(KIS는 토큰 1일 1회 발급 원칙 — 잦은 재발급 시 이용 제한 가능)
시트 접근 실패 시 임시파일 캐시로 폴백.
"""
import json, copy, tempfile, requests, yaml
from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")   # KIS 만료시각은 KST 기준
# 실제 만료 30분 전부터 미리 재발급 (시계 오차·경계 안전)
_MARGIN = timedelta(minutes=30)


def _now_kst() -> datetime:
    return datetime.now(KST)

import gspread
from google.oauth2.service_account import Credentials

from config import KIS_APP_KEY, KIS_APP_SECRET, KIS_BASE_URL, SPREAD_ID, load_sa_info

TOKEN_FILE = Path(tempfile.gettempdir()) / "kis_token.yaml"
TOKEN_WS   = "_token"          # 시트 내 토큰 저장용 워크시트 이름

_base_headers = {
    "Content-Type": "application/json",
    "Accept":       "text/plain",
    "charset":      "UTF-8",
}

_token_ws_cache = None
_mem_token: str | None = None      # 메모리 캐시 (시트/파일 조회 최소화)
_mem_exp:   datetime | None = None


def _get_token_ws():
    """'_token' 워크시트 핸들 (없으면 생성). 실패 시 None."""
    global _token_ws_cache
    if _token_ws_cache is not None:
        return _token_ws_cache
    try:
        scopes = ["https://www.googleapis.com/auth/spreadsheets",
                  "https://www.googleapis.com/auth/drive"]
        creds = Credentials.from_service_account_info(load_sa_info(), scopes=scopes)
        gc = gspread.authorize(creds)
        sh = gc.open_by_key(SPREAD_ID)
        try:
            ws = sh.worksheet(TOKEN_WS)
        except gspread.WorksheetNotFound:
            ws = sh.add_worksheet(title=TOKEN_WS, rows=2, cols=2)
        _token_ws_cache = ws
        return ws
    except Exception:
        return None


def _save_token(tok: str, expired: str):
    global _mem_token, _mem_exp
    _mem_token = tok
    try:
        _mem_exp = datetime.strptime(expired.strip(),
                                     "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
    except Exception:
        _mem_exp = None
    ws = _get_token_ws()
    if ws is not None:
        try:
            ws.update(values=[[tok, expired]], range_name="A1:B1")
        except Exception:
            pass
    # 파일 캐시도 함께 (시트 장애 대비)
    try:
        TOKEN_FILE.write_text(
            yaml.safe_dump({"token": tok, "valid-date": expired}),
            encoding="utf-8")
    except Exception:
        pass


def _parse_valid(tok: str, exp_str: str) -> str | None:
    try:
        exp = datetime.strptime(str(exp_str).strip(),
                                "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
        return tok if tok and exp - _MARGIN > _now_kst() else None
    except Exception:
        return None


def _read_token() -> str | None:
    global _mem_token, _mem_exp
    # 0순위: 메모리 (프로세스 살아있는 동안은 시트 조회 안 함)
    if _mem_token and _mem_exp and _mem_exp - _MARGIN > _now_kst():
        return _mem_token
    # 1순위: 구글 시트
    ws = _get_token_ws()
    if ws is not None:
        try:
            row = ws.get("A1:B1")
            if row and len(row[0]) >= 2:
                tok = _parse_valid(row[0][0], row[0][1])
                if tok:
                    _mem_token = tok
                    _mem_exp = datetime.strptime(
                        str(row[0][1]).strip(),
                        "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
                    return tok
        except Exception:
            pass
    # 2순위: 임시파일
    if TOKEN_FILE.exists():
        try:
            data = yaml.safe_load(TOKEN_FILE.read_text(encoding="utf-8"))
            return _parse_valid(data.get("token", ""), data.get("valid-date", ""))
        except Exception:
            pass
    return None


def _auth():
    payload = {
        "grant_type": "client_credentials",
        "appkey":     KIS_APP_KEY,
        "appsecret":  KIS_APP_SECRET,
    }
    r = requests.post(f"{KIS_BASE_URL}/oauth2/tokenP",
                      data=json.dumps(payload),
                      headers={"Content-Type": "application/json"},
                      timeout=10)
    r.raise_for_status()
    js = r.json()
    _save_token(js["access_token"], js["access_token_token_expired"])
    return js["access_token"]


def get_token() -> str:
    tok = _read_token()
    if tok:
        return tok
    return _auth()


def kiwoom_headers(tr_id: str) -> dict:
    h = copy.deepcopy(_base_headers)
    h.update({
        "authorization": f"Bearer {get_token()}",
        "appkey":        KIS_APP_KEY,
        "appsecret":     KIS_APP_SECRET,
        "tr_id":         tr_id,
    })
    return h

"""
KIS OpenAPI 토큰 관리.
Colab Drive 의존성 제거 → 환경변수 기반으로 전환.
토큰은 /tmp/kis_token.yaml 에 캐시 (Railway 재시작 시 재발급).
"""
import os, json, copy, time, requests, yaml
from pathlib import Path
from datetime import datetime
from collections import namedtuple
from config import KIS_APP_KEY, KIS_APP_SECRET, KIS_BASE_URL

import tempfile
TOKEN_FILE = Path(tempfile.gettempdir()) / "kis_token.yaml"

_base_headers = {
    "Content-Type": "application/json",
    "Accept":       "text/plain",
    "charset":      "UTF-8",
}
_TRENV: tuple = tuple()


def _save_token(tok: str, expired: str):
    TOKEN_FILE.write_text(
        yaml.safe_dump({"token": tok, "valid-date": expired}),
        encoding="utf-8"
    )


def _read_token() -> str | None:
    if not TOKEN_FILE.exists():
        return None
    data = yaml.safe_load(TOKEN_FILE.read_text(encoding="utf-8"))
    exp  = datetime.strptime(str(data["valid-date"]), "%Y-%m-%d %H:%M:%S")
    return data["token"] if exp > datetime.now() else None


def _auth():
    payload = {
        "grant_type": "client_credentials",
        "appkey":     KIS_APP_KEY,
        "appsecret":  KIS_APP_SECRET,
    }
    url = f"{KIS_BASE_URL}/oauth2/tokenP"
    r   = requests.post(url, data=json.dumps(payload),
                        headers=_base_headers, timeout=10)
    r.raise_for_status()
    js  = r.json()

    tok = js["access_token"]
    exp = js["access_token_token_expired"]
    _save_token(tok, exp)

    nt = namedtuple("KISEnv", ["my_app", "my_sec", "my_token", "my_url"])
    globals()["_TRENV"] = nt(
        my_app   = KIS_APP_KEY,
        my_sec   = KIS_APP_SECRET,
        my_token = f"Bearer {tok}",
        my_url   = KIS_BASE_URL,
    )
    _base_headers.update({
        "authorization": f"Bearer {tok}",
        "appkey":        KIS_APP_KEY,
        "appsecret":     KIS_APP_SECRET,
    })


def get_token() -> str:
    tok = _read_token()
    if tok:
        return tok
    _auth()
    return _read_token()


def kiwoom_headers(tr_id: str) -> dict:
    get_token()
    h = copy.deepcopy(_base_headers)
    h["tr_id"] = tr_id
    return h

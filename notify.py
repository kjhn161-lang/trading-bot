"""
텔레그램 알림.
환경변수 TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID 가 없으면 조용히 스킵.
"""
import os
import requests

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT_ID   = os.environ.get("TELEGRAM_CHAT_ID", "")


def send_telegram(text: str) -> bool:
    """긴 메시지는 4096자 단위로 분할 전송."""
    if not BOT_TOKEN or not CHAT_ID:
        return False
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    ok = True
    for i in range(0, len(text), 4000):
        chunk = text[i:i + 4000]
        try:
            r = requests.post(url, json={
                "chat_id": CHAT_ID,
                "text": chunk,
                "disable_web_page_preview": True,
            }, timeout=10)
            ok = ok and r.ok
        except Exception:
            ok = False
    return ok

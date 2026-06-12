"""
TradingView 웹훅 수신 서버.
얼럿 메시지(JSON) 형식:
  {"secret":"<WEBHOOK_SECRET>", "action":"WATCH", "ticker":"005930", "note":"슈퍼트렌드 상승전환"}
action 은 현재 WATCH(관심종목 추가)만 지원 — 매매 판단은 GPT가 한다.
"""
import os
import threading
import datetime as dt
from collections import deque
from zoneinfo import ZoneInfo

from flask import Flask, request, jsonify

WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")

# 메인 루프가 소비하는 신호 큐 (스레드 세이프)
tv_signals: deque = deque(maxlen=100)

app = Flask(__name__)


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/webhook")
def webhook():
    data = request.get_json(silent=True) or {}
    if not WEBHOOK_SECRET or data.get("secret") != WEBHOOK_SECRET:
        return jsonify({"error": "unauthorized"}), 403

    ticker = str(data.get("ticker", "")).strip().upper()
    # KRX:005930 / NASDAQ:TSLA 형태로 와도 심볼만 추출
    if ":" in ticker:
        ticker = ticker.split(":")[-1]
    is_kr = ticker.isdigit() and len(ticker) == 6
    is_us = ticker.isalpha() and 1 <= len(ticker) <= 5
    if not (is_kr or is_us):
        return jsonify({"error": f"invalid ticker: {ticker}"}), 400

    sig = {
        "time":   dt.datetime.now(ZoneInfo("Asia/Seoul")).strftime("%H:%M:%S"),
        "action": str(data.get("action", "WATCH")).upper(),
        "ticker": ticker,
        "market": "KR" if is_kr else "US",
        "note":   str(data.get("note", ""))[:200],
    }
    tv_signals.append(sig)

    # 텔레그램 즉시 알림 (실패해도 수신은 성공 처리)
    try:
        from notify import send_telegram
        send_telegram(f"📡 TV 신호 수신: {sig['action']} {ticker} {sig['note']}")
    except Exception:
        pass

    return jsonify({"ok": True})


def start_webhook_server():
    """Flask 를 데몬 스레드로 기동 (Railway PORT 환경변수 사용)."""
    port = int(os.environ.get("PORT", "8080"))
    th = threading.Thread(
        target=lambda: app.run(host="0.0.0.0", port=port,
                               debug=False, use_reloader=False),
        daemon=True)
    th.start()
    print(f"[✓] 웹훅 서버 시작 (port {port})")

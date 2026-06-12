"""
자동투자봇 메인 루프.
Colab 의존성 완전 제거 → Railway (또는 로컬) 에서 직접 실행.
"""
import ast, json, re, time
import datetime as dt
from collections import defaultdict, deque
from zoneinfo import ZoneInfo

import pandas as pd
from openai import OpenAI

from config import (
    KIS_ACCOUNT, KIS_AC_CODE,
    OPENAI_API_KEY, OPENAI_MODEL,
    DEFAULT_STOP_PCT, DEFAULT_TAKE_PCT, DEFAULT_MAX_PCT,
    MIN_CANDLE_LEN, LOOP_INTERVAL_SEC,
)
from sheets import (
    open_sheet, alert, load_params,
    update_signal_sheet, update_portfolio_sheet,
)
from market import get_price, get_minute_candle, get_balance
from indicators import add_indicators, latest_record, signal_row, safe_num
from trader import check_risk_exit, process_order_batch
from discovery import discover_pool, morning_briefing
from notify import send_telegram
from report import closing_briefing
from webhook import start_webhook_server, tv_signals

# ── 전역 상태 ────────────────────────────────────────
tz             = ZoneInfo("Asia/Seoul")
candle_cache:  dict[str, pd.DataFrame] = {}
last_time:     dict[str, dt.datetime]  = {}
HIST_BUF       = defaultdict(lambda: deque(maxlen=50))
signal_rows    = []
last_signal_min = (-1, -1)
last_pool_refresh = dt.datetime.min.replace(tzinfo=tz)
POOL_REFRESH_MIN  = 30   # 종목 pool 재탐색 주기(분)
last_briefing_date: dt.date | None = None   # 아침 브리핑 발송일
last_close_report_date: dt.date | None = None   # 마감 브리핑 발송일
tv_watch: dict[str, str] = {}   # TV 신호로 추가된 종목 {ticker: note} (당일 유지)

client = OpenAI(api_key=OPENAI_API_KEY)

# ── Param 시트 열기 ──────────────────────────────────
param_ws = open_sheet("Param")


def _build_gpt_prompt(price_json: str, news_prompt: str,
                      guidelines: list[str]) -> str:
    answer_format = '[{"side":"BUY","ticker":"005930","qty":10}, ...]'
    return f"""
너는 유능한 주식투자 전문가야. 데이 트레이딩 조언을 해줘.
아래 누적 1분봉 지표 데이터를 분석해줘:
{price_json}

뉴스 데이터: {news_prompt}
매매 지침: {guidelines}

지금 사야 할 종목과 팔아야 할 종목을 알려줘.
응답은 반드시 아래 JSON 형식만 출력해 (```json 같은 마크다운 절대 금지):
{answer_format}
관망이면 빈 배열 [] 만 출력.
"""


def run_trading_loop():
    global signal_rows, last_signal_min, last_pool_refresh, \
        last_briefing_date, last_close_report_date

    print("[✓] 트레이딩 루프 시작")
    start_webhook_server()
    err_cnt = 0

    while True:
        now = dt.datetime.now(tz)
        print(now.strftime("%Y-%m-%d %H:%M:%S"), "weekday:", now.weekday())

        # 주말·장외 시간 스킵
        if now.weekday() >= 5:
            time.sleep(60); continue
        if now.time() < dt.time(8, 20):
            time.sleep(30); continue
        if now.time() >= dt.time(15, 30):
            # 장 마감 손익 브리핑 (하루 1회, 평일만)
            if last_close_report_date != now.date() and now.weekday() < 5:
                last_close_report_date = now.date()
                try:
                    if send_telegram(closing_briefing()):
                        alert("마감 브리핑 텔레그램 발송 완료", level="INFO")
                except Exception as e:
                    alert(f"마감 브리핑 오류: {e}", level="WARN")
                # Railway에서 프로세스를 죽이지 않고 다음날 장까지 대기
                alert("장 마감 → 다음 영업일까지 대기", level="INFO")
            HIST_BUF.clear()
            candle_cache.clear()
            last_time.clear()
            tv_watch.clear()
            signal_rows = []
            time.sleep(600)
            continue

        # 장 시작 전 히스토리 리셋
        if now.time() < dt.time(9, 0) and HIST_BUF:
            HIST_BUF.clear()
            candle_cache.clear()
            last_time.clear()

        try:
            # ① 파라미터 로드
            P        = load_params(param_ws)
            stop_pct = float(P.get("STOP_PCT", DEFAULT_STOP_PCT))
            tp_pct   = float(P.get("TAKE_PCT", DEFAULT_TAKE_PCT))
            max_pct  = float(P.get("MAX_POS_PCT", DEFAULT_MAX_PCT * 100)) / 100
            print(f"-- STOP {stop_pct}%  TP {tp_pct}%  MAX {max_pct*100:.0f}%")

            # ② 손절·익절 검사
            check_risk_exit(stop_pct, tp_pct)

            # ③ 종목 pool (Param 시트 B6:B + 자동 탐색)
            manual_pool = [c[0] for c in param_ws.get("B6:B") if c]
            elapsed = (now - last_pool_refresh).total_seconds() / 60
            if elapsed >= POOL_REFRESH_MIN:
                print("-- 종목 자동 탐색 중...")
                pool = discover_pool(manual_pool, max_picks=15)
                last_pool_refresh = now
                alert(f"종목 pool 갱신: {pool}", level="INFO")
            else:
                pool = manual_pool or list(candle_cache.keys())

            # ③-0 TradingView 신호 소비 → pool 에 추가
            while tv_signals:
                sig = tv_signals.popleft()
                tv_watch[sig["ticker"]] = sig.get("note", "")
                alert(f"TV 신호: {sig['action']} {sig['ticker']} {sig['note']}",
                      level="INFO")
            for tk in tv_watch:
                if tk not in pool:
                    pool.append(tk)
            print(f"-- Pool: {pool}")

            # ③-1 장 시작 전 아침 브리핑 (텔레그램, 하루 1회)
            if (last_briefing_date != now.date()
                    and now.time() >= dt.time(8, 30)):
                last_briefing_date = now.date()
                try:
                    briefing = morning_briefing(pool)
                    if send_telegram(briefing):
                        alert("아침 브리핑 텔레그램 발송 완료", level="INFO")
                    else:
                        alert("텔레그램 미설정/발송 실패 → 브리핑 스킵", level="WARN")
                except Exception as e:
                    alert(f"아침 브리핑 오류: {e}", level="WARN")

            # ④ 종목별 분봉 + 지표
            gpt_payload   = []
            for ticker in pool:
                try:
                    if ticker not in candle_cache:
                        df = get_minute_candle(
                            ticker,
                            start=now.replace(hour=0, minute=0,
                                              second=0, microsecond=0),
                            cnt=200)
                        candle_cache[ticker] = df
                        last_time[ticker]    = df.index[-1]
                    else:
                        df_new = get_minute_candle(
                            ticker,
                            start=last_time[ticker] + dt.timedelta(minutes=1),
                            cnt=200)
                        if not df_new.empty:
                            candle_cache[ticker] = pd.concat(
                                [candle_cache[ticker], df_new])
                            last_time[ticker] = candle_cache[ticker].index[-1]

                    df_use = candle_cache[ticker]
                except Exception as e:
                    alert(f"{ticker} 분봉 실패: {e}", level="WARN")
                    df_use = candle_cache.get(ticker, pd.DataFrame())
                    if df_use.empty:
                        continue

                if len(df_use) < MIN_CANDLE_LEN:
                    continue

                df_use = add_indicators(df_use)
                signal_rows.append(signal_row(ticker, df_use))
                rec = latest_record(ticker, df_use)
                HIST_BUF[ticker].append(rec)
                gpt_payload.append(rec)

            # ⑤ 5분마다 signal 시트 + GPT 호출
            current_stamp = (now.hour, now.minute)
            if now.minute % 5 == 0 and current_stamp != last_signal_min:
                last_signal_min = current_stamp

                if signal_rows:
                    update_signal_sheet(signal_rows)
                    signal_rows = []

                price_json  = json.dumps(
                    {tk: list(HIST_BUF[tk]) for tk in pool},
                    ensure_ascii=False)
                guidelines  = [c[0] for c in param_ws.get("D7:D") if c]
                # TV 신호 발생 종목을 GPT 컨텍스트로 전달
                news_prompt = ""
                if tv_watch:
                    news_prompt = ("트레이딩뷰 지표 신호가 발생한 종목(주목 필요): "
                                   + ", ".join(f"{t}({n})" if n else t
                                               for t, n in tv_watch.items()))

                prompt = _build_gpt_prompt(price_json, news_prompt, guidelines)

                chat = client.chat.completions.create(
                    model=OPENAI_MODEL,
                    messages=[{"role": "user", "content": prompt}],
                )
                raw      = (chat.choices[0].message.content or "").strip()
                gpt_text = re.sub(r"```[^\n]*\n|\n```", "", raw).strip()

                if not gpt_text:
                    alert("GPT 응답 없음 → 관망", level="WARN")
                else:
                    try:
                        orders = json.loads(gpt_text)
                    except json.JSONDecodeError:
                        try:
                            orders = ast.literal_eval(gpt_text)
                        except Exception:
                            orders = []

                    if not orders:
                        alert("관망 – 주문 없음", level="INFO")
                    else:
                        try:
                            process_order_batch(orders, max_pct=max_pct)
                        except Exception as e:
                            alert(f"주문 배치 오류: {e}", level="ERROR")

            err_cnt = 0

        except Exception as e:
            err_cnt += 1
            alert(f"루프 오류: {e}", level="ERROR")
            if err_cnt >= 5:
                alert("오류 5회 연속 → 종료", critical=True)
                break

        print("--- 1분 대기 ---\n")
        time.sleep(LOOP_INTERVAL_SEC)


if __name__ == "__main__":
    run_trading_loop()

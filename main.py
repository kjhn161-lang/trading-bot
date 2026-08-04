"""
자동투자봇 메인 루프.
Colab 의존성 완전 제거 → Railway (또는 로컬) 에서 직접 실행.
"""
import os, ast, json, re, time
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
from market import (get_price, get_minute_candle, get_balance,
                    get_portfolio_snapshot)
from market_us import (get_price_us, get_minute_candle_us, get_balance_us,
                       order_us, is_us_market_open, US_MAX_USD)
from indicators import add_indicators, latest_record, signal_row, safe_num
from trader import check_risk_exit, process_order_batch, liquidate_all
from discovery import discover_pool, morning_briefing
from notify import send_telegram
from report import closing_briefing, us_closing_briefing
from webhook import start_webhook_server, tv_signals
from swing import run_swing_cycle
from tg_reader import (start_tg_reader, drain_tg_picks, clear_tg_picks,
                       drain_vip_orders)
from journal import learning_summary
from strategy import get_strategy_notes
from dca import run_dca, DCA_TICKER, DCA_AMOUNT, DCA_DAY

# ── 전역 상태 ────────────────────────────────────────
tz             = ZoneInfo("Asia/Seoul")
candle_cache:  dict[str, pd.DataFrame] = {}
last_time:     dict[str, dt.datetime]  = {}
HIST_BUF       = defaultdict(lambda: deque(maxlen=15))   # 토큰 절감: 50→15
signal_rows    = []
last_signal_min = (-1, -1)
last_pool_refresh = dt.datetime.min.replace(tzinfo=tz)
POOL_REFRESH_MIN  = 30   # 종목 pool 재탐색 주기(분)
last_briefing_date: dt.date | None = None   # 아침 브리핑 발송일
last_close_report_date: dt.date | None = None   # 마감 브리핑 발송일
tv_watch: dict[str, str] = {}   # TV 신호로 추가된 종목 {ticker: note} (당일 유지)

# ── 미국장 상태 ──────────────────────────────────────
us_cache: dict[str, pd.DataFrame] = {}
US_HIST = defaultdict(lambda: deque(maxlen=15))   # 토큰 절감: 50→15
us_signal_min = (-1, -1)
us_close_report_date: dt.date | None = None
tv_watch_us: dict[str, str] = {}
last_swing_date: dt.date | None = None   # 스윙 사이클 실행일
US_ENABLED = os.environ.get("US_ENABLED", "false").lower() == "true"   # 미국장 on/off
SWING_ENABLED     = os.environ.get("SWING_ENABLED", "false").lower() == "true"
# 전량 청산 모드: LIQUIDATE_ALL=true 면 개장 후 09:05 에 전 종목 매도 → 자동 정지
LIQUIDATE_ALL     = os.environ.get("LIQUIDATE_ALL", "false").lower() == "true"
_liquidated       = False   # 청산 완료 후 매매 정지 플래그
# 리딩방(박세익) 추종 모드: 단타 지표판단 끄고 VIP 매수/매도 신호만 실행
FOLLOW_MODE       = os.environ.get("FOLLOW_MODE", "false").lower() == "true"
# 월 적립식 모드: 매달 지수 ETF 자동 매수, 매도 안 함 (그 외 매매 전부 끔)
DCA_MODE          = os.environ.get("DCA_MODE", "false").lower() == "true"
DISCOVERY_ENABLED = os.environ.get("DISCOVERY_ENABLED", "false").lower() == "true"

client = OpenAI(api_key=OPENAI_API_KEY)

# ── Param 시트 열기 ──────────────────────────────────
param_ws = open_sheet("Param")


def _build_gpt_prompt(price_json: str, news_prompt: str,
                      guidelines: list[str], holdings: str = "",
                      learning: str = "", strategy: str = "") -> str:
    answer_format = '[{"side":"BUY","ticker":"005930","qty":10}, ...]'
    return f"""
너는 유능한 주식투자 전문가야. 데이 트레이딩 조언을 해줘.
아래 누적 1분봉 지표 데이터를 분석해줘:
{price_json}

현재 내 보유종목(코드:수량): {holdings or "없음"}
※ 매도(SELL)는 위 보유종목에 대해서만 제안해. 보유하지 않은 종목은 절대 SELL 하지 마.

뉴스 데이터: {news_prompt}
매매 지침: {guidelines}
{strategy}
{learning}

지금 사야 할 종목과 팔아야 할 종목을 알려줘.
응답은 반드시 아래 JSON 형식만 출력해 (```json 같은 마크다운 절대 금지):
{answer_format}
관망이면 빈 배열 [] 만 출력.
"""


def check_risk_exit_us(stop_pct: float, tp_pct: float):
    """미국 보유종목 손절·익절."""
    try:
        bal = get_balance_us()
    except Exception as e:
        alert(f"US 잔고 조회 실패: {e}", level="WARN")
        return
    for p in bal["positions"]:
        if p["avg"] <= 0 or p["price"] <= 0:
            continue
        pnl = (p["price"] / p["avg"] - 1) * 100
        if pnl <= stop_pct or pnl >= tp_pct:
            tag = "손절" if pnl <= stop_pct else "익절"
            alert(f"🇺🇸 {p['ticker']} {tag} → 전량 매도 ({pnl:.2f}%)",
                  critical=True)
            order_us("sell", p["ticker"], p["qty"], p["price"])
        time.sleep(0.5)


def run_us_cycle(now: dt.datetime, stop_pct: float, tp_pct: float):
    """미국장 1분 사이클: 지표 수집 → 5분마다 GPT 판단·주문."""
    global us_signal_min

    check_risk_exit_us(stop_pct, tp_pct)

    pool = [c[0].strip().upper() for c in param_ws.get("C6:C") if c and c[0].strip()]
    for tk in tv_watch_us:
        if tk not in pool:
            pool.append(tk)
    if not pool:
        return
    print(f"-- US Pool: {pool}")

    for sym in pool:
        try:
            df = get_minute_candle_us(sym)
            us_cache[sym] = df
        except Exception as e:
            alert(f"US {sym} 분봉 실패: {e}", level="WARN")
            df = us_cache.get(sym, pd.DataFrame())
            if df.empty:
                continue
        if len(df) < MIN_CANDLE_LEN:
            continue
        df = add_indicators(df)
        US_HIST[sym].append(latest_record(sym, df))

    current_stamp = (now.hour, now.minute)
    if now.minute % 5 != 0 or current_stamp == us_signal_min:
        return
    us_signal_min = current_stamp

    price_json = json.dumps({s: list(US_HIST[s]) for s in pool},
                            ensure_ascii=False)
    guidelines = [c[0] for c in param_ws.get("D7:D") if c]
    tv_note = ""
    if tv_watch_us:
        tv_note = ("트레이딩뷰 신호 발생 종목: "
                   + ", ".join(f"{t}({n})" if n else t
                               for t, n in tv_watch_us.items()))
    prompt = _build_gpt_prompt(price_json, tv_note, guidelines) + \
        "\n지금은 미국 주식 시장이다. ticker 는 TSLA 같은 미국 심볼로 답해."

    chat = client.chat.completions.create(
        model=OPENAI_MODEL,
        messages=[{"role": "user", "content": prompt}])
    raw = (chat.choices[0].message.content or "").strip()
    gpt_text = re.sub(r"```[^\n]*\n|\n```", "", raw).strip()
    try:
        orders = json.loads(gpt_text)
    except Exception:
        try:
            orders = ast.literal_eval(gpt_text)
        except Exception:
            orders = []
    if not orders:
        alert("US 관망 – 주문 없음", level="INFO")
        return

    bal = {}
    try:
        bal = {p["ticker"]: p for p in get_balance_us()["positions"]}
    except Exception:
        pass

    for od in orders:
        time.sleep(0.5)
        side = od.get("side", "").lower()
        sym  = str(od.get("ticker", "")).upper()
        qty  = int(od.get("qty", 0))
        if side not in ("buy", "sell") or not sym or qty <= 0:
            continue
        try:
            price = get_price_us(sym)
        except Exception as e:
            alert(f"US {sym} 시세 실패: {e}", level="WARN")
            continue
        if side == "sell":
            held = bal.get(sym, {}).get("qty", 0)
            if held <= 0:
                alert(f"US {sym} 미보유 → 매도 스킵", level="INFO")
                continue
            order_us("sell", sym, min(qty, held), price)
        else:
            # 1회 매수 상한 (US_MAX_USD)
            max_qty = int(US_MAX_USD // price)
            if max_qty <= 0:
                alert(f"US {sym} 1주 가격(${price:.2f})이 한도 초과 → 스킵",
                      level="INFO")
                continue
            order_us("buy", sym, min(qty, max_qty), price)


def run_trading_loop():
    global signal_rows, last_signal_min, last_pool_refresh, \
        last_briefing_date, last_close_report_date, last_swing_date

    print("[✓] 트레이딩 루프 시작")
    start_webhook_server()
    start_tg_reader()
    err_cnt = 0

    while True:
        now = dt.datetime.now(tz)
        print(now.strftime("%Y-%m-%d %H:%M:%S"), "weekday:", now.weekday())

        # TradingView 신호 소비 (KR/US 분리) — 장 구분 없이 항상 처리
        while tv_signals:
            sig = tv_signals.popleft()
            if sig.get("market") == "US":
                tv_watch_us[sig["ticker"]] = sig.get("note", "")
            else:
                tv_watch[sig["ticker"]] = sig.get("note", "")
            try:
                alert(f"TV 신호: {sig['action']} {sig['ticker']} {sig['note']}",
                      level="INFO")
            except Exception:
                pass

        kr_session = (now.weekday() < 5
                      and dt.time(8, 20) <= now.time() < dt.time(15, 30))

        if not kr_session:
            # ── 한국장 마감 브리핑 (평일 15:30 이후 1회) ──
            if (now.weekday() < 5 and now.time() >= dt.time(15, 30)
                    and last_close_report_date != now.date()):
                last_close_report_date = now.date()
                try:
                    if send_telegram(closing_briefing()):
                        alert("마감 브리핑 텔레그램 발송 완료", level="INFO")
                except Exception as e:
                    alert(f"마감 브리핑 오류: {e}", level="WARN")
                HIST_BUF.clear()
                candle_cache.clear()
                last_time.clear()
                tv_watch.clear()
                clear_tg_picks()
                signal_rows = []

            # ── 미국장 사이클 (US_ENABLED=true 일 때만) ──
            if US_ENABLED and is_us_market_open(now):
                try:
                    P = load_params(param_ws)
                    run_us_cycle(now,
                                 float(P.get("STOP_PCT", DEFAULT_STOP_PCT)),
                                 float(P.get("TAKE_PCT", DEFAULT_TAKE_PCT)))
                except Exception as e:
                    alert(f"US 루프 오류: {e}", level="ERROR")
                time.sleep(LOOP_INTERVAL_SEC)
                continue

            # ── 미국장 마감 브리핑 (KST 새벽, 1회) ──
            if (US_ENABLED
                    and dt.time(5, 0) <= now.time() < dt.time(8, 20)
                    and now.weekday() in (1, 2, 3, 4, 5)   # 화~토 새벽
                    and us_close_report_date != now.date()):
                globals()["us_close_report_date"] = now.date()
                try:
                    if send_telegram(us_closing_briefing()):
                        alert("US 마감 브리핑 발송 완료", level="INFO")
                except Exception as e:
                    alert(f"US 마감 브리핑 오류: {e}", level="WARN")
                US_HIST.clear()
                us_cache.clear()
                tv_watch_us.clear()

            time.sleep(120)
            continue

        # 장 시작 전 히스토리 리셋
        if now.time() < dt.time(9, 0) and HIST_BUF:
            HIST_BUF.clear()
            candle_cache.clear()
            last_time.clear()

        # ★ 월 적립식 모드: 매달 1회 ETF 매수만 하고 그 외 매매는 전부 생략
        if DCA_MODE:
            try:
                run_dca(now)
            except Exception as e:
                alert(f"[적립] 오류: {e}", level="WARN")
            time.sleep(LOOP_INTERVAL_SEC)
            continue

        try:
            # ① 파라미터 로드
            P        = load_params(param_ws)
            stop_pct = float(P.get("STOP_PCT", DEFAULT_STOP_PCT))
            tp_pct   = float(P.get("TAKE_PCT", DEFAULT_TAKE_PCT))
            max_pct  = float(P.get("MAX_POS_PCT", DEFAULT_MAX_PCT * 100)) / 100
            print(f"-- STOP {stop_pct}%  TP {tp_pct}%  MAX {max_pct*100:.0f}%")

            # ①-0 전량 청산 모드: 09:05 이후 1회 전 종목 매도 → 이후 매매 정지
            if LIQUIDATE_ALL:
                global _liquidated
                if not _liquidated and now.time() >= dt.time(9, 5):
                    liquidate_all(include_manual=True)
                    _liquidated = True
                    try:
                        send_telegram(
                            "🛑 전량 청산 완료 — 봇 매매를 정지합니다.\n"
                            "다시 매매하려면 Railway 에서 LIQUIDATE_ALL 을 false 로 바꾸세요.")
                    except Exception:
                        pass
                if _liquidated:
                    print("--- 청산 완료: 매매 정지 상태 ---")
                    time.sleep(LOOP_INTERVAL_SEC)
                    continue

            # ②-0 스윙 사이클 (SWING_ENABLED=true 일 때만, 하루 1회 09:10 이후)
            if (SWING_ENABLED and last_swing_date != now.date()
                    and now.time() >= dt.time(9, 10)):
                last_swing_date = now.date()
                try:
                    run_swing_cycle(param_ws)
                except Exception as e:
                    alert(f"[스윙] 사이클 오류: {e}", level="ERROR")

            # ② 손절·익절 검사 (안전장치 — 어느 모드든 유지)
            check_risk_exit(stop_pct, tp_pct)

            # ②-1 리딩방(박세익) 추종 모드: 단타 지표판단 대신 VIP 신호만 실행
            if FOLLOW_MODE:
                vips = drain_vip_orders()
                if vips:
                    orders = [{"side": v["action"], "ticker": v["ticker"],
                               "qty": 99999}   # 수량은 한도·현금으로 자동 조정
                              for v in vips]
                    src = {v["ticker"]: "박세익VIP" for v in vips}
                    alert(f"[추종] 박세익 신호 실행: "
                          f"{[(v['action'], v['ticker']) for v in vips]}",
                          level="INFO")
                    try:
                        process_order_batch(orders, max_pct=max_pct, sources=src)
                    except Exception as e:
                        alert(f"[추종] 주문 오류: {e}", level="ERROR")
                print("--- 추종모드 대기 ---")
                time.sleep(LOOP_INTERVAL_SEC)
                continue

            # ③ 종목 pool (Param 시트 B6:B + 자동 탐색)
            manual_pool = [c[0] for c in param_ws.get("B6:B") if c]
            elapsed = (now - last_pool_refresh).total_seconds() / 60
            if DISCOVERY_ENABLED and elapsed >= POOL_REFRESH_MIN:
                print("-- 종목 자동 탐색 중...")
                pool = discover_pool(manual_pool, max_picks=15)
                last_pool_refresh = now
                alert(f"종목 pool 갱신: {pool}", level="INFO")
            else:
                pool = manual_pool or list(candle_cache.keys())

            for tk in tv_watch:
                if tk not in pool:
                    pool.append(tk)

            # 텔레그램 리딩방 신호 → pool 추가 (KR 코드)
            tg_kr, _tg_us = drain_tg_picks()
            for tk in tg_kr:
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

            # 장 시작(09:00) 전에는 분봉이 없으므로 종목 처리 스킵 (소음 방지)
            if now.time() < dt.time(9, 0):
                print("--- 개장 전 대기 ---")
                time.sleep(LOOP_INTERVAL_SEC)
                continue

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

                # 2번: 예수금 부족하면 GPT 단타 호출 자체를 스킵 (토큰 절약)
                #   손절·익절은 check_risk_exit 가 GPT 없이 계속 처리하므로 안전
                _cash = None
                _holdings_str = ""
                try:
                    _snap = get_portfolio_snapshot()
                    _cash = _snap["cash"]
                    _holdings_str = ", ".join(
                        f"{p['ticker']}:{p['qty']}" for p in _snap["positions"])
                except Exception:
                    pass

                if _cash is not None and _cash <= 50000:
                    alert(f"예수금 {_cash:,.0f}원 → GPT 단타 호출 스킵(토큰 절약)",
                          level="INFO")
                else:
                    price_json  = json.dumps(
                        {tk: list(HIST_BUF[tk]) for tk in pool},
                        ensure_ascii=False)
                    guidelines  = [c[0] for c in param_ws.get("D7:D") if c]
                    # TV·텔레그램 신호를 GPT 컨텍스트로 전달
                    news_parts = []
                    if tv_watch:
                        news_parts.append(
                            "트레이딩뷰 지표 신호 종목: "
                            + ", ".join(f"{t}({n})" if n else t
                                        for t, n in tv_watch.items()))
                    tg_kr, _tg_us = drain_tg_picks()
                    if tg_kr:
                        news_parts.append(
                            "★텔레그램 리딩방 의견(중요하게 반영): "
                            + " / ".join(f"{t} {n}" for t, n in tg_kr.items()))
                    news_prompt = "\n".join(news_parts)

                    # 매매 소스 태깅 맵 (학습 저널용)
                    src_map = {}
                    for t in tv_watch:
                        src_map[t] = "트레이딩뷰"
                    for t, n in tg_kr.items():
                        src_map[t] = "박세익VIP" if "VIP(" in n else "리딩방"

                    prompt = _build_gpt_prompt(price_json, news_prompt,
                                               guidelines, _holdings_str,
                                               learning_summary(),
                                               get_strategy_notes())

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
                                process_order_batch(orders, max_pct=max_pct,
                                                    sources=src_map)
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

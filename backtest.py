"""
[로컬 실행 전용] 백테스트 / 전략 검증 도구. Railway 에는 배포 안 함.

세 가지 분석:
  A. 박세익 신호 사후검증  — TelegramFeed 신호를 과거 주가와 대조
  B. 실제 거래 성적        — TradeJournal 소스별 승률·수익률
  C. 지표 규칙 백테스트    — RSI(14)<30 매수 규칙을 과거 일봉에 적용

과거 주가는 네이버 무료 시세(KIS 키 불필요). 시트 읽기는 service_account.json.

실행:
  python backtest.py           # 세 가지 다
  python backtest.py A|B|C     # 특정 분석만
"""
import sys, re, json, datetime as dt
import requests
import pandas as pd
import gspread
from google.oauth2.service_account import Credentials

SPREAD_ID = "1MpGdG1xh3CVxTfdC4kV5u09IaS3-KE8bZ8-w39c63CA"
SA_FILE = r"C:\Users\김지훈\Downloads\service_account.json"
_H = {"User-Agent": "Mozilla/5.0"}

_scopes = ["https://www.googleapis.com/auth/spreadsheets",
           "https://www.googleapis.com/auth/drive"]
_gc = gspread.authorize(
    Credentials.from_service_account_file(SA_FILE, scopes=_scopes))


def _sheet(title):
    try:
        return _gc.open_by_key(SPREAD_ID).worksheet(title).get_all_values()
    except Exception:
        return []


# ── 네이버 일봉 ──────────────────────────────────────
_price_cache = {}


def naver_daily(code: str, months: int = 12) -> pd.DataFrame:
    if code in _price_cache:
        return _price_cache[code]
    end = dt.date.today()
    start = end - dt.timedelta(days=months * 31)
    url = (f"https://api.finance.naver.com/siseJson.naver?symbol={code}"
           f"&requestType=1&startTime={start:%Y%m%d}&endTime={end:%Y%m%d}"
           f"&timeframe=day")
    try:
        txt = requests.get(url, headers=_H, timeout=10).text
        rows = json.loads(txt.replace("'", '"'))
        df = pd.DataFrame(rows[1:], columns=["date", "open", "high", "low",
                                             "close", "vol", "frgn"])
        df["date"] = pd.to_datetime(df["date"], format="%Y%m%d")
        for c in ("open", "high", "low", "close"):
            df[c] = df[c].astype(float)
        df = df.set_index("date").sort_index()
        _price_cache[code] = df
        return df
    except Exception:
        return pd.DataFrame()


def _rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1/n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1/n, adjust=False).mean()
    rs = up / dn.replace(0, 1e-9)
    return 100 - 100 / (1 + rs)


def _fwd_returns(df, signal_date, horizons=(1, 3, 5, 10)):
    """신호일 종가 대비 +N영업일 수익률(%)."""
    idx = df.index[df.index >= pd.Timestamp(signal_date)]
    if len(idx) == 0:
        return None
    base = df.loc[idx[0], "close"]
    out = {}
    for h in horizons:
        if len(idx) > h:
            out[h] = round((df.loc[idx[h], "close"] / base - 1) * 100, 2)
    # 최대상승/최대하락 (10영업일 내)
    window = df.loc[idx[0]:].head(11)["close"]
    if len(window) > 1:
        out["max"] = round((window.max() / base - 1) * 100, 2)
        out["min"] = round((window.min() / base - 1) * 100, 2)
    return out


# ── A. 박세익 신호 사후검증 ──────────────────────────
def analyze_signals(vip_only=False):
    print("\n" + "=" * 55)
    print("A. " + ("박세익(VIP) 신호만" if vip_only else "전체 리딩방")
          + " 신호 사후검증")
    print("=" * 55)
    rows = _sheet("TelegramFeed")[1:]
    signals = []
    for r in rows:
        if len(r) < 4:
            continue
        when, _ch, tickers, summary = r[0], r[1], r[2], r[3]
        if vip_only and "VIP" not in _ch:
            continue
        text = f"{tickers} {summary}"
        codes = set(re.findall(r"\d{6}", text))
        if not codes:
            continue
        action = "매도" if "매도" in summary else "매수"   # 기본 매수
        try:
            d = pd.to_datetime(when[:10])
        except Exception:
            continue
        for c in codes:
            signals.append((d, c, action))

    buys = [s for s in signals if s[2] == "매수"]
    print(f"수집된 매수 신호: {len(buys)}건 "
          f"(표본이 작으면 신뢰도 낮음)")
    if not buys:
        print("→ 아직 신호 데이터가 부족합니다.")
        return

    agg = {1: [], 3: [], 5: [], 10: [], "max": [], "min": []}
    detail = []
    for d, code, _ in buys:
        df = naver_daily(code)
        if df.empty:
            continue
        rr = _fwd_returns(df, d)
        if not rr:
            continue
        for k in agg:
            if k in rr:
                agg[k].append(rr[k])
        detail.append((d.date(), code, rr))

    for k in (1, 3, 5, 10):
        v = agg[k]
        if v:
            win = sum(1 for x in v if x > 0) / len(v) * 100
            print(f"  +{k:>2}일 후: 평균 {sum(v)/len(v):+.2f}%  "
                  f"승률 {win:.0f}%  (n={len(v)})")
    if agg["max"]:
        print(f"  10일내 최대상승 평균 {sum(agg['max'])/len(agg['max']):+.2f}% / "
              f"최대하락 평균 {sum(agg['min'])/len(agg['min']):+.2f}%")


# ── B. 실제 거래 성적 ────────────────────────────────
def analyze_journal():
    print("\n" + "=" * 55)
    print("B. 실제 거래 성적 (TradeJournal)")
    print("=" * 55)
    rows = _sheet("TradeJournal")[1:]
    if not rows:
        print("→ 아직 거래 기록이 없습니다.")
        return
    src_stats = {}
    open_cnt = 0
    for r in rows:
        if len(r) < 10:
            continue
        source, status, pnl = r[3], r[9], r[8]
        if status == "CLOSED" and pnl not in ("", None):
            try:
                src_stats.setdefault(source or "기타", []).append(float(pnl))
            except ValueError:
                pass
        elif status == "OPEN":
            open_cnt += 1
    print(f"청산 완료 거래: {sum(len(v) for v in src_stats.values())}건 / "
          f"보유중(OPEN): {open_cnt}건")
    for src, pnls in src_stats.items():
        n = len(pnls)
        win = sum(1 for p in pnls if p > 0) / n * 100
        print(f"  [{src}] {n}건  승률 {win:.0f}%  평균 {sum(pnls)/n:+.2f}%  "
              f"최고 {max(pnls):+.1f}% 최저 {min(pnls):+.1f}%")


# ── C. 지표 규칙 백테스트 (RSI<30 매수) ──────────────
def backtest_rule(codes=None, rsi_buy=30, take=5.0, stop=-5.0, max_days=10):
    print("\n" + "=" * 55)
    print(f"C. 지표 규칙 백테스트  (RSI<{rsi_buy} 매수 → +{take}%/{stop}% "
          f"또는 {max_days}일 청산)")
    print("=" * 55)
    if not codes:
        b = _sheet("Param")
        codes = [r[1].strip() for r in b[5:]
                 if len(r) > 1 and re.fullmatch(r"\d{6}", r[1].strip())]
    codes = codes or ["005930", "000660"]
    trades = []
    for code in codes:
        df = naver_daily(code)
        if len(df) < 30:
            continue
        df["rsi"] = _rsi(df["close"])
        i = 15
        while i < len(df) - 1:
            if df["rsi"].iloc[i] < rsi_buy:
                entry = df["close"].iloc[i]
                exit_ret = None
                for j in range(i + 1, min(i + 1 + max_days, len(df))):
                    ret = (df["close"].iloc[j] / entry - 1) * 100
                    if ret >= take or ret <= stop:
                        exit_ret = ret
                        i = j
                        break
                if exit_ret is None:
                    exit_ret = (df["close"].iloc[min(i + max_days, len(df)-1)]
                                / entry - 1) * 100
                    i = i + max_days
                trades.append(exit_ret)
            i += 1
    print(f"대상 종목 {len(codes)}개, 매매 시뮬레이션 {len(trades)}건")
    if trades:
        win = sum(1 for t in trades if t > 0) / len(trades) * 100
        print(f"  승률 {win:.0f}%  평균수익 {sum(trades)/len(trades):+.2f}%  "
              f"누적 {sum(trades):+.1f}%")
    else:
        print("  → 조건을 만족한 매매가 없습니다.")


# ── 대표 전략 비교 ───────────────────────────────────
# 검증용 대표 종목 바스켓 (대형주 위주)
BASKET = ["005930", "000660", "035420", "005380", "035720",
          "373220", "207940", "000270", "005490", "068270"]


def _strat_rsi(df, take=5.0, stop=-5.0, maxd=10):
    r = _rsi(df["close"]); c = df["close"].values; out = []
    i = 15
    while i < len(df) - 1:
        if r.iloc[i] < 30:
            e = c[i]; ret = None
            for j in range(i + 1, min(i + 1 + maxd, len(df))):
                x = (c[j] / e - 1) * 100
                if x >= take or x <= stop:
                    ret = x; i = j; break
            if ret is None:
                ret = (c[min(i + maxd, len(df) - 1)] / e - 1) * 100; i += maxd
            out.append(ret)
        i += 1
    return out


def _strat_ma(df):
    s20 = df["close"].rolling(20).mean(); s60 = df["close"].rolling(60).mean()
    c = df["close"].values; out = []; entry = None
    for i in range(60, len(df)):
        golden = s20.iloc[i] > s60.iloc[i] and s20.iloc[i-1] <= s60.iloc[i-1]
        dead = s20.iloc[i] < s60.iloc[i] and s20.iloc[i-1] >= s60.iloc[i-1]
        if entry is None and golden:
            entry = c[i]
        elif entry is not None and dead:
            out.append((c[i] / entry - 1) * 100); entry = None
    return out


def _strat_breakout(df, n=20, hold=10, stop=-5.0):
    hi = df["close"].rolling(n).max().shift(1); c = df["close"].values; out = []
    i = n
    while i < len(df) - 1:
        if c[i] > (hi.iloc[i] or 0):
            e = c[i]; ret = None
            for j in range(i + 1, min(i + 1 + hold, len(df))):
                x = (c[j] / e - 1) * 100
                if x <= stop:
                    ret = x; i = j; break
            if ret is None:
                ret = (c[min(i + hold, len(df) - 1)] / e - 1) * 100; i += hold
            out.append(ret)
        i += 1
    return out


def _report(name, trades, hold_rets):
    if trades:
        win = sum(1 for t in trades if t > 0) / len(trades) * 100
        avg = sum(trades) / len(trades)
        print(f"  {name:12s} 매매 {len(trades):3d}건  승률 {win:4.0f}%  "
              f"거래당평균 {avg:+5.2f}%  종목평균누적 {sum(hold_rets)/len(hold_rets):+6.1f}%"
              if hold_rets else "")
    else:
        print(f"  {name:12s} 매매 없음")


def compare_strategies(codes=None, months=12):
    print("\n" + "=" * 62)
    print(f"대표 전략 비교  (대형주 {len(codes or BASKET)}종목, 최근 {months}개월)")
    print("=" * 62)
    codes = codes or BASKET
    res = {"역추세RSI": ([], []), "추세MA교차": ([], []),
           "돌파20일": ([], []), "단순보유": ([], [])}
    for code in codes:
        df = naver_daily(code, months)
        if len(df) < 70:
            continue
        for name, fn in (("역추세RSI", _strat_rsi),
                         ("추세MA교차", _strat_ma),
                         ("돌파20일", _strat_breakout)):
            t = fn(df)
            res[name][0].extend(t)
            res[name][1].append(sum(t))
        bh = (df["close"].iloc[-1] / df["close"].iloc[0] - 1) * 100
        res["단순보유"][0].append(bh); res["단순보유"][1].append(bh)
    print(f"  {'전략':12s} {'결과'}")
    for name, (trades, holds) in res.items():
        _report(name, trades, holds)
    print("\n  ※ '거래당평균'=한 번 매매의 평균 손익, "
          "'종목평균누적'=종목별 전체기간 합산 손익 평균")


# ── 저빈도 전략 엄밀 백테스트 ─────────────────────────
# 수수료·세금 (편도, 비율). ETF 는 증권거래세 면제
_FEE = 0.00015                # 매매 수수료(편도)
_TAX_STOCK = 0.0023           # 국내주식 매도세 (ETF는 0)


def _metrics(equity: list[float], years: float):
    """총수익률, CAGR, MDD(최대낙폭) 계산."""
    if not equity or equity[0] <= 0:
        return 0, 0, 0
    total = (equity[-1] / equity[0] - 1) * 100
    cagr = ((equity[-1] / equity[0]) ** (1 / max(years, 0.1)) - 1) * 100
    peak = equity[0]; mdd = 0
    for v in equity:
        peak = max(peak, v)
        mdd = min(mdd, (v / peak - 1) * 100)
    return round(total, 1), round(cagr, 1), round(mdd, 1)


def _strat_buyhold(df, is_etf):
    c = df["close"].values
    fee = (1 - _FEE)
    eq = [c[i] / c[0] for i in range(len(c))]
    # 진입 수수료만 반영 (청산 안 함)
    eq = [e * fee for e in eq]
    return eq, 0


def _strat_dca(df, is_etf, monthly=1.0):
    """매월 첫 거래일 일정액 매수 → 계속 보유. equity=평가액/총투입."""
    c = df["close"]
    invested = 0.0; shares = 0.0; eq = []; buys = 0
    last_month = None
    for date, price in c.items():
        ym = (date.year, date.month)
        if ym != last_month:            # 이달 첫 거래일 매수
            last_month = ym
            invested += monthly
            shares += monthly * (1 - _FEE) / price
            buys += 1
        eq.append(shares * price / invested if invested else 1.0)
    return eq, buys


def _strat_ma200(df, is_etf):
    """200일선 위면 보유, 아래로 이탈 시 전량 현금 (추세필터)."""
    c = df["close"]; ma = c.rolling(200).mean()
    cash = 1.0; shares = 0.0; eq = []; trades = 0
    tax = 0 if is_etf else _TAX_STOCK
    for i, (date, price) in enumerate(c.items()):
        if i >= 200:
            above = price > ma.iloc[i]
            if above and shares == 0:                 # 매수
                shares = cash * (1 - _FEE) / price; cash = 0; trades += 1
            elif (not above) and shares > 0:          # 매도
                cash = shares * price * (1 - _FEE - tax); shares = 0; trades += 1
        eq.append(cash + shares * price)
    base = eq[199] if len(eq) > 200 else eq[0]
    eq = [e / base for e in eq[199:]] if len(eq) > 200 else eq
    return eq, trades


def compare_lowfreq():
    targets = {"069500 KODEX200": ("069500", True),
               "379800 KODEX美S&P500": ("379800", True)}
    print("\n" + "=" * 68)
    print("저빈도 전략 백테스트 (지수 ETF, 2020~현재, 수수료·세금 반영)")
    print("=" * 68)
    for label, (code, is_etf) in targets.items():
        df = naver_daily(code, months=80)
        if len(df) < 250:
            print(f"\n[{label}] 데이터 부족")
            continue
        years = len(df) / 252
        print(f"\n[{label}]  ({df.index[0].date()} ~ {df.index[-1].date()}, "
              f"약 {years:.1f}년)")
        print(f"  {'전략':16s} {'총수익':>8s} {'연환산':>8s} {'최대낙폭':>8s} {'매매':>5s}")
        for name, fn in (("단순보유", _strat_buyhold),
                         ("월적립DCA", _strat_dca),
                         ("200일선필터", _strat_ma200)):
            eq, trades = fn(df, is_etf)
            t, cagr, mdd = _metrics(eq, years)
            print(f"  {name:16s} {t:+7.1f}% {cagr:+7.1f}% {mdd:+7.1f}% {trades:5d}")
    print("\n  ※ 총수익=전체기간, 연환산(CAGR)=연평균, 최대낙폭(MDD)=고점대비 최대 하락")
    print("  ※ 낙폭이 작을수록 '버티기 쉬운' 전략. DCA는 매달 투입 기준이라 총수익 개념이 다름")


if __name__ == "__main__":
    which = sys.argv[1].upper() if len(sys.argv) > 1 else "ALL"
    if which == "VIP":
        analyze_signals(vip_only=True)
        sys.exit()
    if which in ("CMP", "COMPARE"):
        compare_strategies()
        sys.exit()
    if which in ("LOW", "LOWFREQ"):
        compare_lowfreq()
        sys.exit()
    if which in ("A", "ALL"):
        analyze_signals()
    if which in ("B", "ALL"):
        analyze_journal()
    if which in ("C", "ALL"):
        backtest_rule()
    print("\n※ 표본이 적거나 기간이 짧으면 결과 신뢰도가 낮습니다. "
          "과거 수익은 미래를 보장하지 않습니다.")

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
def analyze_signals():
    print("\n" + "=" * 55)
    print("A. 박세익/리딩방 신호 사후검증")
    print("=" * 55)
    rows = _sheet("TelegramFeed")[1:]
    signals = []
    for r in rows:
        if len(r) < 4:
            continue
        when, _ch, tickers, summary = r[0], r[1], r[2], r[3]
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


if __name__ == "__main__":
    which = sys.argv[1].upper() if len(sys.argv) > 1 else "ALL"
    if which in ("A", "ALL"):
        analyze_signals()
    if which in ("B", "ALL"):
        analyze_journal()
    if which in ("C", "ALL"):
        backtest_rule()
    print("\n※ 표본이 적거나 기간이 짧으면 결과 신뢰도가 낮습니다. "
          "과거 수익은 미래를 보장하지 않습니다.")

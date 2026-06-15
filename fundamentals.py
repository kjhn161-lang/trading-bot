"""
재무·애널리스트 데이터 수집 (네이버 금융, 무료).
스윙 트레이딩 판단용. 실패 시 빈 dict 반환 (봇 중단 방지).
"""
import re
import requests
from bs4 import BeautifulSoup

_H = {"User-Agent": "Mozilla/5.0"}

# cop_analysis 표의 행 순서(고정): 인덱스 → 키
_COP_ROWS = [
    "매출액", "영업이익", "당기순이익", "영업이익률", "순이익률",
    "ROE", "부채비율", "당좌비율", "유보율", "EPS", "PER", "BPS",
]


def _to_float(s):
    try:
        return float(str(s).replace(",", "").replace("%", "").strip())
    except (ValueError, AttributeError):
        return None


def get_fundamentals(code: str) -> dict:
    """
    반환 예:
      {"per":27.24,"pbr":4.69,"eps":12372,"div_yield":0.5,
       "opinion":4.04,"opinion_label":"매수","target_price":437500,
       "roe":10.85,"debt_ratio":183.27,"op_margin":13.07,
       "rev_growth":10.9,"op_growth":33.2}   # 성장률은 최근 연간 YoY(%)
    """
    try:
        r = requests.get(f"https://finance.naver.com/item/main.naver?code={code}",
                         headers=_H, timeout=10)
        html = r.content.decode("utf-8", errors="replace")
    except Exception:
        return {}

    soup = BeautifulSoup(html, "html.parser")
    out = {"code": code}

    # ① 현재 밸류에이션 지표
    for key, sel in (("per", "#_per"), ("eps", "#_eps"),
                     ("pbr", "#_pbr"), ("div_yield", "#_dvr")):
        em = soup.select_one(sel)
        if em:
            out[key] = _to_float(em.get_text())

    # ② 투자의견·목표주가
    flat = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
    m = re.search(r"목표주가\s*([\d.]+)\s*(\S+)\s*l\s*([\d,]+)", flat)
    if m:
        out["opinion"]       = _to_float(m.group(1))
        out["opinion_label"] = m.group(2)
        out["target_price"]  = _to_float(m.group(3))

    # ③ 기업실적분석 표 (행 순서 기반)
    tbl = soup.select_one("div.cop_analysis table")
    if tbl:
        rows = {}
        for i, tr in enumerate(tbl.select("tbody tr")):
            if i >= len(_COP_ROWS):
                break
            vals = [td.get_text(strip=True) for td in tr.select("td")]
            rows[_COP_ROWS[i]] = vals
        # 연간 컬럼: 0,1,2 = 직전3년 / 인덱스 2가 최근 확정연도
        def annual(key, idx):
            v = rows.get(key, [])
            return _to_float(v[idx]) if len(v) > idx else None

        out["roe"]       = annual("ROE", 2)
        out["debt_ratio"] = annual("부채비율", 2)
        out["op_margin"] = annual("영업이익률", 2)

        # 최근 연간 YoY 성장률(%) = (올해-작년)/|작년|
        for key, name in (("매출액", "rev_growth"), ("영업이익", "op_growth")):
            cur, prev = annual(key, 2), annual(key, 1)
            if cur is not None and prev not in (None, 0):
                out[name] = round((cur - prev) / abs(prev) * 100, 1)

    return out


def fundamentals_summary(code: str) -> dict:
    """GPT 프롬프트용 간결 dict (None 키 제거)."""
    f = get_fundamentals(code)
    return {k: v for k, v in f.items() if v is not None}

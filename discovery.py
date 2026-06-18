"""
종목 자동 탐색 모듈.
1. 네이버 금융 뉴스 RSS
2. 거래량/가격 급등 스크리닝 (KIS API)
3. 네이버 증권 토론방 언급 빈도
4. Twitter/X $티커 언급 (TWITTER_BEARER_TOKEN 환경변수 필요)
5. GPT가 위 4개 소스를 종합해 관심종목 리스트 반환
"""
import os, re, json, time
import requests
from bs4 import BeautifulSoup
from openai import OpenAI
from config import OPENAI_API_KEY, OPENAI_MODEL
from market import get_volume_leaders, get_stock_names

client = OpenAI(api_key=OPENAI_API_KEY)

TWITTER_BEARER = os.environ.get("TWITTER_BEARER_TOKEN", "")


# ── 1. 네이버 금융 뉴스 RSS ──────────────────────────
def fetch_naver_finance_news(max_items: int = 20) -> list[str]:
    """최신 네이버 금융 뉴스 헤드라인 수집."""
    url = "https://finance.naver.com/news/news_list.naver?mode=LSS2D&section_id=101&section_id2=258"
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        r = requests.get(url, headers=headers, timeout=10)
        soup = BeautifulSoup(r.text, "html.parser")
        headlines = [a.get_text(strip=True)
                     for a in soup.select("dd.articleSubject a, dt.articleSubject a")]
        return headlines[:max_items]
    except Exception:
        return []


# ── 2. 거래량/가격 급등 ──────────────────────────────
def fetch_volume_leaders(top_n: int = 20) -> list[str]:
    """KIS API 거래량 상위 티커."""
    try:
        return get_volume_leaders(top_n=top_n)
    except Exception:
        return []


# ── 3. 네이버 검색상위 종목 (개인투자자 관심도) ───────
def fetch_naver_discussion(top_n: int = 10) -> list[dict]:
    """
    네이버 증권 '검색상위 종목' 페이지 기반.
    (기존 토론방 페이지가 폐지되어 검색 관심도로 대체)
    """
    url = "https://finance.naver.com/sise/lastsearch2.naver"
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        r = requests.get(url, headers=headers, timeout=10)
        r.encoding = "euc-kr"
        soup = BeautifulSoup(r.text, "html.parser")
        results = []
        for a in soup.select("a.tltle"):
            m = re.search(r"code=(\d{6})", a.get("href", ""))
            if m:
                results.append({"ticker": m.group(1),
                                "name": a.get_text(strip=True)})
            if len(results) >= top_n:
                break
        return results
    except Exception:
        return []


# ── 4. Twitter/X $티커 언급 ──────────────────────────
def fetch_twitter_mentions(query: str = "$005930 OR $000660 lang:ko",
                            max_results: int = 20) -> list[str]:
    """Twitter v2 Recent Search. TWITTER_BEARER_TOKEN 필요."""
    if not TWITTER_BEARER:
        return []
    url = "https://api.twitter.com/2/tweets/search/recent"
    headers = {"Authorization": f"Bearer {TWITTER_BEARER}"}
    params  = {"query": query, "max_results": max_results,
                "tweet.fields": "text"}
    try:
        r = requests.get(url, headers=headers, params=params, timeout=10)
        r.raise_for_status()
        return [t["text"] for t in r.json().get("data", [])]
    except Exception:
        return []


# ── 5. GPT 종합 종목 탐색 ────────────────────────────
def discover_pool(current_pool: list[str],
                  max_picks: int = 10) -> list[str]:
    """
    4개 소스 데이터를 GPT에 넘겨 관심종목 티커 리스트를 반환.
    기존 pool 과 합쳐서 중복 제거.
    """
    news       = fetch_naver_finance_news(20)
    vol_lead   = fetch_volume_leaders(20)
    discussion = fetch_naver_discussion(10)
    tweets     = fetch_twitter_mentions(max_results=20)

    context = json.dumps({
        "naver_news_headlines": news,
        "volume_leaders_tickers": vol_lead,
        "naver_discussion_top": discussion,
        "twitter_snippets": tweets,
    }, ensure_ascii=False)

    prompt = f"""
너는 한국 주식 데이 트레이딩 전문가야.
아래 데이터를 보고 오늘 단기 매매에 유망할 종목 코드(6자리)를 최대 {max_picks}개 골라줘.

데이터:
{context}

응답은 반드시 JSON 배열만 출력해 (예: ["005930","000660"]).
다른 텍스트는 절대 포함하지 마.
"""
    try:
        resp = client.chat.completions.create(
            model=OPENAI_MODEL,
            messages=[{"role": "user", "content": prompt}],
            timeout=30,
        )
        raw  = resp.choices[0].message.content.strip()
        raw  = re.sub(r"```[^\n]*\n|\n```", "", raw).strip()
        picks = json.loads(raw)
        if not isinstance(picks, list):
            picks = []
    except Exception:
        picks = []

    # 시트 수동 종목 우선, GPT 추천은 남는 자리에 추가
    combined = list(dict.fromkeys(current_pool + picks))
    return combined[:max(max_picks, len(current_pool))]


# ── 6. 아침 브리핑 (텔레그램용) ──────────────────────
def morning_briefing(pool: list[str]) -> str:
    """
    봇이 보는 4개 소스 데이터를 GPT로 요약한 장 시작 브리핑 텍스트 생성.
    """
    news       = fetch_naver_finance_news(20)
    vol_lead   = fetch_volume_leaders(20)
    discussion = fetch_naver_discussion(10)
    tweets     = fetch_twitter_mentions(max_results=20)

    context = json.dumps({
        "naver_news_headlines": news,
        "volume_leaders_tickers": vol_lead,
        "naver_search_top": discussion,
        "twitter_snippets": tweets,
        "today_trading_pool": [{"ticker": c, "name": n}
                               for c, n in get_stock_names(pool).items()],
    }, ensure_ascii=False)

    prompt = f"""
너는 주식 데이 트레이딩 보조 비서야. 아래는 자동매매 봇이 오늘 장 시작 전에 수집한 데이터야.
{context}

이걸 바탕으로 한국어로 간결한 아침 브리핑을 작성해줘. 형식:

📈 오늘의 시장 브리핑 (날짜)

1️⃣ 주요 뉴스 요약 (3~5줄, 시장에 영향 큰 것 위주)
2️⃣ 거래량/관심 상위 종목 (종목명과 코드, 눈에 띄는 흐름)
3️⃣ 오늘 봇이 모니터링할 종목 pool 과 그 이유
4️⃣ 오늘 주의할 점 한 줄

마크다운 기호(#, *) 없이 일반 텍스트와 이모지만 사용해.
종목을 언급할 때는 반드시 "종목명(코드)" 형식으로 써. 예: 삼성전자(005930).
종목명은 데이터의 name 필드에 있어. name이 없고 네가 확실히 아는 종목이 아니면 코드만 쓰되 "(이름 미확인)"을 붙여.
"""
    try:
        resp = client.chat.completions.create(
            model=OPENAI_MODEL,
            messages=[{"role": "user", "content": prompt}],
            timeout=60,
        )
        return (resp.choices[0].message.content or "").strip()
    except Exception as e:
        return f"📈 아침 브리핑 생성 실패: {e}\n수집 데이터 요약 — 뉴스 {len(news)}건, 거래량상위 {len(vol_lead)}종목, 관심상위 {len(discussion)}종목, pool: {pool}"

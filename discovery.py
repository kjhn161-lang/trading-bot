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
from market import get_volume_leaders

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
                     for a in soup.select("dl.articleSubject a")]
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


# ── 3. 네이버 증권 토론방 언급 ────────────────────────
def fetch_naver_discussion(top_n: int = 10) -> list[dict]:
    """
    종목 토론방 전체 목록에서 최근 1시간 내 게시글이 많은 종목을 추린다.
    (상세 크롤링 없이 종토 메인 페이지 기반)
    """
    url = "https://finance.naver.com/opinion/"
    headers = {"User-Agent": "Mozilla/5.0"}
    counts: dict[str, int] = {}
    try:
        r = requests.get(url, headers=headers, timeout=10)
        soup = BeautifulSoup(r.text, "html.parser")
        for a in soup.select("td.name a"):
            code_match = re.search(r"code=(\d{6})", a.get("href", ""))
            if code_match:
                code = code_match.group(1)
                counts[code] = counts.get(code, 0) + 1
        top = sorted(counts.items(), key=lambda x: x[1], reverse=True)[:top_n]
        return [{"ticker": t, "mentions": c} for t, c in top]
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

    # 기존 pool 과 합산, 중복 제거, 최대 max_picks
    combined = list(dict.fromkeys(picks + current_pool))
    return combined[:max_picks]

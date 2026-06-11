"""
장 마감 손익 브리핑 (텔레그램용).
"""
import datetime as dt
from zoneinfo import ZoneInfo

import gspread

from market import get_portfolio_snapshot
from sheets import open_sheet


def _today_trades() -> list[list]:
    """오늘 날짜 거래로그 시트의 행들 (없으면 빈 리스트)."""
    tz = ZoneInfo("Asia/Seoul")
    date_str = dt.datetime.now(tz).date().isoformat()
    try:
        ws = open_sheet(date_str)
        return ws.get_all_values()
    except gspread.WorksheetNotFound:
        return []
    except Exception:
        return []


def closing_briefing() -> str:
    """장 마감 후 손익 요약 텍스트 생성."""
    tz = ZoneInfo("Asia/Seoul")
    today = dt.datetime.now(tz).strftime("%Y-%m-%d")
    lines = [f"📊 장 마감 브리핑 ({today})", ""]

    # 1) 포트폴리오 현황
    try:
        snap = get_portfolio_snapshot()
        lines.append(f"💰 총자산: {snap['total_val']:,.0f}원")
        lines.append(f"   예수금: {snap['cash']:,.0f}원")
        if snap["positions"]:
            lines.append("")
            lines.append("📦 보유종목:")
            for p in snap["positions"]:
                pnl = (p["price"] / p["avg"] - 1) * 100 if p["avg"] else 0
                emoji = "🔴" if pnl < 0 else "🟢"
                label = f"{p['name']}({p['ticker']})" if p.get("name") else p["ticker"]
                lines.append(
                    f"  {emoji} {label}: {p['qty']}주 "
                    f"평단 {p['avg']:,.0f} → 현재 {p['price']:,.0f} "
                    f"({pnl:+.2f}%)  평가 {p['value']:,.0f}원"
                )
        else:
            lines.append("📦 보유종목 없음 (전량 현금)")
    except Exception as e:
        lines.append(f"⚠️ 잔고 조회 실패: {e}")

    # 2) 오늘 거래 내역
    trades = _today_trades()
    lines.append("")
    if trades:
        buys  = [t for t in trades if len(t) >= 3 and t[2].lower() == "buy"]
        sells = [t for t in trades if len(t) >= 3 and t[2].lower() == "sell"]
        lines.append(f"📝 오늘 주문: 매수 {len(buys)}건 / 매도 {len(sells)}건")
        for t in trades[-15:]:   # 마지막 15건만 표시
            # [시각ISO, 티커, side, 수량, rt_cd, msg]
            time_part = t[0][11:16] if len(t[0]) >= 16 else t[0]
            side  = t[2].upper() if len(t) > 2 else "?"
            ok    = "✅" if len(t) > 4 and t[4] == "0" else "❌"
            lines.append(f"  {ok} {time_part} {side} {t[1]} {t[3]}주")
    else:
        lines.append("📝 오늘 주문 없음")

    return "\n".join(lines)

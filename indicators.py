"""기술적 지표 계산."""
import math
import pandas as pd
from finta import TA


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["RSI"]      = TA.RSI(df, 14)
    macd_df        = TA.MACD(df)
    df["MACD_DIFF"]= macd_df["MACD"] - macd_df["SIGNAL"]
    df["TRIX"]     = TA.TRIX(df, 14)
    df["TRIX_SIG"] = df["TRIX"].ewm(span=9, adjust=False).mean()
    df["SMA20"]    = TA.SMA(df, 20)
    df["EMA20"]    = TA.EMA(df, 20)
    df["SMA60"]    = TA.SMA(df, 60)
    df["EMA60"]    = TA.EMA(df, 60)
    return df


def safe_num(x, nd: int = 4):
    if x is None:
        return None
    try:
        if pd.isna(x) or not math.isfinite(float(x)):
            return None
    except (TypeError, ValueError):
        return None
    return round(float(x), nd)


def latest_record(ticker: str, df: pd.DataFrame) -> dict:
    row = df.iloc[-1]
    return {
        "ticker":    ticker,
        "time":      row.name.strftime("%H:%M"),
        "close":     safe_num(row.close, 2),
        "rsi":       safe_num(row.RSI, 2),
        "trix":      safe_num(row.TRIX, 4),
        "trix_sig":  safe_num(row.TRIX_SIG, 4),
        "macd_diff": safe_num(row.MACD_DIFF, 4),
        "sma20":     safe_num(row.SMA20, 2),
        "ema20":     safe_num(row.EMA20, 2),
        "sma60":     safe_num(row.SMA60, 2),
        "ema60":     safe_num(row.EMA60, 2),
    }


def signal_row(ticker: str, df: pd.DataFrame) -> list:
    row = df.iloc[-1]
    return [
        ticker,
        row.name.strftime("%H:%M"),
        safe_num(row.close, 2),
        safe_num(row.RSI, 2),
        safe_num(row.TRIX, 4),
        safe_num(row.TRIX_SIG, 4),
        safe_num(row.MACD_DIFF, 4),
        safe_num(row.SMA20, 2), safe_num(row.EMA20, 2),
        safe_num(row.SMA60, 2), safe_num(row.EMA60, 2),
    ]

"""US fetch — yfinance."""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from ..storage import hub as _hub


def fetch_daily(ticker: str, start: date, end: date) -> pd.DataFrame:
    """한 종목의 일봉. PER/시총/주식수는 마지막 행에 현재 스냅샷만 채운다."""
    columns = ["date", "open", "high", "low", "close", "volume", "per", "pbr", "shares_out", "market_cap"]
    df = _hub.yahoo().download_bars([ticker], start, end).get(ticker)
    if df is None or df.empty:
        return pd.DataFrame(columns=columns)
    per, shares_out, market_cap = fetch_fast_info(ticker)
    df = df.reindex(columns=columns)
    last = df.index[-1]
    for column, value in (("per", per), ("shares_out", shares_out), ("market_cap", market_cap)):
        if value is not None:
            df.at[last, column] = value
    return df


def fetch_daily_batch(tickers: list[str], start: date, end: date) -> dict[str, pd.DataFrame]:
    """여러 ticker 의 OHLCV (ticker→df). 야후에서 받는 일은 hub 가 한다.

    펀더멘털(per/shares/market_cap)은 채우지 않음 — 상위에서 fetch_fast_info 로 보강.
    """
    return _hub.yahoo().download_bars(tickers, start, end)


def fetch_fast_info(ticker: str) -> tuple[float | None, float | None, float | None]:
    """(per, shares_out, market_cap) 현재 스냅샷 — hub 가 받는다."""
    return _hub.yahoo().snapshot(ticker)


def fetch_dividends(ticker: str) -> pd.DataFrame:
    df = _hub.yahoo().dividends(ticker).copy()
    df["ticker"] = ticker
    df["yield_pct"] = pd.NA
    df["payout_ratio"] = pd.NA
    return df[["ticker", "event_date", "amount", "yield_pct", "payout_ratio"]]

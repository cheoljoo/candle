"""KR fetch — yfinance 우선(.KS → .KQ), 실패 시 pykrx fallback."""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from ..storage import hub as _hub

# yfinance 에서 KR 종목 접미어: KOSPI = .KS, KOSDAQ = .KQ
_KS = ".KS"
_KQ = ".KQ"


# ── yfinance (primary) ───────────────────────────────────────────────
def fetch_daily_yf(ticker: str, start: date, end: date) -> pd.DataFrame:
    """.KS → .KQ 순으로 야후 시도(받는 일은 hub). 둘 다 빈 경우 empty DataFrame."""
    if start > end:
        return pd.DataFrame()

    for suffix in (_KS, _KQ):
        yf_tk = ticker + suffix
        try:
            df = _hub.yahoo().download_bars([yf_tk], start, end).get(yf_tk)
        except Exception:
            continue
        if df is None or df.empty:
            continue
        _attach_fast_info(df, yf_tk)
        return df
    return pd.DataFrame()


def to_yf_tickers(tickers: list[str], suffix: str) -> list[str]:
    """["005930"] → ["005930.KS"] 변환."""
    return [t + suffix for t in tickers]


def strip_yf_suffix(result: dict[str, pd.DataFrame], suffix: str) -> dict[str, pd.DataFrame]:
    """{"005930.KS": df} → {"005930": df} 역변환."""
    slen = len(suffix)
    return {k[:-slen]: v for k, v in result.items() if k.endswith(suffix)}


# ── KRX Open API (Yahoo 실패 시 pykrx 보다 먼저) ──────────────────────
def fetch_daily_openapi(ticker: str, start: date, end: date) -> pd.DataFrame:
    """KOSPI 종목의 최근 일봉(전일까지, 수정주가 아님). 해당이 없으면 빈 DataFrame."""
    try:
        rows = _hub.kr_sources().daily_bars(_hub.hub(), ticker, start, end)
    except Exception:
        rows = []
    if not rows:
        return _empty_df()
    return pd.DataFrame(rows).reindex(columns=_empty_df().columns)


# ── pykrx (fallback) ─────────────────────────────────────────────────
def fetch_daily_pykrx(ticker: str, start: date, end: date) -> pd.DataFrame:
    """pykrx OHLCV + PER/PBR + 시총/유통주식수 (일별 히스토리컬)."""
    from pykrx import stock
    from ..universe._quiet import quiet_pykrx

    if start > end:
        return _empty_df()

    s, e = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
    with quiet_pykrx():
        ohlcv = stock.get_market_ohlcv(s, e, ticker)
    if ohlcv is None or ohlcv.empty:
        return _empty_df()

    ohlcv = ohlcv.reset_index().rename(columns={
        "날짜": "date", "시가": "open", "고가": "high", "저가": "low",
        "종가": "close", "거래량": "volume",
    })
    ohlcv["date"] = pd.to_datetime(ohlcv["date"]).dt.strftime("%Y-%m-%d")

    try:
        with quiet_pykrx():
            fund = stock.get_market_fundamental(s, e, ticker).reset_index()
        fund = fund.rename(columns={"날짜": "date", "PER": "per", "PBR": "pbr"})
        fund["date"] = pd.to_datetime(fund["date"]).dt.strftime("%Y-%m-%d")
        fund = fund[["date", "per", "pbr"]]
    except Exception:
        fund = pd.DataFrame(columns=["date", "per", "pbr"])

    try:
        with quiet_pykrx():
            cap = stock.get_market_cap(s, e, ticker).reset_index()
        cap = cap.rename(columns={
            "날짜": "date", "시가총액": "market_cap", "상장주식수": "shares_out",
        })
        cap["date"] = pd.to_datetime(cap["date"]).dt.strftime("%Y-%m-%d")
        cap = cap[["date", "market_cap", "shares_out"]]
    except Exception:
        cap = pd.DataFrame(columns=["date", "market_cap", "shares_out"])

    out = ohlcv[["date", "open", "high", "low", "close", "volume"]]
    out = out.merge(fund, on="date", how="left").merge(cap, on="date", how="left")
    return out.reset_index(drop=True)


def fetch_etf_daily_pykrx(ticker: str, start: date, end: date) -> pd.DataFrame:
    """pykrx KR ETF OHLCV (펀더멘털 없음)."""
    from pykrx import stock
    from ..universe._quiet import quiet_pykrx

    if start > end:
        return _empty_df()

    s, e = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
    try:
        with quiet_pykrx():
            ohlcv = stock.get_etf_ohlcv(s, e, ticker).reset_index()
    except Exception:
        ohlcv = pd.DataFrame()

    if ohlcv.empty:
        try:
            with quiet_pykrx():
                ohlcv = stock.get_market_ohlcv(s, e, ticker).reset_index()
        except Exception:
            ohlcv = pd.DataFrame()

    if ohlcv.empty:
        return _empty_df()

    ohlcv = ohlcv.rename(columns={
        "날짜": "date", "시가": "open", "고가": "high", "저가": "low",
        "종가": "close", "거래량": "volume", "NAV": "_nav",
    })
    ohlcv["date"] = pd.to_datetime(ohlcv["date"]).dt.strftime("%Y-%m-%d")
    keep = [c for c in ["date", "open", "high", "low", "close", "volume"] if c in ohlcv.columns]
    out = ohlcv[keep].copy()
    for col in ["per", "pbr", "shares_out", "market_cap"]:
        out[col] = pd.NA
    return out.reset_index(drop=True)


# ── 공개 API (yfinance 우선 + pykrx fallback) ─────────────────────────
def fetch_daily(ticker: str, start: date, end: date) -> pd.DataFrame:
    """yfinance 먼저(.KS→.KQ), 실패하면 pykrx."""
    df = fetch_daily_yf(ticker, start, end)
    if not df.empty:
        return df
    return fetch_daily_pykrx(ticker, start, end)


def fetch_etf_daily(ticker: str, start: date, end: date) -> pd.DataFrame:
    """yfinance 먼저(.KS→.KQ), 실패하면 pykrx."""
    df = fetch_daily_yf(ticker, start, end)
    if not df.empty:
        return df
    return fetch_etf_daily_pykrx(ticker, start, end)


# ── 내부 유틸 ────────────────────────────────────────────────────────
def _empty_df() -> pd.DataFrame:
    return pd.DataFrame(columns=[
        "date", "open", "high", "low", "close", "volume",
        "per", "pbr", "shares_out", "market_cap",
    ])


def _attach_fast_info(df: pd.DataFrame, yf_tk: str) -> None:
    """마지막 row에 PER/shares_out/market_cap 스냅샷 추가 (in-place)."""
    df["per"] = pd.NA
    df["pbr"] = pd.NA
    df["shares_out"] = pd.NA
    df["market_cap"] = pd.NA
    if df.empty:
        return
    per, shares_out, market_cap = _hub.yahoo().snapshot(yf_tk)
    last = df.index[-1]
    for column, value in (("per", per), ("shares_out", shares_out), ("market_cap", market_cap)):
        if value is not None:
            df.at[last, column] = value

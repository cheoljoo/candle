"""type0_2: 초기 매수 후 보유 — 첫 거래일에 전액 매수, 매도 없음, 종가만 반영.

전략 요약:
  - 최초 1회만 가용 현금 전액으로 매수 (KRW / USD 초기자본 기준)
  - 이후 매도 없이 현재 종가로만 수익률 평가 (mark_to_market)
  - 신호(변곡점/연속일수) 사용 안 함
"""
from __future__ import annotations

from datetime import date

import pandas as pd

from . import base


def run_one(ticker: str, daily: pd.DataFrame, initial_cash: float,
            start: date | None, end: date | None,
            portfolio: base.Portfolio | None = None) -> base.Portfolio:
    """첫 거래일에 전액 매수 후 보유. 종가로만 평가."""
    p = portfolio if portfolio is not None else \
        base.Portfolio(ticker=ticker, type_name="type0_2", initial_cash=initial_cash)
    df = base.slice_period(daily, start, end)
    if df.empty:
        return p

    # 보유가 없으면 첫 날 전액 매수
    if p.qty == 0 and p.cash > 0:
        first = df.iloc[0]
        close = pd.to_numeric(pd.Series([first.get("close")]), errors="coerce").iloc[0]
        if not pd.isna(close) and float(close) > 0:
            p.buy(str(first["date"]), float(close), qty=None, reason="최초 전액매수 (Buy-and-Hold)")

    # 마지막 종가로 평가
    last = df.iloc[-1]
    last_close = pd.to_numeric(pd.Series([last["close"]]), errors="coerce").iloc[0]
    if not pd.isna(last_close):
        p.mark_to_market(str(last["date"]), float(last_close))
    return p

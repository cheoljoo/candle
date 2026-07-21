"""type4_boost_opt — DCA + streak 최적화 추가 매수 + 부분 매도

type4_boost 와 동일한 로직이지만, 변곡점 신호를 MA10M 교차점 대신
종목별 최적화된 plus_days/minus_days streak 로 감지한다.

- buy 신호: ma10m_updown=="+" AND streak_len >= plus_days (한 streak 당 1회)
- sell 신호: ma10m_updown=="-" AND streak_len >= minus_days (한 streak 당 1회, sell_fraction%)
"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from . import base
from .type2_1 import _init_streak

TYPE_NAME = "type4_boost_opt"


def run_one(
    ticker: str,
    daily: pd.DataFrame,
    base_amount: float,
    interval_days: int,
    inflection_boost: float,
    sell_fraction: float,
    price_guard: float,
    plus_days: int,
    minus_days: int,
    start: date | None,
    end: date | None,
    portfolio: base.Portfolio | None = None,
    last_sell_price: float | None = None,
    last_dca_date: str | None = None,
) -> base.Portfolio:
    p = portfolio if portfolio is not None else \
        base.Portfolio(ticker=ticker, type_name=TYPE_NAME, initial_cash=0.0)

    df = base.slice_period(daily, start, end)
    if df.empty:
        return p

    df = df.reset_index(drop=True)
    df["date"] = pd.to_datetime(df["date"], errors="coerce")

    if last_dca_date is None:
        next_dca_dt = df["date"].iloc[0]
    else:
        next_dca_dt = pd.Timestamp(last_dca_date) + timedelta(days=interval_days)

    # streak 초기 상태 (MA10M_UPDOWN 연속일수 추적)
    streak_sign, streak_len, fired_in_streak = _init_streak(
        daily, start, max(plus_days, minus_days) * 2
    )
    lsp: float | None = last_sell_price

    for _, row in df.iterrows():
        dt = row["date"]
        if dt is pd.NaT:
            continue
        close_s = pd.to_numeric(pd.Series([row.get("close")]), errors="coerce").iloc[0]
        if pd.isna(close_s) or close_s <= 0:
            continue
        close = float(close_s)
        dt_str = dt.strftime("%Y-%m-%d")

        # streak 업데이트
        sign = row.get("ma10m_updown")
        if pd.isna(sign):
            sign = None
        if sign != streak_sign:
            streak_sign = sign
            streak_len = 1
            fired_in_streak = False
        else:
            streak_len += 1

        # 1. DCA
        if dt >= next_dca_dt:
            if p.initial_cash is None:
                p.initial_cash = 0.0
            p.cash += base_amount
            p.initial_cash = float(p.initial_cash) + base_amount
            p.buy(dt_str, close, qty=None, reason=f"DCA {interval_days}일 주기")
            next_dca_dt = dt + timedelta(days=interval_days)

        # 2. streak 매수 신호 (+, plus_days 도달)
        if not fired_in_streak and streak_sign == "+" and streak_len >= plus_days:
            guard_ok = (lsp is None) or (close <= lsp * price_guard)
            if guard_ok:
                inject = base_amount * inflection_boost
                if p.initial_cash is None:
                    p.initial_cash = 0.0
                p.cash += inject
                p.initial_cash = float(p.initial_cash) + inject
                p.buy(dt_str, close, qty=None, reason=f"+{plus_days}일 연속 추가매수 (최적)")
            fired_in_streak = True

        # 3. streak 매도 신호 (-, minus_days 도달) — 부분 매도
        elif not fired_in_streak and streak_sign == "-" and streak_len >= minus_days:
            if p.qty > 0:
                qty_sell = int(p.qty * sell_fraction)
                if qty_sell > 0:
                    p.sell(dt_str, close, qty=qty_sell, reason=f"-{minus_days}일 연속 {int(sell_fraction*100)}% 매도 (최적)")
                    lsp = close
            fired_in_streak = True

    last = df.iloc[-1]
    last_close_s = pd.to_numeric(pd.Series([last["close"]]), errors="coerce").iloc[0]
    if not pd.isna(last_close_s) and last_close_s > 0:
        p.mark_to_market(last["date"].strftime("%Y-%m-%d"), float(last_close_s))
    return p

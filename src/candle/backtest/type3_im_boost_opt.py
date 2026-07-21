"""type3_im_boost_opt — DCA + streak 최적화 alpha 추가 매수 (매도 없음)

type3_im_boost 와 동일하나 변곡점 대신 종목별 최적화 streak 신호 사용.
+→- streak 신호: 매도 없이 가격만 기억
-→+ streak 신호: alpha 가중 추가 매수 (price_guard 조건)
"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from . import base
from .type2_1 import _init_streak

TYPE_NAME = "type3_im_boost_opt"


def run_one(
    ticker: str,
    daily: pd.DataFrame,
    base_amount: float,
    interval_days: int,
    inflection_boost: float,
    alpha: float,
    price_guard: float,
    plus_days: int,
    minus_days: int,
    start: date | None,
    end: date | None,
    portfolio: base.Portfolio | None = None,
    last_sell_inflection_price: float | None = None,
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

    streak_sign, streak_len, fired_in_streak = _init_streak(
        daily, start, max(plus_days, minus_days) * 2
    )
    lsip: float | None = last_sell_inflection_price

    for _, row in df.iterrows():
        dt = row["date"]
        if dt is pd.NaT:
            continue
        close_s = pd.to_numeric(pd.Series([row.get("close")]), errors="coerce").iloc[0]
        if pd.isna(close_s) or close_s <= 0:
            continue
        close = float(close_s)
        dt_str = dt.strftime("%Y-%m-%d")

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

        # 2. 매도 streak: 가격만 기억
        if not fired_in_streak and streak_sign == "-" and streak_len >= minus_days:
            lsip = close
            fired_in_streak = True

        # 3. 매수 streak: alpha 가중 추가 매수
        elif not fired_in_streak and streak_sign == "+" and streak_len >= plus_days:
            guard_ok = (lsip is None) or (close <= lsip * price_guard)
            if guard_ok:
                if lsip is not None and lsip > 0:
                    discount_ratio = max(0.0, (lsip - close) / lsip)
                else:
                    discount_ratio = 0.0
                boost_mult = inflection_boost + alpha * discount_ratio
                inject = base_amount * boost_mult
                if p.initial_cash is None:
                    p.initial_cash = 0.0
                p.cash += inject
                p.initial_cash = float(p.initial_cash) + inject
                p.buy(dt_str, close, qty=None, reason=f"+{plus_days}일 연속 alpha 추가매수 (×{boost_mult:.2f}, 최적)")
            fired_in_streak = True

    last = df.iloc[-1]
    last_close_s = pd.to_numeric(pd.Series([last["close"]]), errors="coerce").iloc[0]
    if not pd.isna(last_close_s) and last_close_s > 0:
        p.mark_to_market(last["date"].strftime("%Y-%m-%d"), float(last_close_s))
    return p

"""type3_im_boost — DCA + 변곡점 추가 매수 + alpha (주식 수 증대형, 매도 없음)

규칙:
  1. 매 interval_days(90일)마다 base_amount 입금 후 전량 매수 (DCA)
  2. +→- 변곡점 발생 시:
       매도하지 않음. 해당 시점 close 를 last_sell_inflection_price 로 기억.
  3. -→+ 변곡점 발생 시:
       close ≤ last_sell_inflection_price × price_guard  →  추가 매수
       추가 매수 금액 = base_amount × (inflection_boost + alpha × 할인율)
       할인율 = max(0, (last_sell_price - close) / last_sell_price)
         즉, 직전 기억된 가격보다 close 가 싸면 싼 비율만큼 추가 부스트
       last_sell_inflection_price 가 없으면 price_guard 무시하고 base_amount × inflection_boost 만큼 추가 매수
"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from . import base

TYPE_NAME = "type3_im_boost"


def run_one(
    ticker: str,
    daily: pd.DataFrame,
    base_amount: float,
    interval_days: int,
    inflection_boost: float,
    alpha: float,
    price_guard: float,
    start: date | None,
    end: date | None,
    portfolio: base.Portfolio | None = None,
    last_sell_inflection_price: float | None = None,
    last_dca_date: str | None = None,
) -> base.Portfolio:
    """
    last_sell_inflection_price: +→- 변곡점 발생 시 기억되는 가격 (매도 없이 기억만)
    """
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

    lsip: float | None = last_sell_inflection_price  # 마지막 +→- 변곡점 가격

    for _, row in df.iterrows():
        dt = row["date"]
        if dt is pd.NaT:
            continue
        close_s = pd.to_numeric(pd.Series([row.get("close")]), errors="coerce").iloc[0]
        if pd.isna(close_s) or close_s <= 0:
            continue
        close = float(close_s)
        dt_str = dt.strftime("%Y-%m-%d")
        inflection = str(row.get("inflection", "") or "")

        # 1. DCA
        if dt >= next_dca_dt:
            if p.initial_cash is None:
                p.initial_cash = 0.0
            p.cash += base_amount
            p.initial_cash = float(p.initial_cash) + base_amount
            p.buy(dt_str, close, qty=None, reason=f"DCA {interval_days}일 주기")
            next_dca_dt = dt + timedelta(days=interval_days)

        # 2. +→- 변곡점: 매도 없이 가격만 기억
        if inflection == "+→-":
            lsip = close

        # 3. -→+ 변곡점: alpha 가중 추가 매수
        elif inflection == "-→+":
            guard_ok = (lsip is None) or (close <= lsip * price_guard)
            if guard_ok:
                # 할인율 계산: 직전 기억 가격보다 싼 비율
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
                p.buy(dt_str, close, qty=None, reason=f"변곡 -→+ alpha 추가매수 (×{boost_mult:.2f})")

    # 마지막 날 시가평가
    last = df.iloc[-1]
    last_close_s = pd.to_numeric(pd.Series([last["close"]]), errors="coerce").iloc[0]
    if not pd.isna(last_close_s) and last_close_s > 0:
        p.mark_to_market(last["date"].strftime("%Y-%m-%d"), float(last_close_s))
    return p

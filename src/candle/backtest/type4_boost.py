"""type4_boost — DCA + 변곡점 추가 매수 + 부분 매도 (주식 수 증대형)

규칙:
  1. 매 interval_days(90일)마다 base_amount 입금 후 전량 매수 (DCA)
  2. -→+ 변곡점 발생 시:
       close ≤ last_sell_price × price_guard  →  base_amount × inflection_boost 입금 후 전량 매수
       (last_sell_price가 아직 없으면 price_guard 조건 무시하고 무조건 매수)
  3. +→- 변곡점 발생 시:
       보유분의 sell_fraction(30%)만 매도, last_sell_price = 현재 close 로 갱신
"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from . import base

TYPE_NAME = "type4_boost"


def _days_diff(d1_str: str, d2_str: str) -> int:
    try:
        d1 = date.fromisoformat(d1_str[:10])
        d2 = date.fromisoformat(d2_str[:10])
        return (d2 - d1).days
    except Exception:
        return 0


def run_one(
    ticker: str,
    daily: pd.DataFrame,
    base_amount: float,
    interval_days: int,
    inflection_boost: float,
    sell_fraction: float,
    price_guard: float,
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

    # 첫 DCA는 구간 첫 날
    if last_dca_date is None:
        next_dca_dt = df["date"].iloc[0]
    else:
        next_dca_dt = pd.Timestamp(last_dca_date) + timedelta(days=interval_days)

    lsp: float | None = last_sell_price  # 직전 매도가 (price_guard 기준)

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

        # 2. 변곡점 추가 매수 (-→+)
        if inflection == "-→+":
            guard_ok = (lsp is None) or (close <= lsp * price_guard)
            if guard_ok:
                inject = base_amount * inflection_boost
                if p.initial_cash is None:
                    p.initial_cash = 0.0
                p.cash += inject
                p.initial_cash = float(p.initial_cash) + inject
                p.buy(dt_str, close, qty=None, reason="변곡 -→+ 추가매수")

        # 3. 부분 매도 (+→-)
        elif inflection == "+→-" and p.qty > 0:
            qty_sell = int(p.qty * sell_fraction)
            if qty_sell > 0:
                p.sell(dt_str, close, qty=qty_sell, reason=f"변곡 +→- {int(sell_fraction*100)}% 매도")
                lsp = close

    # 마지막 날 시가평가
    last = df.iloc[-1]
    last_close_s = pd.to_numeric(pd.Series([last["close"]]), errors="coerce").iloc[0]
    if not pd.isna(last_close_s) and last_close_s > 0:
        p.mark_to_market(last["date"].strftime("%Y-%m-%d"), float(last_close_s))
    return p

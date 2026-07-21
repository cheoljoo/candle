"""type2_2_opt_v — 종목별 최적화 streak ± variant_percent 범위 내 신호 허용

type2_2_opt 와 동일한 전략(전액매수/전량매도)이나,
streak_len 이 정확히 plus_days/minus_days 일 때만이 아닌
[opt_days × (1 - vp), opt_days × (1 + vp)] 범위에 처음 진입할 때 신호 발화.

예) opt plus_days=30, variant_percent=30%:
  range = [21, 39]. streak_len이 21에 도달하면 매수 신호 (최초 1회).

이 방식은 "최적 날짜에 딱 맞지 않아도 범위 내면 거래 허용"하는 유연성을 제공.
"""
from __future__ import annotations

from datetime import date

import pandas as pd

from . import base
from .type2_1 import _init_streak

TYPE_NAME = "type2_2_opt_v"


def run_one(
    ticker: str,
    daily: pd.DataFrame,
    initial_cash: float,
    plus_days: int,
    minus_days: int,
    variant_percent: float,       # 0.30 = ±30%
    start: date | None,
    end: date | None,
    portfolio: base.Portfolio | None = None,
) -> base.Portfolio:
    """
    buy 신호: streak_sign=="+" AND streak_len 이 [lower_p, upper_p] 에 처음 진입
    sell 신호: streak_sign=="-" AND streak_len 이 [lower_m, upper_m] 에 처음 진입
    """
    p = portfolio if portfolio is not None else \
        base.Portfolio(ticker=ticker, type_name=TYPE_NAME, initial_cash=initial_cash)

    df = base.slice_period(daily, start, end)
    if df.empty:
        return p

    # variant band 계산
    lower_p = max(1, int(plus_days  * (1 - variant_percent)))
    upper_p = int(plus_days  * (1 + variant_percent))
    lower_m = max(1, int(minus_days * (1 - variant_percent)))
    upper_m = int(minus_days * (1 + variant_percent))

    streak_sign, streak_len, fired_in_streak = _init_streak(
        daily, start, max(upper_p, upper_m) * 2
    )

    for _, row in df.iterrows():
        sign = row.get("ma10m_updown")
        if pd.isna(sign):
            sign = None
        if sign != streak_sign:
            streak_sign = sign
            streak_len = 1
            fired_in_streak = False
        else:
            streak_len += 1

        close_s = pd.to_numeric(pd.Series([row.get("close")]), errors="coerce").iloc[0]
        if pd.isna(close_s) or close_s <= 0:
            continue
        close = float(close_s)
        dt_str = str(row["date"])

        vp_pct = int(variant_percent * 100)
        # 매수 신호: "+" streak 이 lower_p 에 처음 도달
        if not fired_in_streak and streak_sign == "+" and lower_p <= streak_len <= upper_p:
            p.buy(dt_str, close, qty=None, reason=f"+{streak_len}일 진입 (최적 {plus_days}일±{vp_pct}%)")
            fired_in_streak = True

        # 매도 신호: "-" streak 이 lower_m 에 처음 도달
        elif not fired_in_streak and streak_sign == "-" and lower_m <= streak_len <= upper_m:
            p.sell(dt_str, close, all_out=True, reason=f"-{streak_len}일 진입 (최적 {minus_days}일±{vp_pct}%)")
            fired_in_streak = True

    last = df.iloc[-1]
    last_close_s = pd.to_numeric(pd.Series([last["close"]]), errors="coerce").iloc[0]
    if not pd.isna(last_close_s) and last_close_s > 0:
        p.mark_to_market(str(last["date"]), float(last_close_s))
    return p

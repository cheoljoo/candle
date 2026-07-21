"""type5_dd — Inflection 전액 매수 + Drawdown 기반 부분 매도 (코어 유지형)

규칙:
  1. -→+ 변곡점 시 전액 매수 (가용 현금 전부)
     재매수 조건: last_sell_price가 없거나 close ≤ last_sell_price × rebuy_price_guard
  2. +→- 변곡점 무시 (whipsaw 방지)
  3. 매일 종가 기준 고점(high_watermark) 대비 drawdown 체크
     - close ≤ high_watermark × (1 - dd_first):  보유분의 first_fraction 매도 (최초 1회)
     - close ≤ high_watermark × (1 - dd_second): 잔여분의 second_fraction 추가 매도 (dd_first 이후)
  4. 새 -→+ 신호 또는 가격이 회복되면 drawdown 매도 카운터 리셋

고점(high_watermark): 마지막 매수 이후 최고 종가로 갱신
"""
from __future__ import annotations

from datetime import date

import pandas as pd

from . import base

TYPE_NAME = "type5_dd"


def run_one(
    ticker: str,
    daily: pd.DataFrame,
    initial_cash: float,
    dd_first: float,
    dd_second: float,
    first_fraction: float,
    second_fraction: float,
    rebuy_price_guard: float,
    start: date | None,
    end: date | None,
    portfolio: base.Portfolio | None = None,
    last_sell_price: float | None = None,   # resume 시 직전 매도가 복원 (rebuy_price_guard 기준)
) -> base.Portfolio:
    p = portfolio if portfolio is not None else \
        base.Portfolio(ticker=ticker, type_name=TYPE_NAME, initial_cash=initial_cash)

    df = base.slice_period(daily, start, end)
    if df.empty:
        return p

    high_watermark: float = 0.0   # 매수 이후 최고 종가
    # last_sell_price: resume 시 _resume()에서 복원됨 (파라미터로 전달)
    dd_first_triggered  = False   # 1차 drawdown 매도 발생 여부
    dd_second_triggered = False   # 2차 drawdown 매도 발생 여부

    for _, row in df.iterrows():
        close_s = pd.to_numeric(pd.Series([row.get("close")]), errors="coerce").iloc[0]
        if pd.isna(close_s) or close_s <= 0:
            continue
        close = float(close_s)
        dt_str = str(row["date"])
        inflection = str(row.get("inflection", "") or "")

        # 매수 시 고점 리셋 + drawdown 카운터 리셋
        if inflection == "-→+":
            guard_ok = (last_sell_price is None) or (close <= last_sell_price * rebuy_price_guard)
            if guard_ok and p.cash > close:
                p.buy(dt_str, close, qty=None, reason="변곡 -→+ 전액매수")
                high_watermark = close
                dd_first_triggered  = False
                dd_second_triggered = False

        # 고점 갱신 (보유 중일 때만)
        if p.qty > 0 and close > high_watermark:
            high_watermark = close

        # Drawdown 매도 체크 (보유 중이고 고점이 설정된 경우)
        if p.qty > 0 and high_watermark > 0:
            drawdown = (high_watermark - close) / high_watermark

            # 2차 drawdown (1차 이후)
            if not dd_second_triggered and dd_first_triggered and drawdown >= dd_second:
                qty_sell = int(p.qty * second_fraction)
                if qty_sell > 0:
                    p.sell(dt_str, close, qty=qty_sell,
                           reason=f"Drawdown -{drawdown*100:.1f}% (≥{int(dd_second*100)}%) 2차 {int(second_fraction*100)}% 매도")
                    last_sell_price = close
                    dd_second_triggered = True

            # 1차 drawdown
            elif not dd_first_triggered and drawdown >= dd_first:
                qty_sell = int(p.qty * first_fraction)
                if qty_sell > 0:
                    p.sell(dt_str, close, qty=qty_sell,
                           reason=f"Drawdown -{drawdown*100:.1f}% (≥{int(dd_first*100)}%) 1차 {int(first_fraction*100)}% 매도")
                    last_sell_price = close
                    dd_first_triggered = True

    last = df.iloc[-1]
    last_close_s = pd.to_numeric(pd.Series([last["close"]]), errors="coerce").iloc[0]
    if not pd.isna(last_close_s) and last_close_s > 0:
        p.mark_to_market(str(last["date"]), float(last_close_s))
    return p

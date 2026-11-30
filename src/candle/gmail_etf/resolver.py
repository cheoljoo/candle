"""Ticker 시장 판별 및 종목 정보 조회.

KR 판별: 6자리 영숫자 (예: 005930, 069500, 0190Y0)
         ※ KRX는 숫자+영문 혼합 코드도 사용 (예: ETF 0190Y0)
US 판별: 영문자 1~5글자 (예: VOO, AAPL, SCHD)
"""
from __future__ import annotations

import logging
import re
from typing import TypedDict

from ..storage import hub as hub_store

log = logging.getLogger(__name__)

# KR: 6자리 영숫자 (숫자+영문 혼합 포함, 예: 0190Y0)
_KR_RE = re.compile(r"^[0-9A-Z]{6}$")
_US_RE = re.compile(r"^[A-Z]{1,5}$")


class TickerInfo(TypedDict):
    ticker: str
    name: str
    market: str       # "KR" | "US"
    group_name: str   # "ETF_KR" | "ETF_US"
    currency: str     # "KRW" | "USD"


def detect_market(ticker: str) -> str | None:
    """ticker 형식으로 시장 판별. 판별 불가 시 None."""
    t = ticker.strip().upper()
    if _KR_RE.match(t):
        return "KR"
    if _US_RE.match(t):
        return "US"
    return None


def resolve_ticker(ticker: str, market: str) -> TickerInfo | None:
    """ticker + market 으로 종목명 확인. 찾지 못하면 None.

    조회는 hub 가 한다: 저장된 것 → (KR) Naver ETF 목록 → (KR) KRX Open API → Yahoo.
    KRX 웹(data.krx.co.kr)은 쓰지 않는다.
    """
    t = ticker.strip().upper()
    if market not in ("KR", "US"):
        return None
    try:
        found = hub_store.names().lookup(hub_store.hub(), market, t)
    except Exception as e:
        log.warning("[resolver] %s 종목 조회 실패 %s: %s", market, t, e)
        return None
    if not found:
        log.info("[resolver] %s ticker 정보 없음: %s", market, t)
        return None
    log.debug("[resolver] %s %s: %s (%s)", market, t, *found)
    # 사용자가 메일로 요청하는 종목은 ETF 그룹으로 처리
    return TickerInfo(
        ticker=t,
        name=found[0],
        market=market,
        group_name=f"ETF_{market}",
        currency="KRW" if market == "KR" else "USD",
    )

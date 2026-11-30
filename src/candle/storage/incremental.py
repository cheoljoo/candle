"""ticker별 일봉 CSV의 마지막 date 기반 증분 fetch."""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Optional

import pandas as pd

from . import csv_io, daily
from . import hub as _hub


def last_date(daily_path: Path) -> date | None:
    if daily.is_daily(daily_path):          # 날짜 하나를 알려고 전체를 읽지 않는다
        found = _hub.hub().last_bar_date(daily.SOURCE, f"{daily_path.parent.name}:{daily_path.stem}")
        return date.fromisoformat(found) if found else None
    df = csv_io.read(daily_path)
    if df.empty or "date" not in df.columns:
        return None
    s = pd.to_datetime(df["date"], errors="coerce").dropna()
    if s.empty:
        return None
    return s.max().date()


def fetch_window(
    daily_path: Path,
    default_history_days: int,
    today: date,
    from_date: Optional[date] = None,
    history_start: Optional[date] = None,
) -> tuple[date, date]:
    """fetch가 받아와야 하는 [from, to] 구간.

    우선순위:
      1. from_date     — CLI --from 강제 지정 (기존 파일 있어도 이 날짜부터, 백필용)
      2. last+1        — 기존 파일의 마지막 date 다음 날 (일반 증분)
      3. history_start — config history_start (신규 파일에만)
      4. today - default_history_days — 신규 파일 fallback
    """
    last = last_date(daily_path)
    if from_date is not None:
        start = from_date
    elif last is not None:
        # 마지막 저장일을 한 번 더 받아 가격 기준이 바뀌었는지 본다 (daily._basis). 오늘까지 있으면 건너뛴다.
        start = last if last < today else last + timedelta(days=1)
    elif history_start is not None:
        start = history_start
    else:
        start = today - timedelta(days=default_history_days)
    return start, today

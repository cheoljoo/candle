"""시장 신호·외국인 매매·배당: hub(observation, 출처 candle).

호출하는 코드는 예전 CSV 경로(`data/market/program_trading.csv` 등)를 넘긴다. 파일 이름이 hub 의 key 가 된다.
"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pandas as pd

from . import hub as _hub

SOURCE = "candle"
# 표의 열 순서. "close" 한 열짜리 자료는 hub 에 field="value" 로 들어 있다.
COLUMNS = {
    "program_trading": ["차익_순매수", "비차익_순매수", "전체_순매수"],
    "investor_trading": ["금융투자", "보험", "투신", "사모", "은행", "기타금융", "연기금", "기타법인", "개인", "외국인", "기타외국인", "전체"],
    "kospi_index": ["close"],
    "us_vix": ["close"],
    "us_yields": ["y10", "y3m", "spread"],
}
_INTEGER = {"program_trading", "investor_trading"}


def _name(path: Path) -> str:
    return f"foreign:KR:{path.stem}" if path.parent.name == "foreign" else path.stem


def read(path: Path) -> pd.DataFrame:
    """date + 값 열. 저장된 것이 없으면 빈 DataFrame."""
    name = _name(path)
    stored = _hub.hub().get(SOURCE, name)
    if not stored:
        return pd.DataFrame()
    df = pd.DataFrame.from_dict(stored, orient="index").sort_index()
    if COLUMNS.get(name) == ["close"]:
        df = df.rename(columns={"value": "close"})
    order = [c for c in COLUMNS.get(name, []) if c in df.columns]
    df = df[order + [c for c in df.columns if c not in order]]
    if name in _INTEGER or name.startswith("foreign:"):
        for column in df.columns:
            if df[column].notna().all():
                df[column] = df[column].astype("int64")
    return df.rename_axis("date").reset_index()


def exists(path: Path) -> bool:
    return not read(path).empty


def write(path: Path, df: pd.DataFrame) -> None:
    """바뀐 값만 저장된다."""
    name = _name(path)
    rows = []
    for record in df.to_dict("records"):
        day = str(record.pop("date"))[:10]
        rows += [(day, "value" if COLUMNS.get(name) == ["close"] else str(column), value) for column, value in record.items()]
    _hub.hub().put(SOURCE, name, rows, kind="flow")


def add_dividends(df: pd.DataFrame, market: str = "US") -> None:
    """ticker,event_date,amount,… 를 추가한다. 이미 있는 배당락일은 그대로 둔다."""
    db = _hub.hub()
    for ticker, group in df.groupby("ticker"):
        key = f"dividend:{market}:{ticker}"
        known = db.get(SOURCE, key)
        rows = [(str(r["event_date"])[:10], field, r.get(field)) for r in group.to_dict("records") if str(r["event_date"])[:10] not in known
                for field in ("amount", "yield_pct", "payout_ratio") if pd.notna(r.get(field))]
        if rows:
            db.put(SOURCE, key, rows, kind="dividend")


def yahoo_closes(symbol: str, start, end) -> pd.DataFrame:
    """지수·금리의 종가(date, close). 받는 일과 저장은 hub(yahoo_index)가 한다."""
    found = _hub.hub().series("yahoo_index", symbol, timedelta(hours=1), kind="index")
    rows = [(r["date"], r["value"]) for r in found.rows if str(start) <= r["date"] <= str(end)]
    return pd.DataFrame(rows, columns=["date", "close"])

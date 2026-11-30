"""일봉 과거 값이 바뀐 종목의 계산 캐시를 지운다. 다음 analyze/backtest 가 그 종목만 처음부터 다시 계산한다."""
from __future__ import annotations

from pathlib import Path

import pandas as pd


def _drop_rows(path: Path, ticker: str) -> None:
    if not path.exists():
        return
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    if "ticker" not in df.columns or not (df["ticker"] == ticker).any():
        return
    tmp = path.with_name(path.name + ".tmp")
    df[df["ticker"] != ticker].to_csv(tmp, index=False)
    tmp.replace(path)


def ticker_cache(data_dir: Path, output_dir: Path, market: str, ticker: str) -> None:
    (data_dir / "derived" / market / f"{ticker}.csv").unlink(missing_ok=True)
    _drop_rows(data_dir / "analyze_meta.csv", ticker)
    for period in (output_dir / "backtest").glob("*"):
        _drop_rows(period / "_meta.csv", ticker)
        for folder in (p for p in period.iterdir() if p.is_dir()):
            (folder / f"{ticker}.csv").unlink(missing_ok=True)
            _drop_rows(folder / "_all.csv", ticker)
            _drop_rows(folder / "_summary.csv", ticker)

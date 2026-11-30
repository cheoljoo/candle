"""일봉: 원자료는 hub(daily_bar, 출처 candle), 계산 열은 `data/derived/{KR|US}/{ticker}.csv`.

호출하는 코드는 예전처럼 `paths.daily_csv()` 의 경로를 `csv_io` 에 넘긴다. 그 경로는 이제 파일이 아니라 종목을 가리키는 이름이다.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pandas as pd

from .. import config
from . import hub as _hub
from . import invalidate

SOURCE = "candle"
DERIVED = ["ma10d", "ma50d", "ma10m", "ma10m_updown", "inflection", "rank_in_group"]


def is_daily(path: Path) -> bool:
    return path.parent.name in ("KR", "US") and path.parent.parent.name == "daily"


def _key(path: Path) -> str:
    return f"{path.parent.name}:{path.stem}"


def _derived_path(path: Path) -> Path:
    return path.parents[2] / "derived" / path.parent.name / path.name


def exists(path: Path) -> bool:
    return _hub.hub().last_bar_date(SOURCE, _key(path)) is not None


def count(path: Path) -> int:
    return len(_hub.hub().bar_rows(SOURCE, _key(path)))


def read(path: Path) -> pd.DataFrame:
    """date, open … market_cap 과 (분석을 마친 종목이면) 계산 열. 일봉이 없으면 빈 DataFrame."""
    db = _hub.hub()
    rows = db.bar_rows(SOURCE, _key(path))
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows, columns=list(db.BAR_COLUMNS))
    for column in db.BAR_COLUMNS[1:]:
        df[column] = pd.to_numeric(df[column], errors="coerce").astype("float64")
    derived = _derived_path(path)
    if derived.exists():
        df = df.merge(pd.read_csv(derived, low_memory=False), on="date", how="left")
    return df


def save(df: pd.DataFrame, path: Path) -> None:
    """분석 결과 저장: 계산 열만 파일에 쓴다 (원자료는 hub 에 이미 있다)."""
    target = _derived_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
    os.close(fd)
    try:
        df[["date"] + [c for c in DERIVED if c in df.columns]].to_csv(tmp, index=False)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _basis(path: Path, frame: pd.DataFrame) -> pd.DataFrame:
    """마지막 저장일의 Yahoo 값이 저장값과 다르면(분할·분리상장 등) 그 종목만 다시 받아 교체한다.

    교체하지 못하면 새 행도 저장하지 않는다 (저장하면 끊긴 채 굳는다. 다음 실행에서 다시 시도).
    """
    if frame.empty or "split" not in frame.columns:      # split 열은 Yahoo 자료에만 있다
        return frame
    db = _hub.hub()
    stored = db.bar_rows(SOURCE, _key(path))
    if not stored:
        return frame
    again = frame[(frame["date"].astype(str).str[:10] == stored[-1][0]) & frame["split"].notna()]
    rebase = _hub.rebase()
    if again.empty or not rebase.differs(stored[-1][4], float(again.iloc[-1]["close"])):
        return frame
    market, ticker = path.parent.name, path.stem
    symbols = [ticker] if market == "US" else [f"{ticker}.KS", f"{ticker}.KQ"]
    data_dir = path.parents[2]
    try:
        replaced, message = rebase.refresh(db, SOURCE, _key(path), symbols, data_dir / "replaced" / market)
    except Exception as error:
        print(f"[기준변경] {_key(path)}: 다시 받지 못해 이번 값은 저장하지 않음 ({type(error).__name__}: {error})", flush=True)
        return frame.iloc[0:0]
    if replaced:
        invalidate.ticker_cache(data_dir, config.load().output_dir, market, ticker)
        print(f"[기준변경] {message}", flush=True)
    return frame


def _screen(path: Path, frame: pd.DataFrame) -> pd.DataFrame:
    """새로 저장할 행 중 의심되는 것만 hub 가 KRX Open API 와 대조한다. 대조가 실패해도 수집은 계속한다."""
    if frame.empty:
        return frame
    try:
        db = _hub.hub()
        stored = db.bar_rows(SOURCE, _key(path))
        last_day, last_close = (stored[-1][0], stored[-1][4]) if stored else ("", None)
        frame = frame.copy()
        frame["date"] = frame["date"].astype(str).str[:10]
        new = frame[frame["date"] > last_day].sort_values("date")
        hold, fixed, notes = _hub.suspects().screen(db, path.parent.name, path.stem, new.to_dict("records"), last_close)
        for note in notes[-5:]:
            print(f"[의심] {note}", flush=True)
        if len(notes) > 5:
            print(f"[의심] {_key(path)}: 외 {len(notes) - 5}건", flush=True)
        for day, close in fixed.items():
            frame.loc[frame["date"] == day, "close"] = close
        return frame[~frame["date"].isin(hold)]
    except Exception as error:
        print(f"[의심] {_key(path)}: 확인하지 못함 ({type(error).__name__}: {error})", flush=True)
        return frame


def append(path: Path, new_df: pd.DataFrame) -> pd.DataFrame:
    """새 날짜만 추가한다. 이미 있는 날짜는 그대로 둔다 (예전 upsert overwrite=False 와 같음)."""
    db = _hub.hub()
    # 종가가 없는 행은 저장하지 않는다 (한 번 들어간 날짜는 다시 받아도 덮어쓰지 않는다)
    frame = new_df.dropna(subset=["close"]) if "close" in new_df.columns else new_df.iloc[0:0]
    frame = _screen(path, _basis(path, frame))
    frame = frame.reindex(columns=list(db.BAR_COLUMNS))
    db.add_bars(SOURCE, _key(path), list(frame.itertuples(index=False, name=None)))
    return read(path)

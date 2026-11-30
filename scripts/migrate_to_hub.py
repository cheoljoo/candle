#!/usr/bin/env python3
"""예전 data/daily/{KR|US}/*.csv 에서 계산 열만 떼어 data/derived/ 로 옮긴다 (한 번만 실행).

원자료(시가~시가총액)는 hub 에 있어야 한다: `~/market-data-hub` 에서 `make import-candle` 을 먼저 실행한다.
예전 파일은 지우지 않는다.
"""
import csv
import sys
from pathlib import Path

DERIVED = ["ma10d", "ma50d", "ma10m", "ma10m_updown", "inflection", "rank_in_group"]


def migrate(data_dir: Path) -> int:
    done = 0
    for source in sorted((data_dir / "daily").glob("*/*.csv")):
        with open(source, encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            columns = [c for c in DERIVED if c in (reader.fieldnames or [])]
            if not columns:
                continue
            rows = [[r["date"], *[r[c] for c in columns]] for r in reader]   # 글자 그대로 옮겨 정밀도 유지
        target = data_dir / "derived" / source.parent.name / source.name
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(["date", *columns])
            writer.writerows(rows)
        done += 1
    return done


if __name__ == "__main__":
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "data"
    print(f"derived 파일 {migrate(root)}개 작성: {root / 'derived'}")

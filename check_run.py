"""cron 실행 로그에서 에러를 찾아, 어느 단계에서 났는지 owner 에게 메일로 알린다.

사용: python check_run.py --log crontab.log   (--dry-run: 발송 없이 내용만 출력)
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import gmail_sender
from candle.env import load_env

_ROOT = Path(__file__).parent
_MAKE_ERROR = re.compile(r"^make(?:\[\d+\])?: \*\*\* \[(?:[^\]]*: )?([\w.-]+)\] Error (\d+)")
# 명령 echo 줄에서 단계 이름을 찾는 패턴 (앞의 것이 우선 — make 에러의 타겟 이름과 맞춘다)
_STEPS = [
    re.compile(r"tee (v2-[\w-]+)\.log"),
    re.compile(r"uv run python -u (gmail_sender)\.py"),
    re.compile(r"uv run candle ([\w-]+)"),
]
_EXCEPTION = re.compile(r"^[A-Za-z_][\w.]*(Error|Exception|Exit|Interrupt|Warning)\b.*")


def find_errors(lines: list[str]) -> list[tuple[str, str]]:
    """(단계, 설명) 목록. 설명에는 원인 줄을 담는다."""
    errors: list[tuple[str, str]] = []
    step = "(첫 단계 이전)"
    in_traceback = False
    for line in lines:
        made = _MAKE_ERROR.match(line)
        if made:
            errors.append((made.group(1), f"중단: make Error {made.group(2)}"))
            in_traceback = False
            continue
        started = next((m for m in (p.search(line) for p in _STEPS) if m), None)
        if started:
            step = started.group(1)
        # 일반 traceback 과 rich(typer) 상자 모양 traceback 을 모두 잡는다
        if "Traceback (most recent call last)" in line:
            in_traceback = True
        elif in_traceback and _EXCEPTION.match(line):
            errors.append((step, line[:300]))
            in_traceback = False
    if in_traceback:
        errors.append((step, "Traceback (예외 종류 확인 불가)"))
    return list(dict.fromkeys(errors))


def market_of(text: str) -> str:
    for market in ("kr", "us"):
        if f"fetch --market {market}" in text or f"v2-all-{market}" in text:
            return market.upper()
    return "ALL"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--log", default="crontab.log")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    log_path = Path(args.log)
    if not log_path.exists():
        print(f"{log_path} 없음 — 에러 검사 건너뜀")
        return
    text = log_path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    errors = find_errors(lines)
    if not errors:
        print(f"{log_path}: 에러 없음 — OK")
        return

    market = market_of(text)
    steps = list(dict.fromkeys(step for step, _ in errors))
    stopped = any(detail.startswith("중단") for _, detail in errors)
    subject = (f"[candle][ERROR][{market}] {datetime.now():%Y-%m-%d} "
               f"{', '.join(steps)} 단계 에러")
    body = "\n".join([
        f"{market} 실행 중 에러가 발생했습니다.",
        ("파이프라인이 중단되어 최종 리포트가 발송되지 않았습니다." if stopped
         else "파이프라인은 중단되지 않았습니다. 결과를 확인하세요."),
        "",
        "에러가 난 단계:",
        *[f"  - {step}: {detail}" for step, detail in errors],
        "",
        "로그 마지막 40줄:",
        *[line[:300] for line in lines[-40:]],
        "",
        "전체 로그는 첨부 파일을 보세요.",
    ])
    load_env()
    body = gmail_sender.redact(body.encode("utf-8")).decode("utf-8", errors="replace")
    print(f"[ALERT] {subject}")
    if args.dry_run:
        print(body)
        return

    with tempfile.NamedTemporaryFile("w", suffix=".txt", encoding="utf-8") as tmp:
        tmp.write(body)
        tmp.flush()
        subprocess.run([
            sys.executable, "-u", str(_ROOT / "gmail_sender.py"),
            "--subject", subject, "--body-file", tmp.name,
            "--attach-file", str(log_path),
            "--only-me", "--relay", "--sendmail", "YES",
        ], check=False)


if __name__ == "__main__":
    main()

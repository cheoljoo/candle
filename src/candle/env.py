"""프로젝트 루트의 .env 를 os.environ 으로 로드 (stdlib only, 이미 설정된 환경변수는 유지)."""
from __future__ import annotations

import os
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]


def load_env(path: Path | None = None) -> None:
    p = path or (_ROOT / ".env")
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        os.environ.setdefault(k, v)


def get_gmail_credentials() -> tuple[str, str]:
    """(GMAIL_SENDER, GMAIL_APP_PASSWORD) — 없으면 RuntimeError."""
    load_env()
    sender = os.environ.get("GMAIL_SENDER", "")
    pw = os.environ.get("GMAIL_APP_PASSWORD", "")
    if not sender or not pw:
        raise RuntimeError(".env 에 GMAIL_SENDER / GMAIL_APP_PASSWORD 를 설정하세요 (.env.example 참고)")
    return sender, pw

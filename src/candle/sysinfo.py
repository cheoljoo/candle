"""메일에 붙이는 '실행 환경' 정보: 컴퓨터 이름, OS, 역할, IP, 작업 폴더, git, 실행 계정, 프로세스.

gmail_sender.py(KR/US 리포트 메일)와 scripts/cron_report.py(cron 보고 메일)가 같이 쓴다.
외부 서비스에 묻지 않는다. 못 얻은 항목은 '확인 못함'으로 두고 메일은 보낸다.
"""
from __future__ import annotations

import grp
import html
import os
import platform
import pwd
import re
import socket
import subprocess
import sys
import urllib.parse
from datetime import datetime
from pathlib import Path

from .env import load_env

ROOT = Path(__file__).resolve().parents[2]
YT = Path.home() / "code/me/yt-watcher-later"          # 역할 판정(role.py)을 빌린다
UNKNOWN = "확인 못함"


def _run(*command: str) -> str:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=30)
        return done.stdout.strip() if done.returncode == 0 else ""
    except Exception:
        return ""


def clean_url(url: str) -> str:
    """주소에 든 계정·토큰(https://토큰@호스트/…)을 지운다."""
    return re.sub(r"^(\w+://)[^/@]*@", r"\1", url or "")


def addresses() -> list[str]:
    """루프백을 뺀 모든 인터페이스의 주소 (IPv4·IPv6)."""
    out = []
    for line in _run("ip", "-o", "addr", "show").splitlines():
        parts = line.split()
        if len(parts) > 3 and parts[1] != "lo" and parts[2] in ("inet", "inet6"):
            out.append(f"{parts[1]} {parts[3]}")
    return out


def resolved(url: str) -> list[str]:
    host = urllib.parse.urlsplit(url).hostname
    if not host:
        return []
    return [f"{host} → {', '.join(sorted({a[4][0] for a in socket.getaddrinfo(host, None)}))}",
            f"REPORT_URL {clean_url(url)}"]


def role() -> list[str]:
    """서비스·개발 구분과 근거 (yt-watcher-later 의 role.py 기준)."""
    done = subprocess.run(["/usr/bin/python3", "-B", str(YT / "role.py"), "--why"], capture_output=True, text=True, timeout=30)
    return [f"{done.stdout.strip()} (yt-watcher-later 기준)"] if done.returncode == 0 else []


def git_info(folder: Path) -> list[str]:
    git = lambda *a: _run("git", "-c", f"safe.directory={folder}", "-C", str(folder), *a)
    if not (folder / ".git").exists():
        return []
    tags = git("tag", "--points-at", "HEAD").split()
    changed = len(git("status", "--porcelain", "--untracked-files=no").splitlines())
    return [str(folder),
            f"브랜치 {git('rev-parse', '--abbrev-ref', 'HEAD')} · 커밋 {git('log', '-1', '--format=%h')}"
            + (f" · 태그 {', '.join(tags)}" if tags else ""),
            git("log", "-1", "--format=%ad %an: %s", "--date=iso")[:200],
            f"원격 {clean_url(git('remote', 'get-url', 'origin')) or '없음'}",
            f"커밋하지 않은 수정 {changed}개"]


def account() -> list[str]:
    user = pwd.getpwuid(os.getuid())
    groups = ", ".join(f"{g}({grp.getgrgid(g).gr_name})" for g in os.getgroups())
    return [f"{user.pw_name} · uid {os.getuid()} · gid {os.getgid()}({grp.getgrgid(os.getgid()).gr_name})",
            f"그룹 {groups}", f"홈 {user.pw_dir}"]


def process(now: datetime) -> list[str]:
    parent = _run("ps", "-o", "args=", "-p", str(os.getppid()))
    return [f"PID {os.getpid()} · 부모 {os.getppid()} ({parent[:120]})", " ".join([sys.executable, *sys.argv]),
            f"{now.astimezone():%Y-%m-%d %H:%M:%S %Z (UTC%z)}"]


def collect(repos: list[tuple[str, Path]], now: datetime | None = None) -> list[tuple[str, list[str]]]:
    """[(항목, [줄, …])]. repos: [(표시 이름, 폴더)] — git 정보를 낼 저장소."""
    load_env()
    now = now or datetime.now()
    url = os.environ.get("REPORT_URL", "")
    items = [
        ("시스템", lambda: [f"{socket.gethostname()} (FQDN {socket.getfqdn()})", platform.platform(),
                          f"Python {platform.python_version()}"]),
        ("역할", role),
        ("IP 주소", addresses),
        ("접속 주소의 IP", lambda: resolved(url)),
        ("작업 폴더(cwd)", lambda: [os.getcwd(), f"프로젝트 {ROOT}"]),
        ("실행 계정(id)", account),
        ("프로세스", lambda: process(now)),
    ]
    items += [(label, lambda f=folder: git_info(f)) for label, folder in repos]
    out = []
    for name, get in items:
        try:
            lines = get() or [UNKNOWN]
        except Exception as error:
            lines = [f"{UNKNOWN} ({type(error).__name__})"]
        out.append((name, lines))
    return out


def as_text(items: list[tuple[str, list[str]]]) -> str:
    return "\n".join(["실행 환경"] + [line for k, v in items for line in (f"  {k}", *(f"    {x}" for x in v))])


def as_html_table(items: list[tuple[str, list[str]]], cell: str) -> str:
    """cell: <td> 에 붙일 style 문자열(따옴표 안쪽)."""
    return "".join(
        f'<tr><td class="c-line" style="{cell}white-space:nowrap;">{html.escape(k)}</td>'
        f'<td class="c-line" style="{cell}font-size:12px;word-break:break-all;">'
        f'{"<br>".join(html.escape(x) for x in v)}</td></tr>' for k, v in items)

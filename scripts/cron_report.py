"""birkin 의 전체 cron job 실행 결과를 모아 HTML 메일 1통으로 보고한다 (규칙 판정, AI 사용 안 함).

    uv run python scripts/cron_report.py              # 보내기 (수신자는 OWNER 한 명)
    uv run python scripts/cron_report.py --dry-run DIR # 보내지 않고 DIR 에 report.html 과 첨부 저장

목록은 실행할 때마다 `crontab -l` 에서 읽는다. 판정 규칙이 없는 job 이 생기면 '규칙 없음'으로 표시되므로
RULES 에 한 줄을 추가한다. 판정은 그 job 의 가장 최근 예정 시각 이후에 로그가 쓰였는지, 끝났다는 줄이
있는지, 오류 줄이 있는지로 한다.
"""
from __future__ import annotations

import argparse
import csv
import grp
import gzip
import html
import json
import os
import platform
import pwd
import re
import shutil
import smtplib
import socket
import sqlite3
import subprocess
import sys
import traceback
import urllib.parse
from datetime import datetime, timedelta
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from candle.env import get_gmail_credentials, load_env  # noqa: E402

OWNER = "cheoljoo@gmail.com"          # 다른 사람에게는 보내지 않는다
HOME = Path.home()
ME = HOME / "code/me"
HUB = HOME / "market-data-hub"
YT = ME / "yt-watcher-later"
YT_BACKUP = HOME / "yt-watcher-later-backup"
GZIP_OVER = 300_000

# key: cron 명령에 들어 있는 글자. log: 로그 파일. begin: 마지막 실행의 시작 줄(없으면 파일 전체).
# done: 끝까지 갔다는 줄. good: 있어야 정상인 줄(없으면 주의). show: 요약에 옮길 줄. proc: 실행 중 확인용.
RULES = [
    dict(key="candle.sh kr", name="candle 국내(KR)", log=ME / "candle/candle-v2-kr.log", begin=None,
         done=r"^\[mail\] 완료", good=r"^\[mail\] 완료 — 성공 [1-9]\d* / 실패 0",
         show=r"^(\S+ result:|gmail-etf:|\[mail\] 완료|\[의심\]|\[기준변경\]|\[속도제한\])", proc="candle.sh kr"),
    dict(key="candle.sh us", name="candle 미국(US)", log=ME / "candle/candle-v2-us.log", begin=None,
         done=r"^\[mail\] 완료", good=r"^\[mail\] 완료 — 성공 [1-9]\d* / 실패 0",
         show=r"^(\S+ result:|\[mail\] 완료|\[의심\]|\[기준변경\]|\[속도제한\])", proc="candle.sh us"),
    dict(key="stock_index", name="stock_index 일일 수집", log=ME / "stock_index/logs/collect.log",
         begin=r"^=== run_daily ", done=r"^=== Done ===", good=r"^\[report\] 결과 메일 발송: .*성공",
         show=r"^(\[done\]|\[alerts\]|\[report\]|\[foreign-flow\]|\[samsung\])", proc="scripts/run_daily.py"),
    dict(key="yt-watcher-later/run_skill.sh", name="yt-watcher-later", log=ME / "yt-watcher-later/logs/daily.log",
         begin=r"^===== .* 시작", done=r"^===== .* 종료", good=r"^메일 보냄: .*정상",
         show=r"^(수집 성공|all_done|DB 백업:|메일 보냄|inbox:)", proc="run_skill.sh"),
    dict(key="my-news", name="my-news", log=ME / "my-news/data/fetch.log", begin=None, done=r"완료!", good=None,
         show=r"^\s*(새로 처리|전체 뉴스)", proc="fetch_news.py"),
    dict(key="tax-news-digest", name="tax-news-digest", log=ME / "tax-news-digest/logs/daily.log",
         begin=r"^=== tax-news-digest daily ", done=r"^메일 발송:", good=r"^메일 발송: .*성공",
         show=r"^(일일 기록|메일 발송|PDF 텍스트)", proc="collector daily"),
    dict(key="market_data_hub backup", name="market-data-hub 백업", log=HUB / "logs/backup.log", begin=None, tail=3,
         done=r"^pushed:", good=None, show=r"^pushed:", proc="market_data_hub backup"),
    dict(key="financial-statement-analysis", name="기업 재무 분석",
         log=HOME / "code/financial-statement-analysis/data/cron.log", begin=r"^\d{4}-\d\d-\d\d [\d:]+ 시작",
         done=r"^\d{4}-\d\d-\d\d [\d:]+ 끝", good=None, show=r"(^회사 화면|살 만한 후보|제한 시간)",
         proc="financial-statement-analysis/cron.sh"),
]

FATAL = re.compile(r"make(\[\d+\])?: \*\*\*|제한 시간 .* 초과로 중단")
PROBLEM = re.compile(r"Traceback|\[ERROR\]|\bERROR\b|Error occurred|실패(?![\s:=]*0)(?!\s*없)|make(\[\d+\])?: \*\*\*")
ORDER = {"실패": 0, "주의": 1, "실행 중": 2, "규칙 없음": 3, "아직": 4, "정상": 5}
COLOR = {"실패": "#be123c", "주의": "#b45309", "실행 중": "#1d4ed8", "규칙 없음": "#7c3aed", "아직": "#64748b", "정상": "#15803d"}


# ── crontab ──────────────────────────────────────────────────────────────────
def _values(field: str, low: int, high: int) -> set[int]:
    out: set[int] = set()
    for part in field.split(","):
        body, _, step = part.partition("/")
        if body == "*":
            first, last = low, high
        elif "-" in body:
            first, last = (int(x) for x in body.split("-"))
        else:
            first = int(body)
            last = high if step else first
        out.update(range(first, last + 1, int(step or 1)))
    return out


def previous_run(schedule: str, now: datetime) -> datetime | None:
    """now 이전의 가장 최근 예정 시각 (31일 안에 없으면 None)."""
    minute, hour, dom, month, dow = schedule.split()
    minutes, hours = _values(minute, 0, 59), _values(hour, 0, 23)
    days, months = _values(dom, 1, 31), _values(month, 1, 12)
    weekdays = {d % 7 for d in _values(dow, 0, 7)}
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for back in range(32):
        day = today - timedelta(days=back)
        on_dom, on_dow = day.day in days, (day.isoweekday() % 7) in weekdays
        matches = (on_dom or on_dow) if dom != "*" and dow != "*" else (on_dom and on_dow)
        if day.month not in months or not matches:
            continue
        for h in sorted(hours, reverse=True):
            for m in sorted(minutes, reverse=True):
                when = day.replace(hour=h, minute=m)
                if when <= now:
                    return when
    return None


def cron_jobs(text: str) -> tuple[list[tuple[str, str]], list[str]]:
    """([(일정 5칸, 명령)], [주석으로 꺼 둔 줄])."""
    jobs, off = [], []
    pattern = re.compile(r"^((?:[\d*/,-]+\s+){5})(.+)$")
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#"):
            if pattern.match(line.lstrip("# ")):
                off.append(line.lstrip("# "))
            continue
        found = pattern.match(line)
        if found:
            jobs.append((" ".join(found[1].split()), found[2]))
    return jobs, off


# ── 판정 ─────────────────────────────────────────────────────────────────────
def last_segment(text: str, begin: str | None, tail: int | None = None) -> str:
    lines = text.splitlines()
    if begin:
        starts = [i for i, line in enumerate(lines) if re.search(begin, line)]
        if starts:
            lines = lines[starts[-1]:]
    if tail:
        lines = lines[-tail:]
    return "\n".join(lines)


def running(pattern: str) -> bool:
    return subprocess.run(["pgrep", "-f", pattern], capture_output=True).returncode == 0


def judge(segment: str, rule: dict, written: datetime | None, expected: datetime | None,
          now: datetime, alive: bool) -> tuple[str, str, list[str], list[str]]:
    """(상태, 이유, 요약 줄, 문제 줄)."""
    lines = segment.splitlines()
    show = [x.strip()[:200] for x in lines if re.search(rule["show"], x)][-12:]
    problems = [x.strip()[:200] for x in lines if not x.startswith("{") and PROBLEM.search(x)]
    if expected and (written is None or written < expected - timedelta(minutes=1)):
        if alive:
            return "실행 중", "프로세스가 돌고 있음", [], []
        if now - expected < timedelta(minutes=10):
            return "아직", "예정 시각 직후", [], []
        return "실패", f"예정 시각 {expected:%m-%d %H:%M} 이후 실행 기록 없음", show, problems
    if not re.search(rule["done"], segment, re.M):
        if alive:
            return "실행 중", "아직 끝나지 않음", show, problems
        return "실패", "끝까지 가지 못함 (완료 줄 없음)", show, problems
    if any(FATAL.search(x) for x in lines):
        return "실패", "중간에 중단됨", show, problems
    if rule["good"] and not re.search(rule["good"], segment, re.M):
        return "주의", "끝났지만 성공 표시(메일 발송 등)가 없음", show, problems
    if problems:
        return "주의", f"끝까지 실행, 오류·실패 줄 {len(problems)}개", show, problems
    return "정상", "끝까지 실행", show, problems


def inspect(schedule: str, command: str, now: datetime) -> dict:
    expected = previous_run(schedule, now)
    rule = next((r for r in RULES if r["key"] in command), None)
    result = dict(schedule=schedule, command=command, expected=expected, written=None,
                  show=[], problems=[], segment="", log=None)
    if rule is None:
        name = command[:80]
        return result | dict(name=name, state="규칙 없음", reason="scripts/cron_report.py 의 RULES 에 추가 필요")
    log: Path = rule["log"]
    written = datetime.fromtimestamp(log.stat().st_mtime) if log.exists() else None
    segment = last_segment(log.read_text(encoding="utf-8", errors="replace"), rule["begin"], rule.get("tail")) if written else ""
    state, reason, show, problems = judge(segment, rule, written, expected, now, running(rule["proc"]))
    if rule["key"] == "market_data_hub backup":
        ahead = _run("git", "-C", str(HUB), "status", "-sb").split("\n")[0]
        show.append(_run("git", "-C", str(HUB), "log", "-1", "--format=마지막 커밋 %h %ad", "--date=format:%m-%d %H:%M"))
        if "ahead" in ahead and state == "정상":
            state, reason = "주의", "push 되지 않은 커밋이 있음"
    return result | dict(name=rule["name"], state=state, reason=reason, written=written,
                         show=show, problems=problems, segment=segment, log=log)


def _run(*command: str) -> str:
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=60).stdout.strip()
    except Exception as error:
        return f"(확인 실패: {type(error).__name__})"


def system_checks(now: datetime) -> list[tuple[str, str, bool]]:
    """[(항목, 값, 이상 여부)]."""
    rows = []
    active = _run("systemctl", "is-active", "cron")
    rows.append(("cron 서비스", active, active != "active"))
    disk = shutil.disk_usage("/")
    used = disk.used / disk.total
    rows.append(("디스크 /", f"{used:.0%} 사용, 남음 {disk.free / 2**30:.0f}GB", used > 0.85))
    block = HUB / "data/krx/block.json"
    rows.append(("KRX 접속 제한", block.read_text()[:200] if block.exists() else "없음", block.exists()))
    calls = HUB / "data/krx/calls_today.json"
    if calls.exists():
        data = json.loads(calls.read_text())
        rows.append(("KRX 웹 요청 수", f"{data.get('date')}: {data.get('calls')}회 {data.get('by', '')}", data.get("calls", 0) > 1200))
    size = _run("du", "-sh", str(HUB / "backup"), str(HUB / ".git")).replace("\n", " / ")
    rows.append(("hub 백업 크기 (backup / .git)", re.sub(r"\t\S+", "", size), False))
    try:
        con = sqlite3.connect(f"file:{HUB / 'data/hub.db'}?mode=ro", uri=True, timeout=30)
        with open(ROOT / "data/instruments.csv", encoding="utf-8-sig", newline="") as f:
            universe = {row["ticker"] for row in csv.DictReader(f)}   # 지금 대상이 아닌 옛 종목은 빼고 센다
        for market in ("KR", "US"):
            last = dict(con.execute("SELECT key, max(date) FROM daily_bar WHERE source='candle' AND key>=? AND key<? GROUP BY key",
                                    (f"{market}:", f"{market};")))
            last = {k: v for k, v in last.items() if k.split(":")[1] in universe}
            top = max(last.values())
            behind = sorted(k.split(":")[1] for k, v in last.items() if v < top)
            note = f"최신 {top}, {len(last)}종목 중 뒤처진 {len(behind)}개"
            if behind:
                note += ": " + ", ".join(behind[:10]) + (" …" if len(behind) > 10 else "")
            old = (now - datetime.fromisoformat(top)).days > 5
            rows.append((f"일봉 {market}", note, old or len(behind) > len(last) * 0.1))
        con.close()
    except Exception as error:
        rows.append(("일봉", f"확인 실패: {type(error).__name__}: {error}", True))
    return rows


# ── 실행 환경 ────────────────────────────────────────────────────────────────
# 항목은 yt-watcher-later 의 sysinfo.py 와 같다. 못 얻은 항목은 '확인 못함' 으로 두고 메일은 보낸다.
UNKNOWN = "확인 못함"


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


def repositories(commands: list[str]) -> list[tuple[str, Path]]:
    """cron 명령에 나오는 폴더들의 git 저장소 + yt 의 DB 백업 저장소."""
    folders = []
    for command in commands:
        for token in re.findall(r"(?:\$HOME|~|/home)[^\s;&|<>]*", command):
            path = Path(token.replace("$HOME", str(HOME)).replace("~", str(HOME), 1))
            folder = path if path.is_dir() else path.parent
            while folder != folder.parent and not (folder / ".git").exists():
                folder = folder.parent
            if (folder / ".git").exists() and folder not in folders:
                folders.append(folder)
    return [("git (소스)", f) for f in folders] + [("git (DB 백업)", YT_BACKUP)]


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


def environment(commands: list[str], now: datetime) -> list[tuple[str, list[str]]]:
    load_env()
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
    items += [(label, lambda f=folder: git_info(f)) for label, folder in repositories(commands)]
    out = []
    for name, get in items:
        try:
            lines = get() or [UNKNOWN]
        except Exception as error:
            lines = [f"{UNKNOWN} ({type(error).__name__})"]
        out.append((name, lines))
    return out


# ── 비밀값 가리기 ────────────────────────────────────────────────────────────
def secrets() -> list[str]:
    files = [ROOT / ".env", HOME / ".env", HOME / "code/sage-wiki/.env", HOME / "code/financial-statement-analysis/.env",
             HUB / ".env", *ME.glob("*/.env")]
    found = set()
    for path in files:
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"\s*(?:export\s+)?(\w+)\s*=\s*(.*)", line)
            if m and re.search(r"KEY|PASS|PW|TOKEN|SECRET|KRX_ID", m[1]) and not m[1].endswith("FILE"):
                value = m[2].strip().strip("\"'")
                if len(value) >= 6:
                    found.add(value)
    return sorted(found, key=len, reverse=True)


def redact(text: str, values: list[str]) -> str:
    for value in values:
        text = text.replace(value, "***")
    text = re.sub(r"(://)[^/\s:@]+:[^/\s@]+@", r"\1***@", text)
    return re.sub(r"(로그인 ID:\s*)\S+", r"\1***", text)


# ── 본문 ─────────────────────────────────────────────────────────────────────
def render(results: list[dict], system: list[tuple], env: list[tuple], off: list[str], now: datetime) -> str:
    esc = html.escape
    cell = 'class="c-line" style="padding:7px 9px;border-bottom:1px solid #e2e8f0;vertical-align:top;'
    badge = lambda s: (f'<span style="background:{COLOR[s]};color:#fff;border-radius:9999px;padding:2px 9px;'
                       f'font-size:12px;font-weight:700;white-space:nowrap;">{s}</span>')
    count = {s: sum(r["state"] == s for r in results) for s in ORDER}
    head = " · ".join(f"{s} {n}" for s, n in count.items() if n)
    rows = "".join(
        f'<tr><td {cell}">{badge(r["state"])}</td><td {cell}"><b>{esc(r["name"])}</b><br>'
        f'<span class="c-muted" style="color:#64748b;font-size:12px;">{esc(r["schedule"])}</span></td>'
        f'<td {cell}font-size:12px;">예정 {r["expected"]:%m-%d %H:%M}<br>기록 '
        f'{r["written"].strftime("%m-%d %H:%M") if r["written"] else "-"}</td><td {cell}font-size:12px;">{esc(r["reason"])}</td></tr>'
        for r in results)
    details = ""
    for r in results:
        if not r["show"] and not r["problems"]:
            continue
        block = lambda lines: ('<div style="font-family:monospace;font-size:11px;line-height:1.5;word-break:break-all;">'
                               + "<br>".join(esc(x) for x in lines) + "</div>")
        details += f'<h3 style="font-size:14px;margin:18px 0 6px;">{badge(r["state"])} {esc(r["name"])}</h3>'
        details += block(r["show"])
        if r["problems"]:
            unique = list(dict.fromkeys(r["problems"]))
            details += (f'<div style="margin-top:6px;font-size:12px;color:#b45309;">오류·실패 줄 {len(r["problems"])}개'
                        f' (처음 6개, 전체는 첨부)</div>' + block(unique[:6]))
    sysrows = "".join(
        f'<tr><td {cell}white-space:nowrap;">{esc(k)}</td><td {cell}font-size:12px;{"color:#b45309;font-weight:700;" if bad else ""}">'
        f'{"⚠ " if bad else ""}{esc(v)}</td></tr>' for k, v, bad in system)
    envrows = "".join(
        f'<tr><td {cell}white-space:nowrap;">{esc(k)}</td><td {cell}font-size:12px;word-break:break-all;">'
        f'{"<br>".join(esc(x) for x in v)}</td></tr>' for k, v in env)
    disabled = "".join(f"<li>{esc(x[:140])}</li>" for x in off)
    table = '<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;font-size:13px;">'
    return f"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8">
<meta name="color-scheme" content="light dark"><meta name="supported-color-schemes" content="light dark">
<style>:root{{color-scheme:light dark}}@media (prefers-color-scheme:dark){{.c-page{{background:#0f172a !important;color:#e2e8f0 !important}}
.c-card{{background:#1e293b !important;color:#e2e8f0 !important}}.c-muted{{color:#94a3b8 !important}}.c-line{{border-color:#334155 !important}}}}</style></head>
<body class="c-page" style="margin:0;padding:16px;background:#f8fafc;color:#1e293b;font-family:ui-sans-serif,system-ui,'Apple SD Gothic Neo','Malgun Gothic',sans-serif;">
<div class="c-card" style="max-width:760px;margin:0 auto;background:#fff;border-radius:12px;padding:20px 22px;">
<div style="font-size:20px;font-weight:700;">birkin cron 보고</div>
<div class="c-muted" style="font-size:13px;color:#64748b;margin:3px 0 14px;">{now:%Y-%m-%d %H:%M} · {esc(head)}</div>
{table}{rows}</table>
<h2 style="font-size:16px;margin:22px 0 6px;">시스템·자료 상태</h2>{table}{sysrows}</table>
<h2 style="font-size:16px;margin:22px 0 0;">job 별 내용</h2>{details}
<h2 style="font-size:16px;margin:22px 0 6px;">실행 환경</h2>{table}{envrows}</table>
{f'<h2 style="font-size:16px;margin:22px 0 6px;">꺼 둔 줄 (주석)</h2><ul class="c-muted" style="font-size:12px;color:#64748b;">{disabled}</ul>' if off else ""}
<p class="c-muted" style="font-size:11px;color:#94a3b8;margin-top:20px;">scripts/cron_report.py 가 로그를 규칙으로 판정한 결과입니다. 첨부는 job 별 마지막 실행 로그와 crontab 입니다 (비밀값은 *** 처리).</p>
</div></body></html>"""


def attachments(results: list[dict], crontab: str, values: list[str]) -> list[tuple[str, bytes]]:
    files = [("crontab.txt", redact(crontab, values).encode())]
    for r in results:
        if not r["segment"]:
            continue
        stem = re.sub(r"[^A-Za-z0-9_.-]+", "-", r["log"].relative_to(HOME).as_posix().replace("code/me/", ""))
        data = redact(r["segment"], values).encode()
        if len(data) > GZIP_OVER:
            files.append((f"{stem}.gz", gzip.compress(data)))
        else:
            files.append((f"{stem}.txt", data))
    return files


def send(subject: str, text: str, body_html: str, files: list[tuple[str, bytes]]) -> None:
    sender, password = get_gmail_credentials()
    message = MIMEMultipart("mixed")
    message["Subject"], message["From"], message["To"] = subject, sender, OWNER
    body = MIMEMultipart("alternative")
    body.attach(MIMEText(text, "plain", "utf-8"))
    body.attach(MIMEText(body_html, "html", "utf-8"))
    message.attach(body)
    for name, data in files:
        part = MIMEBase("application", "gzip") if name.endswith(".gz") else MIMEBase("text", "plain", charset="utf-8")
        part.set_payload(data)
        encoders.encode_base64(part)
        part.add_header("Content-Disposition", "attachment", filename=name)
        message.attach(part)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=120) as server:
        server.login(sender, password)
        server.sendmail(sender, [OWNER], message.as_string())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", metavar="DIR", help="보내지 않고 DIR 에 저장")
    args = parser.parse_args()
    now = datetime.now()
    crontab = subprocess.run(["crontab", "-l"], capture_output=True, text=True, check=True).stdout
    jobs, off = cron_jobs(crontab)
    results = []
    for schedule, command in jobs:
        if "cron_report.py" in command:
            continue
        try:
            results.append(inspect(schedule, command, now))
        except Exception as error:        # job 하나를 못 읽어도 나머지는 보고한다
            results.append(dict(name=command[:80], schedule=schedule, expected=now, written=None, state="실패",
                                reason=f"보고 script 가 확인하지 못함: {type(error).__name__}: {error}",
                                show=[], problems=[], segment="", log=None))
    results.sort(key=lambda r: ORDER[r["state"]])
    values = secrets()
    for r in results:
        r["show"] = [redact(x, values) for x in r["show"]]
        r["problems"] = [redact(x, values) for x in r["problems"]]
        r["command"] = redact(r["command"], values)
    system = system_checks(now)
    env = environment([command for _, command in jobs], now)
    body = redact(render(results, system, env, off, now), values)
    count = " · ".join(f"{s} {n}" for s in ORDER if (n := sum(r["state"] == s for r in results)))
    subject = f"[birkin][cron] {now:%Y-%m-%d %H:%M} — {count}"
    text = "\n".join([subject, ""] + [f"[{r['state']}] {r['name']}: {r['reason']}" for r in results]
                     + [""] + [f"{'! ' if bad else ''}{k}: {v}" for k, v, bad in system]
                     + ["", "== 실행 환경"] + [line for k, v in env for line in (k, *(f"  {x}" for x in v))])
    files = attachments(results, crontab, values)
    if args.dry_run:
        out = Path(args.dry_run)
        out.mkdir(parents=True, exist_ok=True)
        (out / "report.html").write_text(body, encoding="utf-8")
        for name, data in files:
            (out / name).write_bytes(data)
        print(text)
        print("첨부:", ", ".join(f"{n} ({len(d) // 1024}KB)" for n, d in files))
        return 0
    send(subject, redact(text, values), body, files)
    print(f"{now:%F %T} 발송: {subject}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        trace = traceback.format_exc()
        print(trace, file=sys.stderr)
        if "--dry-run" not in sys.argv:       # 보고 자체가 실패하면 어디서였는지 알린다
            safe = redact(trace, secrets())
            send("[birkin][cron] 보고 script 실패", safe, f"<pre>{html.escape(safe)}</pre>", [])
        sys.exit(1)

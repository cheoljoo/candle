"""gmail_sender.py — Candle 투자 리포트 메일 발송.

수신자 목록 : config/recipients.yml
발송 방식   : 각 수신자에게 개별 To: (1인 1메일) — 추후 개인별 맞춤 내용 대비
--only-me   : owner(cheoljoo@gmail.com)에게만 발송
본문 자동생성: --decisions-json 지정 시 의사결정 요약 + 대시보드 링크 자동 구성
기존 호환   : --body-file 로 직접 본문 파일 지정 가능
"""
from __future__ import annotations

import argparse
import ast
import html as html_lib
import json
import os
import re
import smtplib
from collections import defaultdict
from datetime import date, datetime
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import yaml

from candle.env import get_gmail_credentials, load_env


# ── 설정 로드 ────────────────────────────────────────────────────────────────
_CONFIG_DIR = Path(__file__).parent / "config"

def _load_recipients() -> dict:
    p = _CONFIG_DIR / "recipients.yml"
    if not p.exists():
        return {"owner": "cheoljoo@gmail.com", "recipients": [], "dashboard_url": ""}
    with p.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


# ── HTML 테마 (light 기본 + dark) ─────────────────────────────────────────────
# light 색은 각 요소의 inline style, dark 색은 아래 media query 가 class 로 덮어쓴다.
# prefers-color-scheme 를 무시하는 클라이언트(Gmail 등)는 light 로 보이거나 자체 변환한다.
_DARK_RULES = {
    "c-page":       "background:#0f172a !important;color:#e2e8f0 !important",
    "c-card":       "background:#1e293b !important",
    "c-text":       "color:#e2e8f0 !important",
    "c-muted":      "color:#94a3b8 !important",
    "c-header":     "background:#1e3a8a !important",
    "c-footer":     "background:#111c33 !important;border-color:#334155 !important",
    "c-line":       "border-color:#334155 !important",
    "c-buy":        "color:#6ee7b7 !important",
    "c-sell":       "color:#fda4af !important",
    "c-buy-head":   "background:#14352a !important",
    "c-sell-head":  "background:#3f1d2b !important",
    "c-buy-badge":  "background:#14532d !important;color:#bbf7d0 !important",
    "c-sell-badge": "background:#881337 !important;color:#fecdd3 !important",
}
_THEME_HEAD = (
    '<meta name="color-scheme" content="light dark">'
    '<meta name="supported-color-schemes" content="light dark">'
    '<style>:root{color-scheme:light dark;supported-color-schemes:light dark;}'
    '@media (prefers-color-scheme: dark){'
    + "".join(f".{name}{{{css};}}" for name, css in _DARK_RULES.items())
    + '}</style>'
)


# ── 의사결정 본문 자동 생성 ───────────────────────────────────────────────────
_TYPE_DESC = {
    "type1_1":  "MA10M 교차(-→+) 매수 / (+→-) 매도, 10주 고정",
    "type1_2":  "MA10M 교차(-→+) 전액 매수 / (+→-) 전량 매도",
    "type2_1":  "+8일 연속 → 매수 / -4일 연속 → 매도, 10주 고정",
    "type2_2":  "+8일 연속 → 전액 매수 / -4일 연속 → 전량 매도",
    "type2_1b": "+33일 연속 → 매수 / -5일 연속 → 매도, 10주 고정",
    "type2_2b": "+33일 연속 → 전액 매수 / -5일 연속 → 전량 매도",
    "type3":    "90일 주기 적립식 매수",
}


def _build_body_from_decisions(decisions_json_path: str, dashboard_url: str) -> str:
    """decisions.json 을 읽어 메일 본문 문자열 생성."""
    try:
        with open(decisions_json_path, encoding="utf-8") as f:
            decisions: list[dict] = json.load(f)
    except Exception as e:
        return f"(의사결정 데이터 로드 실패: {e})"

    today_str = date.today().strftime("%Y-%m-%d")

    # type3(적립식) 제외 후 action 별 분류
    filtered = [d for d in decisions if not d.get("source", "").startswith("rule:type3")]

    buys  = [d for d in filtered if d.get("action") == "buy"]
    sells = [d for d in filtered if d.get("action") == "sell"]

    # ticker별로 전략 묶기
    def _group_by_ticker(rows: list[dict]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for d in rows:
            tk = d["ticker"]
            if tk not in out:
                out[tk] = {
                    "name": d.get("name", ""),
                    "group": d.get("group_name", ""),
                    "rank": d.get("rank_in_group"),
                    "price": d.get("price"),
                    "types": [],
                }
            src = d.get("source", "")
            if src.startswith("rule:"):
                out[tk]["types"].append(src[5:])
        return out

    buy_map  = _group_by_ticker(buys)
    sell_map = _group_by_ticker(sells)

    def _fmt_ticker_line(tk: str, info: dict) -> str:
        rank_str = f", 순위 {info['rank']}위" if info["rank"] else ""
        price_str = f"  @ {info['price']:,.0f}" if info["price"] else ""
        types_str = " · ".join(sorted(set(info["types"])))
        return (f"  • {info['name']} ({tk}) [{info['group']}{rank_str}]{price_str}"
                f"\n      전략: {types_str}")

    lines: list[str] = []
    lines.append(f"안녕하세요,")
    lines.append(f"")
    lines.append(f"{today_str} Candle 투자 리포트입니다.")
    lines.append(f"")
    lines.append(f"📊 대시보드: {dashboard_url}")
    lines.append(f"")
    lines.append("─" * 50)

    if buy_map:
        lines.append(f"📈 BUY 신호 — {len(buy_map)}종목")
        for tk, info in sorted(buy_map.items(), key=lambda x: (x[1]["group"], x[0])):
            lines.append(_fmt_ticker_line(tk, info))
    else:
        lines.append("📈 BUY 신호 — 없음")

    lines.append("")

    if sell_map:
        lines.append(f"📉 SELL 신호 — {len(sell_map)}종목")
        for tk, info in sorted(sell_map.items(), key=lambda x: (x[1]["group"], x[0])):
            lines.append(_fmt_ticker_line(tk, info))
    else:
        lines.append("📉 SELL 신호 — 없음")

    lines.append("─" * 50)
    lines.append("")
    lines.append("전략 설명:")
    for code, desc in _TYPE_DESC.items():
        lines.append(f"  {code:<10}: {desc}")
    lines.append("")
    lines.append("─" * 50)
    lines.append(f"* type3(적립식) 신호는 요약에서 제외됩니다.")
    lines.append(f"* 상세 내용은 대시보드에서 확인하세요.")

    return "\n".join(lines)


def _build_html_body_from_decisions(decisions_json_path: str, dashboard_url: str) -> str:
    """decisions.json 을 읽어 HTML 메일 본문 생성 (이메일 클라이언트 호환 인라인 스타일)."""
    try:
        with open(decisions_json_path, encoding="utf-8") as f:
            decisions: list[dict] = json.load(f)
    except Exception as e:
        return f"<p>(의사결정 데이터 로드 실패: {e})</p>"

    today_str = date.today().strftime("%Y-%m-%d")

    filtered = [d for d in decisions if not d.get("source", "").startswith("rule:type3")]
    buys  = [d for d in filtered if d.get("action") == "buy"]
    sells = [d for d in filtered if d.get("action") == "sell"]

    def _group_by_ticker(rows: list[dict]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for d in rows:
            tk = d["ticker"]
            if tk not in out:
                out[tk] = {
                    "name": d.get("name", ""),
                    "group": d.get("group_name", ""),
                    "rank": d.get("rank_in_group"),
                    "price": d.get("price"),
                    "types": [],
                }
            src = d.get("source", "")
            if src.startswith("rule:"):
                out[tk]["types"].append(src[5:])
        return out

    buy_map  = _group_by_ticker(buys)
    sell_map = _group_by_ticker(sells)

    def _ticker_rows_html(ticker_map: dict, action: str) -> str:
        color = "#065f46" if action == "buy" else "#9f1239"
        bg    = "#f0fdf4" if action == "buy" else "#fff1f2"
        border= "#bbf7d0" if action == "buy" else "#fecdd3"
        rows = []
        for tk, info in sorted(ticker_map.items(), key=lambda x: (x[1]["group"], x[0])):
            rank_str  = f" · 순위 {info['rank']}위" if info["rank"] else ""
            price_str = f"{info['price']:,.0f}" if info["price"] else "-"
            types_str = " · ".join(sorted(set(info["types"])))
            rows.append(
                f'<tr class="c-line" style="border-bottom:1px solid {border};">'
                f'<td class="c-{action}" style="padding:8px 10px;font-weight:600;color:{color};">'
                f'{info["name"]}<br><span class="c-muted" style="font-weight:400;font-size:12px;color:#64748b;">'
                f'{tk} | {info["group"]}{rank_str}</span></td>'
                f'<td class="c-{action}" style="padding:8px 10px;text-align:right;color:{color};font-weight:600;">{price_str}</td>'
                f'<td class="c-muted" style="padding:8px 10px;font-size:12px;color:#475569;">{types_str}</td>'
                f'</tr>'
            )
        return "".join(rows)

    buy_rows  = _ticker_rows_html(buy_map,  "buy")
    sell_rows = _ticker_rows_html(sell_map, "sell")

    def _section_html(title: str, count: int, rows_html: str, action: str) -> str:
        badge_bg  = "#dcfce7" if action == "buy" else "#ffe4e6"
        badge_col = "#15803d" if action == "buy" else "#be123c"
        head_bg   = "#f0fdf4" if action == "buy" else "#fff1f2"
        if not rows_html:
            return (f'<div style="margin-bottom:24px;">'
                    f'<h2 class="c-text" style="font-size:16px;font-weight:700;margin:0 0 8px;">{title}</h2>'
                    f'<p class="c-muted" style="color:#94a3b8;font-size:13px;">신호 없음</p></div>')
        return (
            f'<div style="margin-bottom:24px;">'
            f'<h2 class="c-text" style="font-size:16px;font-weight:700;margin:0 0 8px;">'
            f'{title} '
            f'<span class="c-{action}-badge" style="background:{badge_bg};color:{badge_col};font-size:12px;'
            f'padding:2px 8px;border-radius:9999px;font-weight:600;">{count}종목</span></h2>'
            f'<table class="c-line" style="width:100%;border-collapse:collapse;font-size:13px;'
            f'border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;">'
            f'<thead><tr class="c-{action}-head" style="background:{head_bg};">'
            f'<th class="c-muted" style="text-align:left;padding:8px 10px;color:#475569;">종목</th>'
            f'<th class="c-muted" style="text-align:right;padding:8px 10px;color:#475569;">현재가</th>'
            f'<th class="c-muted" style="text-align:left;padding:8px 10px;color:#475569;">전략</th>'
            f'</tr></thead>'
            f'<tbody>{rows_html}</tbody>'
            f'</table></div>'
        )

    buy_section  = _section_html("📈 BUY 신호",  len(buy_map),  buy_rows,  "buy")
    sell_section = _section_html("📉 SELL 신호", len(sell_map), sell_rows, "sell")

    type_desc_rows = "".join(
        f'<tr class="c-line" style="border-bottom:1px solid #f1f5f9;">'
        f'<td class="c-text" style="padding:5px 10px;font-family:monospace;font-size:12px;color:#0f172a;'
        f'white-space:nowrap;">{code}</td>'
        f'<td class="c-muted" style="padding:5px 10px;font-size:12px;color:#475569;">{desc}</td>'
        f'</tr>'
        for code, desc in _TYPE_DESC.items()
    )

    dashboard_btn = (
        f'<a href="{dashboard_url}" style="display:inline-block;margin-top:4px;'
        f'padding:8px 20px;background:#1e40af;color:#fff;text-decoration:none;'
        f'border-radius:6px;font-size:13px;font-weight:600;">대시보드 바로가기 →</a>'
    ) if dashboard_url else ""

    html = f"""<!DOCTYPE html>
<html lang="ko">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">{_THEME_HEAD}</head>
<body class="c-page" style="margin:0;padding:0;background:#f8fafc;font-family:ui-sans-serif,system-ui,'Apple SD Gothic Neo','Malgun Gothic',sans-serif;color:#1e293b;">
<table class="c-page" width="100%" cellpadding="0" cellspacing="0" style="background:#f8fafc;">
<tr><td align="center" style="padding:24px 16px;">
<table class="c-card" width="640" cellpadding="0" cellspacing="0" style="max-width:640px;width:100%;background:#fff;border-radius:12px;box-shadow:0 1px 4px rgba(0,0,0,.08);overflow:hidden;">

  <!-- Header -->
  <tr><td class="c-header" style="background:#1e40af;padding:24px 28px;">
    <div style="font-size:22px;font-weight:700;color:#fff;">🕯️ Candle 투자 리포트</div>
    <div style="font-size:13px;color:#bfdbfe;margin-top:4px;">기준일 {today_str}</div>
    {f'<div style="margin-top:12px;">{dashboard_btn}</div>' if dashboard_url else ""}
  </td></tr>

  <!-- Body -->
  <tr><td style="padding:24px 28px;">
    <!--progress-->
    {buy_section}
    {sell_section}

    <!-- 전략 설명 -->
    <div style="margin-top:8px;">
      <h3 class="c-muted" style="font-size:14px;font-weight:600;color:#475569;margin:0 0 8px;">전략 설명</h3>
      <table class="c-line" style="width:100%;border-collapse:collapse;font-size:13px;border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;">
        <tbody>{type_desc_rows}</tbody>
      </table>
    </div>

    <p class="c-muted" style="margin-top:20px;font-size:12px;color:#94a3b8;">
      * type3(적립식) 신호는 요약에서 제외됩니다.<br>
      * 상세 내용은 대시보드에서 확인하세요.
    </p>
  </td></tr>

  <!-- Footer -->
  <tr><td class="c-footer" style="background:#f1f5f9;padding:14px 28px;border-top:1px solid #e2e8f0;">
    <p class="c-muted" style="margin:0;font-size:11px;color:#94a3b8;">
      Candle 자동 발송 · {today_str} · 문의: cheoljoo@gmail.com
    </p>
  </td></tr>

</table>
</td></tr>
</table>
</body></html>"""

    return html


# ── 첨부 파일 ────────────────────────────────────────────────────────────────
_SECRET_KEYS = ("GMAIL_APP_PASSWORD", "KRX_PW", "KRX_ID", "SUDO_PASSWD")


def redact(data: bytes) -> bytes:
    """.env 비밀값이 들어 있으면 가린다."""
    for key in _SECRET_KEYS:
        value = os.environ.get(key, "")
        if len(value) >= 4:
            data = data.replace(value.encode("utf-8"), b"***")
    return data


def _read_attachment(path: str) -> bytes:
    """첨부할 파일 내용 (비밀값 가림)."""
    return redact(Path(path).read_bytes())


def _run_logs(market: str) -> list[str]:
    """이번 실행의 로그 파일 목록.

    candle.sh 로 실행하면 candle-v2-{market}.log 하나에 전체(stderr 포함)가 담긴다.
    make 를 직접 실행해 그 파일이 단계별 로그보다 오래됐으면 단계별 로그를 첨부한다.
    """
    root = Path(__file__).parent
    names = ["v2-fetch", "v2-analyze", "v2-backtest", "v2-market-signals"]
    steps = [root / f"{n}-{market}.log" for n in names]
    steps += [root / "v2-simulate.log", root / "v2-dashboard.log"]
    if market == "kr":
        steps.insert(0, root / "v2-gmail-etf.log")
    steps = [p for p in steps if p.exists()]
    full = root / f"candle-v2-{market}.log"
    if full.exists() and all(full.stat().st_mtime >= p.stat().st_mtime for p in steps):
        return [str(full)]
    return [str(p) for p in steps]


# ── 단계별 진행 내용 ──────────────────────────────────────────────────────────
_TIMESTAMP = re.compile(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d{3}")
_LABELS = {
    "fetched": "받음", "analyzed": "분석", "skipped": "건너뜀", "failed": "실패",
    "processed": "처리", "added": "추가", "rule": "규칙 판단", "ai": "AI 판단",
    "manual": "수동", "settled_today": "오늘 체결", "decisions": "결정",
    "pages": "페이지", "inflections": "변곡점",
}


def _progress_steps(market: str) -> list[tuple[str, str]]:
    """(단계 이름, 로그 파일명) — Makefile 의 v2-all-{market} 순서."""
    steps = [("ETF 등록 메일 확인", "v2-gmail-etf.log")] if market == "kr" else []
    return steps + [
        ("시세 받기", f"v2-fetch-{market}.log"),
        ("지표 분석", f"v2-analyze-{market}.log"),
        ("백테스트", f"v2-backtest-{market}.log"),
        ("모의투자", "v2-simulate.log"),
        ("시장 시그널", f"v2-market-signals-{market}.log"),
        ("대시보드", "v2-dashboard.log"),
    ]


def _summarize_step(text: str) -> str:
    """단계 로그에서 결과 한 줄을 뽑는다."""
    for line in reversed(text.splitlines()):
        if line.startswith("[backtest-all] 전체 완료"):
            return line.removeprefix("[backtest-all] ").split(": [")[0]
        m = re.match(r"^(?:[\w-]+ result|gmail-etf|dashboard): (\{.*\})\s*$", line)
        if m:
            try:
                data = ast.literal_eval(m.group(1))
            except (ValueError, SyntaxError):
                return m.group(1)[:200]
            parts = [f"{_LABELS[k]} {v}" for k, v in data.items() if k in _LABELS]
            if data.get("failed_tickers"):
                parts.append("실패 종목 " + ", ".join(map(str, data["failed_tickers"])))
            return " · ".join(parts)
        m = re.match(r"^market-signals(?:-us)?: (.*)$", line)
        if m:
            # 켜진 시그널이 있으면 그 설명 줄도 함께
            alerts = [s.strip() for s in text.splitlines() if s.strip().startswith("[⚠")]
            return " / ".join([m.group(1), *alerts])
    return "결과 줄 없음 — 첨부 로그 확인"


def _collect_progress(market: str, root: Path | None = None) -> list[dict]:
    """단계별 완료 시각, 소요 시간, 결과, 경고/오류 수."""
    root = root or Path(__file__).parent
    rows: list[dict] = []
    previous: datetime | None = None
    for label, name in _progress_steps(market):
        path = root / name
        done = datetime.fromtimestamp(path.stat().st_mtime) if path.exists() else None
        if done is None or done.date() != date.today():
            rows.append({"step": label, "done": "-", "took": "-",
                         "result": "오늘 실행 기록 없음", "warn": 0, "error": 0})
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        start = previous
        if start is None:
            found = _TIMESTAMP.search(text)
            start = datetime.strptime(found.group(1), "%Y-%m-%d %H:%M:%S") if found else None
        seconds = int((done - start).total_seconds()) if start else -1
        took = f"{seconds // 60}분 {seconds % 60}초" if 0 <= seconds < 3 * 3600 else "-"
        previous = done
        rows.append({"step": label, "done": f"{done:%H:%M}", "took": took,
                     "result": _summarize_step(text),
                     "warn": text.count("[WARNING]"), "error": text.count("[ERROR]")})
    return rows


def _counts(row: dict) -> str:
    parts = [f"{name} {row[key]}" for key, name in (("warn", "경고"), ("error", "오류")) if row[key]]
    return f" ({', '.join(parts)})" if parts else ""


def _alias_todo() -> str:
    """hub 의 별칭 목록에 사람이 볼 것이 있으면 한 줄. 없거나 hub 를 못 읽으면 빈 문자열."""
    try:
        from candle.storage import hub as hub_store

        hub_store.module()
        from market_data_hub import aliases

        found = aliases.todo_for(hub_store.hub().path)
    except Exception as e:
        print(f"  [WARNING] 별칭 확인 목록을 읽지 못함: {type(e).__name__}: {e}")
        return ""
    names = {"proposal": "제안", "unknown": "없던 이름", "candidate": "같아 보이는 자료", "rejected": "묶이지 않은 항목"}
    parts = [f"{names[key]} {len(lines)}" for key, lines in found.items() if lines]
    if not parts:
        return ""
    return f"별칭 확인 필요: {', '.join(parts)} — ~/market-data-hub 에서 python3 -m market_data_hub aliases"


def _rate_note(markets: list[str]) -> str:
    """이번 실행의 수집 로그에 Yahoo 속도 제한 기록이 있으면 한 줄."""
    found: list[str] = []
    for market in markets:
        path = Path(__file__).parent / f"v2-fetch-{market}.log"
        if path.exists() and datetime.fromtimestamp(path.stat().st_mtime).date() == date.today():
            found += [x for x in path.read_text(encoding="utf-8", errors="replace").splitlines()
                      if x.startswith("[속도제한]")]
    if not found:
        return ""
    stopped = [x for x in found if "포기" in x or "생략" in x]
    last = (stopped or found)[-1].removeprefix("[속도제한] ")
    return f"Yahoo 속도 제한 {len(found)}건 ({'수집 중단 있음' if stopped else '늦춰서 계속'}) — {last}"


def _environment() -> tuple[str, str]:
    """(텍스트, HTML) — 리포트 메일 끝에 붙이는 실행 환경. IP·계정이 들어 있어 owner 에게만 붙인다."""
    from candle import sysinfo
    hub = Path.home() / "market-data-hub"
    try:
        items = sysinfo.collect([("git (소스)", Path(__file__).resolve().parent), ("git (market-data-hub)", hub)])
    except Exception as e:                       # 정보를 못 얻어도 리포트는 보낸다
        return f"\n실행 환경: 확인 못함 ({type(e).__name__})", ""
    cell = "padding:4px 8px;vertical-align:top;border-bottom:1px solid #e2e8f0;"
    html_part = (
        '<div style="margin-top:24px;"><h3 class="c-muted" style="font-size:14px;font-weight:600;color:#475569;margin:0 0 8px;">실행 환경</h3>'
        f'<table style="width:100%;border-collapse:collapse;font-size:13px;">{sysinfo.as_html_table(items, cell)}</table></div>')
    return "\n" + "─" * 50 + "\n" + sysinfo.as_text(items), html_part


def _progress_text(markets: list[str]) -> str:
    lines: list[str] = []
    for market in markets:
        lines.append(f"⚙ 단계별 진행 ({market.upper()})")
        for i, row in enumerate(_collect_progress(market), 1):
            lines.append(f"  {i}. {row['step']} — {row['done']} 완료, {row['took']}")
            lines.append(f"      {row['result']}{_counts(row)}")
        lines.append("")
    for note in (_rate_note(markets), _alias_todo()):
        if note:
            lines += [f"📝 {note}", ""]
    return "\n".join(lines)


def _progress_html(markets: list[str]) -> str:
    cell = "padding:6px 10px;vertical-align:top;"
    out: list[str] = []
    for market in markets:
        rows = "".join(
            f'<tr class="c-line" style="border-bottom:1px solid #f1f5f9;">'
            f'<td class="c-text" style="{cell}white-space:nowrap;">{i}. {row["step"]}</td>'
            f'<td class="c-muted" style="{cell}white-space:nowrap;color:#475569;">'
            f'{row["done"]}<br>{row["took"]}</td>'
            f'<td class="c-muted" style="{cell}color:#475569;">'
            f'{html_lib.escape(row["result"] + _counts(row))}</td></tr>'
            for i, row in enumerate(_collect_progress(market), 1)
        )
        out.append(
            f'<div style="margin-bottom:24px;">'
            f'<h2 class="c-text" style="font-size:16px;font-weight:700;margin:0 0 8px;">'
            f'⚙ 단계별 진행 ({market.upper()})</h2>'
            f'<table class="c-line" style="width:100%;border-collapse:collapse;font-size:12px;'
            f'border:1px solid #e2e8f0;"><tbody>{rows}</tbody></table></div>'
        )
    for note in (_rate_note(markets), _alias_todo()):
        if note:
            out.append(f'<p class="c-muted" style="font-size:12px;color:#475569;">📝 {html_lib.escape(note)}</p>')
    return "".join(out)


# ── 메일 발송 ─────────────────────────────────────────────────────────────────
def _build_message(
    sender_email: str,
    to_email: str,
    subject: str,
    body: str,
    attachment_paths: list[str],
    html_body: str | None,
) -> MIMEMultipart:
    """html_body 가 있으면 multipart/alternative 로 구성."""
    msg = MIMEMultipart("mixed")
    msg["From"] = sender_email
    msg["To"] = to_email
    msg["Subject"] = subject

    if html_body:
        alt = MIMEMultipart("alternative")
        alt.attach(MIMEText(body, "plain", "utf-8"))
        alt.attach(MIMEText(html_body, "html", "utf-8"))
        msg.attach(alt)
    else:
        msg.attach(MIMEText(body, "plain", "utf-8"))

    for path in attachment_paths:
        if not os.path.exists(path):
            continue
        part = MIMEBase("text", "plain", charset="utf-8")
        part.set_payload(_read_attachment(path))
        encoders.encode_base64(part)
        part.add_header("Content-Disposition", "attachment",
                        filename=("utf-8", "", os.path.basename(path)))
        msg.attach(part)
    return msg


def _send_one(
    sender_email: str,
    sender_password: str,
    to_email: str,
    subject: str,
    body: str,
    attachment_paths: list[str],
    html_body: str | None = None,
) -> bool:
    """Gmail SMTP 로 수신자 1인에게 발송."""
    try:
        msg = _build_message(sender_email, to_email, subject, body, attachment_paths, html_body)
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as server:
            server.login(sender_email, sender_password)
            server.send_message(msg)
        return True
    except Exception as e:
        print(f"  [ERROR] {to_email} 발송 실패: {e}")
        return False


def _send_relay(
    relay: dict,
    to_list: list[str],
    subject: str,
    body: str,
    attachment_paths: list[str],
    html_body: str | None = None,
) -> None:
    """사내 SMTP 릴레이(인증 없음, sage-wiki mail_util 방식)로 발송. 실패해도 계속 진행."""
    for to_email in to_list:
        try:
            msg = _build_message(relay["sender"], to_email, subject, body,
                                 attachment_paths, html_body)
            with smtplib.SMTP(relay["host"], int(relay.get("port", 25)), timeout=60) as server:
                server.send_message(msg)
            print(f"[relay]  → {to_email} ... OK")
        except Exception as e:
            print(f"[relay]  [ERROR] {to_email} 발송 실패: {e}")


# ── main ──────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(
        description="Candle 투자 리포트 메일 발송 (config/recipients.yml 기반 개별 To: 발송)"
    )
    parser.add_argument("--sendmail", default='YES',
                        help="메일 발송 활성화 값 (빈값/미지정이면 즉시 종료). 예: YES     default:보냄")
    parser.add_argument("--subject",  default="[candle] 투자 리포트", help="메일 제목")
    parser.add_argument("--body-file", default=None, help="본문 파일 경로 (--decisions-json 없을 때 사용)")
    parser.add_argument("--attach-file", action="append", default=[], help="첨부 파일 경로 (여러 번 지정 가능)")
    parser.add_argument("--attach-logs", action="append", default=[], choices=["kr", "us"],
                        help="해당 시장 실행 로그 첨부 (owner 에게만)")
    parser.add_argument("--relay", action="store_true",
                        help="사내 SMTP 릴레이로도 발송 (config/recipients.yml 의 relay)")
    parser.add_argument("--decisions-json", default=None,
                        help="decisions.json 경로 — 의사결정 요약 본문 자동 생성")
    parser.add_argument("--dashboard-url", default=None,
                        help="대시보드 URL 덮어쓰기 (기본: config/recipients.yml 값)")
    parser.add_argument("--only-me", action="store_true",
                        help="owner 에게만 발송 (수신자 목록 무시)")
    args = parser.parse_args()

    # --sendmail 이 빈값이거나 미지정이면 발송하지 않고 즉시 종료
    if (not args.sendmail) or (args.sendmail.strip() != 'YES'):
        print("[mail] SENDMAIL 값 없음 — 메일 발송 건너뜀")
        return

    # 안전장치: .env 의 MAIL_ONLY_ME=1 이면 --only-me 가 없어도 owner 에게만 발송
    load_env()
    if os.environ.get("MAIL_ONLY_ME", "").strip() == "1" and not args.only_me:
        print("[mail] MAIL_ONLY_ME=1 → owner 에게만 발송 (.env)")
        args.only_me = True

    cfg = _load_recipients()
    owner       = cfg.get("owner", "cheoljoo@gmail.com")
    recipients  = cfg.get("recipients", [])
    dashboard_url = args.dashboard_url or cfg.get("dashboard_url", "")

    sender_email, sender_password = get_gmail_credentials()  # .env

    # ── 본문 결정 ──────────────────────────────────────────────────────────
    html_body: str | None = None
    if args.decisions_json:
        body = _build_body_from_decisions(args.decisions_json, dashboard_url)
        html_body = _build_html_body_from_decisions(args.decisions_json, dashboard_url)
        if args.attach_logs:  # 시장별 리포트에는 단계별 진행 내용을 앞에 넣는다
            divider = "─" * 50
            body = body.replace(divider, f"{divider}\n{_progress_text(args.attach_logs)}\n{divider}", 1)
            html_body = html_body.replace("<!--progress-->", _progress_html(args.attach_logs))
    elif args.body_file and os.path.exists(args.body_file):
        with open(args.body_file, encoding="utf-8") as f:
            body = f.read().strip()
    else:
        body = f"(본문 없음)\n\n대시보드: {dashboard_url}"

    # ── 수신자 목록 결정 ───────────────────────────────────────────────────
    if args.only_me:
        to_list = [owner]
        print(f"[mail] --only-me: {owner} 에게만 발송")
    else:
        raw_list = [owner] + [r["email"] for r in recipients if r.get("email")]
        seen = set()
        to_list = [e for e in raw_list if not (e in seen or seen.add(e))]
        removed = len(raw_list) - len(to_list)
        if removed:
            print(f"[mail] 중복 수신자 {removed}명 제거됨")
        print(f"[mail] 수신자 {len(to_list)}명: {owner} + {len(recipients)}명 (중복 제거 후)")

    # ── 개별 발송 ──────────────────────────────────────────────────────────
    # 첨부(로그)는 owner 에게만 보낸다. 다른 수신자에게는 본문만.
    attachments = list(args.attach_file)
    for market in args.attach_logs:
        attachments += [p for p in _run_logs(market) if p not in attachments]
    if attachments:
        print(f"[mail] 첨부(owner 만): {', '.join(os.path.basename(p) for p in attachments)}")

    # 실행 환경(IP·계정 등)도 owner 에게만 붙인다
    env_text, env_html = _environment() if args.decisions_json else ("", "")
    owner_body = body + env_text
    owner_html = html_body.replace("<!-- Footer -->", f'<tr><td style="padding:0 28px 18px;">{env_html}</td></tr>\n  <!-- Footer -->', 1) if html_body and env_html else html_body

    ok = fail = 0
    delivered: set[str] = set()
    for to_email in to_list:
        print(f"[mail]   → {to_email} ...", end=" ", flush=True)
        is_owner = to_email == owner
        if _send_one(sender_email, sender_password, to_email, args.subject, owner_body if is_owner else body,
                     attachments if is_owner else [], owner_html if is_owner else html_body):
            print("OK")
            ok += 1
            delivered.add(to_email)
        else:
            fail += 1

    print(f"[mail] 완료 — 성공 {ok} / 실패 {fail}")

    # ── 사내 릴레이 발송 ───────────────────────────────────────────────────
    relay = cfg.get("relay") or {}
    if args.relay and relay.get("host"):
        relay_to = [owner] if args.only_me else relay.get("recipients") or [owner]
        # 같은 사람에게 두 통이 가지 않도록, Gmail 로 못 보낸 주소에만 릴레이 발송
        pending = [r for r in relay_to if r not in delivered]
        if pending:
            only_owner = all(r == owner for r in pending)      # 환경 정보는 owner 에게만
            _send_relay(relay, pending, args.subject, owner_body if only_owner else body, attachments,
                        owner_html if only_owner else html_body)
        else:
            print("[relay] Gmail 로 이미 발송 → 생략 (중복 방지)")


if __name__ == "__main__":
    main()

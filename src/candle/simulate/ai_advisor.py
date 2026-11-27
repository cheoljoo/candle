"""AI advisor — `claude -p` (Claude Code CLI, 구독 로그인 사용; API 키 불필요).

매일 universe의 종목들에 대해 buy/sell/hold 의견을 받아 decisions 형태로 반환.
claude CLI 가 PATH 에 없으면 전체 호출 skip.
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
import uuid
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from .. import config
from ..storage import csv_io, paths

log = logging.getLogger(__name__)

MODEL_ID = "claude-opus-4-7"
CLAUDE_BIN = "claude"
TIMEOUT_SEC = 300
MAX_BUDGET_USD = 0.5  # 종목 1건당 상한 (정상 호출은 ~$0.01)

SYSTEM_PROMPT = """You are a disciplined swing-trading analyst.
Based ONLY on the provided indicators (last 60 trading days, fundamentals, rule signals),
output ONE JSON object matching this schema:

{
  "ticker": str,
  "action": "buy" | "sell" | "hold",
  "confidence": 0.0 to 1.0,
  "reasons_buy": [str, str, ...],
  "reasons_sell": [str, str, ...],
  "key_signals": {
    "ma10m_updown": "+" | "-" | null,
    "inflection": "-→+" | "+→-" | null,
    "rank_in_group": int | null
  },
  "risks": [str, ...]
}

Always include reasons_buy AND reasons_sell (case for and against).
Do not invent data. Output only the JSON, no preamble.
"""



_SCHEMA = {
    "type": "object",
    "properties": {
        "ticker": {"type": "string"},
        "action": {"type": "string", "enum": ["buy", "sell", "hold"]},
        "confidence": {"type": "number"},
        "reasons_buy": {"type": "array", "items": {"type": "string"}},
        "reasons_sell": {"type": "array", "items": {"type": "string"}},
        "key_signals": {
            "type": "object",
            "properties": {
                "ma10m_updown": {"type": ["string", "null"]},
                "inflection": {"type": ["string", "null"]},
                "rank_in_group": {"type": ["integer", "null"]},
            },
            "required": ["ma10m_updown", "inflection", "rank_in_group"],
            "additionalProperties": False,
        },
        "risks": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["ticker", "action", "confidence",
                 "reasons_buy", "reasons_sell", "key_signals", "risks"],
    "additionalProperties": False,
}

def _have_claude_cli() -> bool:
    return shutil.which(CLAUDE_BIN) is not None


def run_for_universe(cfg: config.Config, inst: pd.DataFrame, on_date: date) -> list[dict]:
    """instruments DataFrame을 받아 ticker별로 Claude에 질의 → decisions list 반환.

    실패/키 없음/데이터 부족 시 빈 list. 사용량 제한이 우려되므로 한 번에 ticker 수를 limit.
    """
    if inst.empty:
        return []
    if not _have_claude_cli():
        log.info("claude CLI 없음 → AI advisor skip")
        return []

    cache_dir = cfg.output_dir / "ai_cache" / on_date.isoformat()
    cache_dir.mkdir(parents=True, exist_ok=True)

    # 비용 통제: 한 day 호출 상한 (config.runtime.ai.daily_limit 가능, 미설정 시 default 50)
    daily_limit = int(cfg.runtime.get("ai", {}).get("daily_limit", 50))
    out: list[dict] = []
    called = 0

    for _, row in inst.iterrows():
        if called >= daily_limit:
            log.info(f"AI daily_limit={daily_limit} 도달, 나머지 skip")
            break
        ticker = str(row["ticker"])
        mkt = str(row["market"])
        daily = csv_io.read(paths.daily_csv(cfg.data_dir, mkt, ticker))
        if daily.empty:
            continue

        recent = _last_n_rows(daily, on_date, n=60)
        if recent.empty:
            continue

        try:
            payload = _ask_claude(row, recent, on_date)
        except Exception as e:
            log.warning(f"AI advisor {ticker} 실패: {e}")
            continue
        if not payload:
            continue

        # cache 저장
        raw_path = cache_dir / f"{ticker}.json"
        raw_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        out.append({
            "decision_id": str(uuid.uuid4())[:8],
            "date": on_date.isoformat(),
            "ticker": ticker,
            "source": "ai",
            "action": payload.get("action", "hold"),
            "qty": None,
            "price": float(pd.to_numeric(recent["close"].iloc[-1], errors="coerce") or 0.0) or None,
            "reason": _summarize_reasons(payload),
            "raw_json_path": str(raw_path.relative_to(cfg.repo_root)),
        })
        called += 1

    log.info(f"AI advisor: {len(out)} decisions ({called} API calls)")
    return out


def _last_n_rows(daily: pd.DataFrame, on_date: date, n: int = 60) -> pd.DataFrame:
    df = daily.copy()
    df = df[df["date"] <= on_date.isoformat()].sort_values("date")
    return df.tail(n).reset_index(drop=True)


def _summarize_reasons(payload: dict) -> str:
    rb = payload.get("reasons_buy") or []
    rs = payload.get("reasons_sell") or []
    parts = []
    if rb:
        parts.append("매수: " + "; ".join(rb[:2]))
    if rs:
        parts.append("매도: " + "; ".join(rs[:2]))
    return " | ".join(parts) or "(no reason)"


def _ask_claude(instrument_row: pd.Series, recent: pd.DataFrame, on_date: date) -> dict | None:
    """ticker 한 종목에 대해 `claude -p` 로 질의. JSON 객체 반환."""
    ticker = str(instrument_row["ticker"])
    name = str(instrument_row.get("name", ""))
    group = str(instrument_row.get("group_name", ""))
    currency = str(instrument_row.get("currency", ""))

    series_rows = recent[[
        "date", "open", "high", "low", "close", "volume",
        "ma10d", "ma50d", "ma10m", "ma10m_updown", "inflection",
        "rank_in_group", "per", "pbr",
    ]].fillna("").to_dict(orient="records")

    cur = recent.iloc[-1]
    rule_today = {
        "ma10m_updown": (None if pd.isna(cur.get("ma10m_updown")) else str(cur.get("ma10m_updown"))),
        "inflection": (None if pd.isna(cur.get("inflection")) else str(cur.get("inflection"))),
        "rank_in_group": (None if pd.isna(cur.get("rank_in_group")) else int(cur.get("rank_in_group"))),
        "close": float(pd.to_numeric(cur.get("close"), errors="coerce") or 0.0),
    }

    prompt = (
        f"Ticker: {ticker} ({name})\n"
        f"Group: {group}, Currency: {currency}\n"
        f"Last 60 trading days (date, open, high, low, close, volume, ma10d, ma50d, ma10m, "
        f"ma10m_updown, inflection, rank_in_group, per, pbr):\n"
        f"{json.dumps(series_rows, ensure_ascii=False)}\n\n"
        f"Today is {on_date.isoformat()}. Today's snapshot: {json.dumps(rule_today)}.\n"
        "Decide: buy / sell / hold for tomorrow's open. Output JSON only."
    )
    cmd = [
        CLAUDE_BIN, "-p",
        "--model", MODEL_ID,
        "--system-prompt", SYSTEM_PROMPT,
        "--tools", "",
        "--no-session-persistence",
        "--disable-slash-commands",       # 스킬/명령 로드 차단 (토큰·비용 절감)
        "--strict-mcp-config",            # MCP 서버 로드 차단
        "--setting-sources", "user",      # project 설정(CLAUDE.md 등) 차단. "" 로 막으면 인증/네트워크 설정까지 빠져 403 발생
        "--max-budget-usd", str(MAX_BUDGET_USD),
        "--output-format", "json",
        "--json-schema", json.dumps(_SCHEMA),
    ]
    proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=TIMEOUT_SEC)
    if proc.returncode != 0:
        log.warning(f"AI {ticker}: claude -p 실패 rc={proc.returncode}: {proc.stderr.strip()[:200]}")
        return None
    try:
        envelope = json.loads(proc.stdout)
        payload = envelope.get("structured_output")
        if payload is None:
            payload = json.loads(envelope.get("result", ""))
    except (json.JSONDecodeError, TypeError):
        log.warning(f"AI {ticker}: JSON decode 실패")
        return None
    if not isinstance(payload, dict):
        return None
    payload["_usage"] = envelope.get("usage", {})
    return payload

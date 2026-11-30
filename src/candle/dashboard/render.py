"""Static dashboard renderer — Jinja2 → dashboard_site/index.html."""
from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime
from pathlib import Path

import pandas as pd
from jinja2 import Environment, FileSystemLoader, select_autoescape

from .. import config
from ..io_report import announce, tprint
from ..storage import csv_io, paths
from ..storage import daily as daily_store, market as market_store
from ..storage import hub as hub_store
from ..simulate import engine

log = logging.getLogger(__name__)


def render(cfg: config.Config, on_date: date,
           out_dir: Path | None = None, debug: bool = False) -> dict:
    out_dir = out_dir or (cfg.repo_root / "dashboard_site")
    rel_out = out_dir.relative_to(cfg.repo_root) if out_dir.is_absolute() else out_dir
    announce(
        f"dashboard --today {on_date.isoformat()}",
        inputs=[
            ("output/compare/strategy_summary.csv",
             "전략별 KPI 표 (총자산/수익률/매수·매도)"),
            ("output/simulate/decisions.csv",
             "오늘의 의사결정 (rule/ai/manual 3 그룹 탭)"),
            ("data/instruments.csv + data/daily/{KR|US}/{ticker}.csv",
             "오늘 변곡점 발생 종목 lookup (Action Required 섹션)"),
            ("src/candle/dashboard/templates/index.html",
             "Jinja2 템플릿 (Tailwind + Alpine.js)"),
        ],
        outputs=[
            (f"{rel_out}/index.html",
             "정적 dashboard — 전략 KPI / 오늘 결정 (rule/ai/manual) / 변곡점 발생 종목"),
            (f"{rel_out}/data/compare.json",
             "compare strategy_summary 의 JSON 사본 (외부 도구 연동용)"),
            (f"{rel_out}/data/decisions.json",
             "오늘 의사결정 JSON 사본 — ticker,source,action,qty,price,reason,tab"),
            (f"{rel_out}/data/inflections.json",
             "오늘 변곡점 발생 종목 JSON — ticker,group,inflection,close,ma10m,per,pbr,rank"),
        ],
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    _t_total = time.perf_counter()

    # ── 데이터 수집 ────────────────────────────────────────────────────────
    tprint("[dashboard] compare 결과 로딩...", flush=True)
    t0 = time.perf_counter()
    compare_all = _load_compare_all(cfg)
    compare_period_list = list(compare_all.keys())
    tprint(f"[dashboard] compare 완료 — {len(compare_period_list)}개 period ({time.perf_counter()-t0:.1f}s)", flush=True)

    tprint("[dashboard] compare top-10% 종목 계산...", flush=True)
    t0 = time.perf_counter()
    compare_top10 = _load_compare_top10(cfg)
    tprint(f"[dashboard] compare top-10% 완료 ({time.perf_counter()-t0:.1f}s)", flush=True)

    _first_rows = next(iter(compare_all.values()), []) if compare_all else []
    best_strategy = (
        max(_first_rows, key=lambda r: r["수익률"])["strategy"]
        if _first_rows else None
    )

    tprint(f"[dashboard] 의사결정 로딩 (on_date={on_date.isoformat()})...", flush=True)
    t0 = time.perf_counter()
    rank_map = _load_rank_snapshot(cfg)
    decisions, counts, type_counts, actual_date = _load_decisions(cfg, on_date, rank_map=rank_map)
    tprint(f"[dashboard] 의사결정 완료 — {len(decisions)}건 ({time.perf_counter()-t0:.1f}s)", flush=True)

    tprint(f"[dashboard] 변곡점 lookup (on_date={on_date.isoformat()})...", flush=True)
    t0 = time.perf_counter()
    inflections, inflection_dates = _load_inflections(cfg, on_date, debug=debug)
    tprint(f"[dashboard] 변곡점 완료 — {len(inflections)}종목 ({time.perf_counter()-t0:.1f}s) [KR={inflection_dates.get('KR')} US={inflection_dates.get('US')}]", flush=True)

    inst = csv_io.read(paths.instruments_csv(cfg.data_dir))

    # ticker → 종목명 매핑 (index.html inflection 테이블에서 사용)
    name_map: dict[str, str] = {}
    if not inst.empty:
        for _, r in inst.iterrows():
            name_map[str(r["ticker"])] = str(r["name"])

    tprint(f"[dashboard] 기간별 ticker 수익률 테이블 구성 ({len(inst)}개 ticker)...", flush=True)
    t0 = time.perf_counter()
    period_table, bt_periods = _build_period_table(cfg)
    tprint(f"[dashboard] 수익률 테이블 완료 — {len(period_table)}개 ticker × {len(bt_periods)}기간 ({time.perf_counter()-t0:.1f}s)", flush=True)

    # 외국인/기관 최근 5일 스냅샷 (KOSPI200)
    tprint("[dashboard] 외국인/기관 스냅샷 로딩...", flush=True)
    t0 = time.perf_counter()
    foreign_snapshot = _load_foreign_snapshot(cfg)
    tprint(f"[dashboard] 외국인/기관 완료 — {len(foreign_snapshot)}개 종목 ({time.perf_counter()-t0:.1f}s)", flush=True)

    # ticker → period_table row (index.html inflection 테이블 기간수익률 조회용)
    period_table_by_ticker: dict[str, dict] = {r["ticker"]: r for r in period_table}

    # 그룹별 분리
    groups = ["KOSPI200", "SP500", "ETF_KR", "ETF_US"]
    period_table_by_group: dict[str, list[dict]] = {
        g: [r for r in period_table if r["group_name"] == g] for g in groups
    }

    # 데이터 부족 종목 감지
    # MA10M 계산에 최소 200행 필요 → 그 미만이면 "신규 상장 추정"으로 분류
    MA10M_MIN_ROWS = 200
    tickers_in_table: set[str] = {r["ticker"] for r in period_table}

    # instruments 1회 순회 → ticker별 CSV 행 수 수집 + 신규상장(미포함) 리스트 구축
    ticker_rc: dict[str, int] = {}
    new_listings_by_group: dict[str, list[dict]] = {g: [] for g in groups}
    if not inst.empty:
        for _, r in inst.iterrows():
            tk = str(r["ticker"])
            grp = str(r.get("group_name", ""))
            market = str(r.get("market", "KR"))
            csv_path = paths.daily_csv(cfg.data_dir, market, tk)
            rc = 0
            try:
                rc = daily_store.count(csv_path)
            except Exception:
                pass
            ticker_rc[tk] = rc
            if tk not in tickers_in_table and grp in groups:
                new_listings_by_group[grp].append({
                    "ticker": tk,
                    "name": str(r.get("name", tk)),
                    "row_count": rc,
                    "needed": MA10M_MIN_ROWS,
                })

    # period_table 행에 data_lacking / row_count 필드 추가 (템플릿 뱃지 표시용)
    for pt_row in period_table:
        rc = ticker_rc.get(pt_row["ticker"], MA10M_MIN_ROWS)
        pt_row["data_lacking"] = rc < MA10M_MIN_ROWS
        pt_row["row_count"] = rc

    # ── 종목별 거래 JSON 미리 생성 (group_returns 링크 표시 여부 판단용) ────
    tprint("[dashboard] 종목별 거래 JSON 사전 생성 중...", flush=True)
    t0 = time.perf_counter()
    _generate_trade_jsons(cfg, out_dir)
    _trades_dir = out_dir / "data" / "trades"
    tickers_with_trades: set[str] = {p.stem for p in _trades_dir.glob("*.json")} if _trades_dir.exists() else set()
    tprint(f"[dashboard] 거래 JSON 완료 — {len(tickers_with_trades)}개 종목 ({time.perf_counter()-t0:.1f}s)", flush=True)

    # ── 시장 시그널 KR (프로그램 비차익 + 금융투자) ───────────────────────
    tprint("[dashboard] 시장 시그널 KR 로딩...", flush=True)
    t0 = time.perf_counter()
    market_signal_ctx = _load_market_signals(cfg, on_date)
    tprint(f"[dashboard] 시장 시그널 KR 완료 ({time.perf_counter()-t0:.1f}s)", flush=True)

    # ── 시장 시그널 US (VIX + 미국채 수익률) ─────────────────────────────
    tprint("[dashboard] 시장 시그널 US 로딩...", flush=True)
    t0 = time.perf_counter()
    market_signal_us_ctx = _load_market_signals_us(cfg, on_date)
    tprint(f"[dashboard] 시장 시그널 US 완료 ({time.perf_counter()-t0:.1f}s)", flush=True)

    # ── 템플릿 렌더 ────────────────────────────────────────────────────────
    DOW_KR = ["월", "화", "수", "목", "금", "토", "일"]

    def _dow_fmt(date_str: object) -> str:
        """YYYY-MM-DD → YYYY-MM-DD (요일) 형태로 변환."""
        try:
            from datetime import date as _date
            d = _date.fromisoformat(str(date_str))
            return f"{date_str} ({DOW_KR[d.weekday()]})"
        except Exception:
            return str(date_str)

    def _uk_fmt(value: object) -> str:
        """억 단위 숫자를 '3조 3664억' 형태로 변환."""
        try:
            v = int(value)
        except (TypeError, ValueError):
            return str(value)
        neg = v < 0
        av = abs(v)
        if av >= 10_000:
            jo = av // 10_000
            uk = av % 10_000
            result = f"{jo:,}조 {uk:,}억" if uk else f"{jo:,}조"
        else:
            result = f"{av:,}억"
        return f"-{result}" if neg else result

    env = Environment(
        loader=FileSystemLoader(str(Path(__file__).parent / "templates")),
        autoescape=select_autoescape(["html"]),
    )
    env.filters["uk_fmt"] = _uk_fmt
    env.filters["dow_fmt"] = _dow_fmt

    # 전략 type 이름 설명 — config/strategies.yml 의 short_desc / description 필드 기반으로 동적 생성.
    # 새 type 추가 시: strategies.yml 에 short_desc + description 만 추가하면 자동 반영됨.
    type_descriptions: dict[str, tuple[str, str]] = {}
    for tname in cfg.ALL_TYPES:
        s = cfg.strategies.get(tname, {})
        short = str(s.get("short_desc") or tname)
        detail = str(s.get("description") or "")
        type_descriptions[tname] = (short, detail)

    common_ctx = dict(
        as_of=actual_date,
        generated_at=datetime.now().isoformat(timespec="seconds"),
        owner_name="이철주",
        owner_email=cfg.recipients.get("owner", ""),
        kpi={
            "tickers": (0 if inst.empty else len(inst)),
            "decisions_today": len(decisions),
            "best_strategy": best_strategy,
        },
        compare_all=compare_all,
        compare_period_list=compare_period_list,
        compare_top10=compare_top10,
        decisions=decisions,
        counts=counts,
        type_counts=type_counts,
        inflections=inflections,
        inflection_dates=inflection_dates,
        period_table=period_table,
        periods=bt_periods,
        type_descriptions=type_descriptions,
        name_map=name_map,
        period_table_by_ticker=period_table_by_ticker,
        market_signals=market_signal_ctx,
        enabled_types=cfg.enabled_types,
        disabled_types=cfg.disabled_types,
        market_signals_us=market_signal_us_ctx,
        foreign_snapshot=foreign_snapshot,
        tickers_with_trades=tickers_with_trades,
        periods_config=cfg.backtest_periods,
    )

    # index.html
    tprint("[dashboard] index.html 렌더...", flush=True)
    t0 = time.perf_counter()
    tpl = env.get_template("index.html")
    (out_dir / "index.html").write_text(tpl.render(**common_ctx), encoding="utf-8")
    tprint(f"[dashboard] index.html 완료 ({time.perf_counter()-t0:.1f}s)", flush=True)

    # 그룹별 수익률 페이지
    group_tpl = env.get_template("group_returns.html")
    group_file_map = {
        "KOSPI200": "kospi200.html",
        "SP500":    "sp500.html",
        "ETF_KR":   "etf_kr.html",
        "ETF_US":   "etf_us.html",
    }
    for g, fname in group_file_map.items():
        n_rows = len(period_table_by_group.get(g, []))
        tprint(f"[dashboard] {fname} 렌더 ({n_rows}종목)...", flush=True)
        t0 = time.perf_counter()
        group_ctx = dict(common_ctx)
        group_ctx["group_name"] = g
        group_ctx["period_table"] = period_table_by_group.get(g, [])
        group_ctx["new_listings"] = new_listings_by_group.get(g, [])
        group_ctx["foreign_snapshot"] = foreign_snapshot
        group_ctx["tickers_with_trades"] = tickers_with_trades
        (out_dir / fname).write_text(group_tpl.render(**group_ctx), encoding="utf-8")
        tprint(f"[dashboard] {fname} 완료 ({time.perf_counter()-t0:.1f}s)", flush=True)

    # compare.html
    tprint("[dashboard] compare.html 렌더...", flush=True)
    t0 = time.perf_counter()
    # compare_top10 → 외부 JSON 파일로 분리 (compare.html/compare_full.html 에서 fetch로 로드)
    top10_path = out_dir / "data" / "compare_top10.json"
    top10_path.parent.mkdir(parents=True, exist_ok=True)
    top10_path.write_text(json.dumps(compare_top10, ensure_ascii=False), encoding="utf-8")
    # common_ctx에서 compare_top10 제거 → 템플릿에 빈 dict 전달 (JS로 동적 렌더링)
    ctx_no_top10 = dict(common_ctx)
    ctx_no_top10["compare_top10"] = {}
    cmp_tpl = env.get_template("compare.html")
    (out_dir / "compare.html").write_text(cmp_tpl.render(**ctx_no_top10), encoding="utf-8")
    tprint(f"[dashboard] compare.html 완료 ({time.perf_counter()-t0:.1f}s)", flush=True)

    # compare_full.html (내림 순위 전체 종목 상세)
    tprint("[dashboard] compare_full.html 렌더...", flush=True)
    t0 = time.perf_counter()
    cmp_full_tpl = env.get_template("compare_full.html")
    (out_dir / "compare_full.html").write_text(cmp_full_tpl.render(**ctx_no_top10), encoding="utf-8")
    tprint(f"[dashboard] compare_full.html 완료 ({time.perf_counter()-t0:.1f}s)", flush=True)

    # decisions.html
    tprint(f"[dashboard] decisions.html 렌더 ({len(decisions)}건)...", flush=True)
    t0 = time.perf_counter()
    dec_tpl = env.get_template("decisions.html")
    (out_dir / "decisions.html").write_text(dec_tpl.render(**common_ctx), encoding="utf-8")
    tprint(f"[dashboard] decisions.html 완료 ({time.perf_counter()-t0:.1f}s)", flush=True)

    # docs.html
    tprint("[dashboard] docs.html 렌더...", flush=True)
    t0 = time.perf_counter()
    docs = _load_docs(cfg)
    docs_tpl = env.get_template("docs.html")
    docs_ctx = dict(common_ctx)
    docs_ctx["docs"] = docs
    (out_dir / "docs.html").write_text(docs_tpl.render(**docs_ctx), encoding="utf-8")
    tprint(f"[dashboard] docs.html 완료 — {len(docs)}개 문서 ({time.perf_counter()-t0:.1f}s)", flush=True)

    # history.html
    tprint("[dashboard] history.html 렌더...", flush=True)
    t0 = time.perf_counter()
    etf_history = _load_etf_history(cfg)
    membership_changes = _load_membership_changes(cfg)
    delisted = _load_delisted(cfg)
    hist_tpl = env.get_template("history.html")
    hist_ctx = dict(common_ctx)
    hist_ctx["history"] = etf_history
    hist_ctx["membership_changes"] = membership_changes
    hist_ctx["delisted"] = delisted
    (out_dir / "history.html").write_text(hist_tpl.render(**hist_ctx), encoding="utf-8")
    tprint(f"[dashboard] history.html 완료 — ETF {len(etf_history)}건 / 변동 {len(membership_changes)}건 / 상폐 {len(delisted)}건 ({time.perf_counter()-t0:.1f}s)", flush=True)

    # optimize.html
    tprint("[dashboard] optimize.html 렌더...", flush=True)
    t0 = time.perf_counter()
    opt_data = _load_optimize_results(cfg)
    opt_tpl = env.get_template("optimize.html")
    opt_ctx = dict(common_ctx)
    opt_ctx["opt_data"] = opt_data
    opt_ctx["opt_groups"] = _OPT_GROUPS
    opt_ctx["opt_labels"] = _OPT_LABELS
    opt_ctx["etf_name_map"] = name_map  # backward compat alias
    opt_ctx["rank_map"] = rank_map
    (out_dir / "optimize.html").write_text(opt_tpl.render(**opt_ctx), encoding="utf-8")
    n_all = len(opt_data.get("all", []))
    tprint(f"[dashboard] optimize.html 완료 — 전체 {n_all}개 조합 ({time.perf_counter()-t0:.1f}s)", flush=True)

    # market_signals.html
    tprint("[dashboard] market_signals.html 렌더...", flush=True)
    t0 = time.perf_counter()
    ms_tpl = env.get_template("market_signals.html")
    (out_dir / "market_signals.html").write_text(ms_tpl.render(**common_ctx), encoding="utf-8")
    tprint(f"[dashboard] market_signals.html 완료 ({time.perf_counter()-t0:.1f}s)", flush=True)

    # ticker_trades.html (정적 셸 — 실제 데이터는 JS fetch로 로딩)
    tprint("[dashboard] ticker_trades.html 렌더...", flush=True)
    t0 = time.perf_counter()
    tt_tpl = env.get_template("ticker_trades.html")
    (out_dir / "ticker_trades.html").write_text(tt_tpl.render(**common_ctx), encoding="utf-8")
    tprint(f"[dashboard] ticker_trades.html 완료 ({time.perf_counter()-t0:.1f}s)", flush=True)

    # stock_analysis.html (KOSPI200 Top 20 + S&P500 Top 50 종목분석)
    tprint("[dashboard] stock_analysis.html 렌더...", flush=True)
    t0 = time.perf_counter()
    stock_analysis = _load_stock_analysis(cfg, period_table, rank_map, tickers_with_trades)
    sa_tpl = env.get_template("stock_analysis.html")
    sa_ctx = dict(common_ctx)
    sa_ctx["stock_analysis"] = stock_analysis
    (out_dir / "stock_analysis.html").write_text(sa_tpl.render(**sa_ctx), encoding="utf-8")
    n_sa = sum(len(v) for v in stock_analysis.values())
    tprint(f"[dashboard] stock_analysis.html 완료 — {n_sa}종목 ({time.perf_counter()-t0:.1f}s)", flush=True)

    # (종목별 거래 JSON은 데이터 준비 단계에서 이미 생성됨)

    # 사이드 JSON
    tprint("[dashboard] JSON 산출물 저장...", flush=True)
    t0 = time.perf_counter()
    data_dir = out_dir / "data"
    data_dir.mkdir(exist_ok=True)
    (data_dir / "decisions.json").write_text(
        json.dumps(decisions, ensure_ascii=False, indent=2), encoding="utf-8")
    (data_dir / "compare.json").write_text(
        json.dumps(compare_all, ensure_ascii=False, indent=2), encoding="utf-8")
    (data_dir / "inflections.json").write_text(
        json.dumps(inflections, ensure_ascii=False, indent=2, default=_json_default),
        encoding="utf-8")
    (data_dir / "period_table.json").write_text(
        json.dumps({"periods": bt_periods, "rows": period_table},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    tprint(f"[dashboard] JSON 완료 ({time.perf_counter()-t0:.1f}s)", flush=True)

    total_elapsed = time.perf_counter() - _t_total
    tprint(f"[dashboard] 완료 — 12개 파일, 전체 {total_elapsed:.1f}s", flush=True)

    return {
        "out": str(out_dir / "index.html"),
        "pages": 11,
        "decisions": len(decisions),
        "compare_periods": len(compare_period_list),
        "inflections": len(inflections),
        "bt_periods": len(bt_periods),
    }


def _load_compare_all(cfg: config.Config) -> dict[str, list[dict]]:
    """output/compare/ 아래 모든 period/label 디렉터리의 strategy_summary.csv 를 읽어
    {period_label: [strategy rows]} 형태로 반환.

    flat 구조(output/compare/strategy_summary.csv)도 period="" 로 포함.
    """
    result: dict[str, list[dict]] = {}

    # label 디렉터리 스캔
    for label in paths.list_compare_periods(cfg.output_dir):
        p = paths.compare_dir(cfg.output_dir, label) / "strategy_summary.csv"
        df = csv_io.read(p)
        if not df.empty:
            # 정렬 보장: strategy → TOTAL 마지막 → currency → group
            if "group" in df.columns:
                df["_is_total"] = df["group"].str.startswith("TOTAL").astype(int)
                df = df.sort_values(["strategy", "currency", "_is_total", "group"]).drop(columns=["_is_total"]).reset_index(drop=True)
            result[label] = df.fillna(0).to_dict(orient="records")

    # flat (label 없음) 도 포함
    flat_p = cfg.output_dir / "compare" / "strategy_summary.csv"
    if flat_p.exists():
        df = csv_io.read(flat_p)
        if not df.empty:
            result["(기본)"] = df.fillna(0).to_dict(orient="records")

    return result


def _load_compare_top10(cfg: config.Config) -> dict:
    """period → { type_col → { group_name → { group_size, tickers } } }

    per_ticker.csv 의 각 type 컬럼을 이용해 그룹별 상위 10% 종목을 계산해 반환한다.
    분모는 해당 (type, group) 의 전체 종목 수이고 0 수익률 종목도 포함해 정렬한다.
    각 종목에 매수/매도 횟수, 평균 보유일, 시가총액 순위도 포함한다.
    """
    inst = csv_io.read(paths.instruments_csv(cfg.data_dir))
    ticker_group: dict[str, str] = {}
    if not inst.empty:
        ticker_group = dict(zip(inst["ticker"].astype(str),
                                inst.get("group_name", pd.Series(dtype=str)).fillna("UNKNOWN").astype(str)))

    _FIXED_COLS = {"ticker", "name", "currency", "avg_return", "avg_mdd", "avg_win_rate",
                   "avg_hold_days", "group_name"}

    # ── 시가총액 순위 로드 (한 번만, 모든 period 공통) ────────────────────────
    rank_by_ticker: dict[str, int] = {}
    for rank_file in [cfg.data_dir / "kospi_daily_rank.csv", cfg.data_dir / "sp500_daily_rank.csv"]:
        if rank_file.exists():
            try:
                rdf = pd.read_csv(rank_file, index_col=0, low_memory=False)
                if not rdf.empty:
                    latest = rdf.iloc[-1]
                    for col, val in latest.items():
                        if pd.notna(val):
                            rank_by_ticker[str(col)] = int(val)
            except Exception:
                pass

    def _normalize_ticker(s: pd.Series) -> pd.Series:
        return s.astype(str).where(
            ~(s.astype(str).str.isdigit() & (s.astype(str).str.len() < 6)),
            s.astype(str).str.zfill(6),
        )

    result: dict = {}

    for label in paths.list_compare_periods(cfg.output_dir):
        pt_path = paths.compare_dir(cfg.output_dir, label) / "per_ticker.csv"
        pt_df = csv_io.read(pt_path)
        if pt_df.empty:
            continue

        pt_df = pt_df.copy()
        pt_df["group_name"] = pt_df["ticker"].astype(str).map(ticker_group).fillna("UNKNOWN")
        type_cols = [c for c in pt_df.columns if c not in _FIXED_COLS]

        # ── 백테스트 _summary.csv / _all.csv 에서 type별 통계 로드 ───────────
        bt_dir = paths.backtest_root(cfg.output_dir, label)
        bt_buy_sell: dict[str, dict[str, tuple[int, int]]] = {}
        bt_first_sell_qty: dict[str, dict[str, int | None]] = {}
        bt_last_sell_qty: dict[str, dict[str, int | None]] = {}
        bt_final_qty: dict[str, dict[str, int | None]] = {}

        if bt_dir.exists():
            for type_dir in sorted(bt_dir.iterdir()):
                if not type_dir.is_dir():
                    continue
                tname = type_dir.name

                # _summary.csv → buy_count / sell_count (벡터화)
                sp = type_dir / "_summary.csv"
                if sp.exists():
                    sdf = csv_io.read(sp)
                    if not sdf.empty and "ticker" in sdf.columns:
                        tks = sdf["ticker"].astype(str)
                        bcs = pd.to_numeric(sdf.get("buy_count",  pd.Series(0, index=sdf.index)), errors="coerce").fillna(0).astype(int)
                        scs = pd.to_numeric(sdf.get("sell_count", pd.Series(0, index=sdf.index)), errors="coerce").fillna(0).astype(int)
                        bt_buy_sell[tname] = dict(zip(tks, zip(bcs, scs)))

                # _all.csv → first/last qty (완전 벡터화, O(n) groupby)
                all_csv = type_dir / "_all.csv"
                if all_csv.exists():
                    adf = csv_io.read(all_csv)
                    need = {"ticker", "side", "qty", "holding_qty"}
                    if not adf.empty and need.issubset(adf.columns):
                        adf = adf.sort_values("date").copy()
                        adf["_tk"] = _normalize_ticker(adf["ticker"])
                        adf["qty"]         = pd.to_numeric(adf["qty"],         errors="coerce")
                        adf["holding_qty"] = pd.to_numeric(adf["holding_qty"], errors="coerce")

                        buys = adf[adf["side"] == "buy"]

                        # 첫 BUY qty per ticker
                        first_buy_qty = buys.groupby("_tk")["qty"].first()
                        # 마지막 BUY holding_qty per ticker
                        last_buy_hq  = buys.groupby("_tk")["holding_qty"].last()
                        # 마지막 행(SELL 포함) holding_qty per ticker
                        final_hq     = adf.groupby("_tk")["holding_qty"].last()

                        def _to_int_dict(s: pd.Series) -> dict[str, int | None]:
                            return {k: (int(v) if pd.notna(v) else None) for k, v in s.items()}

                        bt_first_sell_qty[tname] = _to_int_dict(first_buy_qty)
                        bt_last_sell_qty[tname]  = _to_int_dict(last_buy_hq)
                        bt_final_qty[tname]      = _to_int_dict(final_hq)

        period_data: dict = {}
        for type_col in type_cols:
            bs_map_for_type  = bt_buy_sell.get(type_col, {})
            fsq_map_for_type = bt_first_sell_qty.get(type_col, {})
            lsq_map_for_type = bt_last_sell_qty.get(type_col, {})
            fq_map_for_type  = bt_final_qty.get(type_col, {})

            type_data: dict = {}
            for grp_name, grp_df in pt_df.groupby("group_name"):
                col_vals = pd.to_numeric(grp_df[type_col], errors="coerce")
                sorted_df = grp_df.assign(ret_val=col_vals).sort_values(
                    "ret_val", ascending=False, na_position="last"
                ).reset_index(drop=True)

                has_hold = "avg_hold_days" in sorted_df.columns
                ticker_list = [
                    {
                        "rank":           i + 1,
                        "ticker":         tk,
                        "name":           str(row.name_col),
                        "return_pct":     round(float(row.ret_val), 2) if pd.notna(row.ret_val) else 0.0,
                        "buy_count":      bs_map_for_type.get(tk, (0, 0))[0],
                        "sell_count":     bs_map_for_type.get(tk, (0, 0))[1],
                        "avg_hold_days":  (int(row.avg_hold_days) if pd.notna(row.avg_hold_days) else None)
                                          if has_hold else None,
                        "market_rank":    rank_by_ticker.get(tk),
                        "first_sell_qty": fsq_map_for_type.get(tk),
                        "last_sell_qty":  lsq_map_for_type.get(tk),
                        "final_qty":      fq_map_for_type.get(tk),
                    }
                    for i, (tk, row) in enumerate(
                        (str(r.ticker), r) for r in sorted_df.rename(columns={"name": "name_col"}).itertuples(index=False)
                    )
                ]
                type_data[str(grp_name)] = {
                    "group_size": len(grp_df),
                    "tickers": ticker_list,
                }
            if type_data:
                period_data[type_col] = type_data

        result[label] = period_data

    return result


def _load_decisions(cfg: config.Config, on_date: date,
                    rank_map: dict[str, int] | None = None) -> tuple[list[dict], dict, dict, str]:
    df = csv_io.read(engine.decisions_path(cfg))
    if df.empty:
        return [], {"rule": 0, "ai": 0, "manual": 0}, {}, on_date.isoformat()
    today = df[df["date"] == on_date.isoformat()].copy()
    actual_date = on_date.isoformat()
    if today.empty:
        # 오늘 데이터가 없으면 (주말/공휴일/미실행) 가장 최근 날짜로 fallback
        actual_date = str(df["date"].max())
        today = df[df["date"] == actual_date].copy()
    if today.empty:
        return [], {"rule": 0, "ai": 0, "manual": 0}, {}, actual_date

    # 직전 날짜 decisions 로드 → (ticker, source) → action 매핑 (prev_action 비교용)
    prev_action_map: dict[tuple[str, str], str] = {}
    all_dates = sorted(df["date"].unique())
    curr_idx = all_dates.index(actual_date) if actual_date in all_dates else -1
    if curr_idx > 0:
        prev_date = all_dates[curr_idx - 1]
        prev_df = df[df["date"] == prev_date]
        for _, pr in prev_df.iterrows():
            prev_action_map[(str(pr["ticker"]), str(pr["source"]))] = str(pr["action"])

    # enabled_types에 없는 rule type은 표시에서 제외 (disabled type의 stale rows 방어)
    if cfg.enabled_types:
        enabled_set = set(cfg.enabled_types)
        def _is_enabled(src: str) -> bool:
            if src.startswith("rule:"):
                return src[5:] in enabled_set
            return True  # ai, manual 등은 그대로 표시
        today = today[today["source"].astype(str).map(_is_enabled)].copy()

    # type3 (적립식) rule 신호는 표시에서 제외
    today = today[today["source"].astype(str) != "rule:type3"].copy()

    def _tab(s: str) -> str:
        if s.startswith("rule:"):
            return "rule"
        return s

    today["tab"] = today["source"].astype(str).map(_tab)
    counts = {
        "rule": int((today["tab"] == "rule").sum()),
        "ai": int((today["tab"] == "ai").sum()),
        "manual": int((today["tab"] == "manual").sum()),
    }

    # rule type별 건수 (type 필터 버튼용)
    rule_rows = today[today["tab"] == "rule"]
    type_counts: dict[str, int] = {}
    for src in rule_rows["source"].astype(str):
        if src.startswith("rule:"):
            tcode = src[5:]
            type_counts[tcode] = type_counts.get(tcode, 0) + 1

    # 종목 메타 (이름, 그룹) lookup
    inst = csv_io.read(paths.instruments_csv(cfg.data_dir))
    inst_map: dict[str, dict] = {}
    if not inst.empty:
        for _, row in inst.iterrows():
            inst_map[str(row["ticker"])] = {
                "name": str(row["name"]),
                "group_name": str(row["group_name"]),
            }

    etf_groups = {"ETF_KR", "ETF_US"}
    rows = []
    for _, r in today.iterrows():
        tk = str(r["ticker"])
        meta = inst_map.get(tk, {"name": "", "group_name": ""})
        group = meta["group_name"]
        rank = None
        if group not in etf_groups and rank_map:
            rank = rank_map.get(tk)
        rows.append({
            "ticker": tk,
            "name": meta["name"],
            "group_name": group,
            "rank_in_group": rank,
            "date": str(r.get("date", actual_date)),
            "event_date": str(r["event_date"]) if "event_date" in r.index and not pd.isna(r.get("event_date")) else str(r.get("date", actual_date)),
            "source": str(r["source"]),
            "action": str(r["action"]),
            "qty": (None if pd.isna(r.get("qty")) or r.get("qty") == "" else float(r["qty"])),
            "price": (None if pd.isna(r.get("price")) or r.get("price") == "" else float(r["price"])),
            "reason": str(r.get("reason", "")) if not pd.isna(r.get("reason")) else "",
            "tab": str(r["tab"]),
            "prev_action": prev_action_map.get((tk, str(r["source"]))),
            "signal_changed": (
                prev_action_map.get((tk, str(r["source"]))) is not None
                and prev_action_map.get((tk, str(r["source"]))) != str(r["action"])
            ),
        })
    return rows, counts, type_counts, actual_date


def _market_effective_dates(cfg: "config.Config", on_date: "date") -> dict[str, str]:
    """KST 현재 시각 + analyze_meta.csv 기반 시장별 유효 날짜 계산.

    KR 장 마감: 16:30 KST  (= 이후이면 당일 KR 데이터 사용 가능)
    US 장 마감: 06:00 KST  (= 이후이면 전일(US날짜) 데이터 사용 가능)

    Step 1: 시장 마감 여부로 candidate 날짜 결정
    Step 2: analyze_meta.csv 실제 분석 날짜로 clamp (공휴일/fetch 미실행 자동 처리)

    Returns:
        {'KR': 'YYYY-MM-DD', 'US': 'YYYY-MM-DD'}
    """
    import datetime as _dt

    # ── KST 현재 시각 ────────────────────────────────────────────────────────
    try:
        import pytz as _pytz
        _kst = _pytz.timezone("Asia/Seoul")
        now_kst = _dt.datetime.now(_kst)
    except ImportError:
        # pytz 없으면 UTC+9 고정 offset 사용
        now_kst = _dt.datetime.utcnow() + _dt.timedelta(hours=9)

    today  = now_kst.date()
    t_now  = now_kst.time()
    wday   = today.weekday()   # 0=월, 4=금, 5=토, 6=일

    def _prev_weekday(d: "_dt.date") -> "_dt.date":
        d -= _dt.timedelta(days=1)
        while d.weekday() >= 5:
            d -= _dt.timedelta(days=1)
        return d

    # ── KR candidate ─────────────────────────────────────────────────────────
    # 평일 16:30 이후 → 오늘, 그 외 → 직전 평일
    KR_CLOSE = _dt.time(16, 30)
    if wday < 5 and t_now >= KR_CLOSE:
        kr_cand = today
    else:
        kr_cand = _prev_weekday(today)

    # ── US candidate ─────────────────────────────────────────────────────────
    # US 장은 KST 기준 전날 22:00 ~ 다음날 06:00 운영
    # 06:00 이후 → 어제(US 날짜)가 마감 → 어제 평일을 사용
    # 06:00 이전 → 아직 미마감 → 이틀 전 평일을 사용
    US_CLOSE = _dt.time(6, 0)
    if wday < 5 and t_now >= US_CLOSE:
        us_cand = _prev_weekday(today)   # 어제 US 날짜
    else:
        us_cand = _prev_weekday(_prev_weekday(today))   # 이틀 전

    result = {"KR": kr_cand.isoformat(), "US": us_cand.isoformat()}

    # ── analyze_meta.csv clamp ───────────────────────────────────────────────
    # 실제로 fetch/analyze가 완료된 날짜보다 미래면 clamp (공휴일·수동 실행 대응)
    meta_path = cfg.data_dir / "analyze_meta.csv"
    if meta_path.exists():
        try:
            meta_df = pd.read_csv(meta_path)
            if not meta_df.empty and "analyzed_to" in meta_df.columns and "market" in meta_df.columns:
                for mkt in ("KR", "US"):
                    sub = meta_df[meta_df["market"] == mkt]
                    if sub.empty:
                        continue
                    last = str(sub["analyzed_to"].max())
                    if last < result[mkt]:
                        result[mkt] = last
        except Exception as exc:
            log.warning("analyze_meta.csv market clamp 실패: %s", exc)

    tprint(f"[dashboard] 시장별 기준일 — KR={result['KR']} US={result['US']}", flush=True)
    return result


def _load_inflections(cfg: config.Config, on_date: date,
                      debug: bool = False) -> tuple[list[dict], dict[str, str]]:
    """변곡점 발생 종목 스캔. 시장별 마감 시각(KST) 기준으로 유효 날짜 결정.

    KR: 16:30 KST 이전 → 전일, 이후 → 당일
    US: 06:00 KST 이전 → 이틀 전, 이후 → 전일(US 날짜)
    analyze_meta.csv로 실제 fetch 날짜 clamp (공휴일 자동 처리)

    Returns:
        (inflections_list, {'KR': date_str, 'US': date_str})
    """
    inst = csv_io.read(paths.instruments_csv(cfg.data_dir))
    if inst.empty:
        return [], {"KR": on_date.isoformat(), "US": on_date.isoformat()}

    # 시장별 유효 날짜
    market_dates = _market_effective_dates(cfg, on_date)

    out: list[dict] = []
    total = len(inst)
    _step = max(1, min(50, total // 10))
    if debug:
        tprint(f"[dashboard][debug] inflection scan {total}개 ticker KR={market_dates['KR']} US={market_dates['US']}")
    for i, (_, row) in enumerate(inst.iterrows(), start=1):
        if i % _step == 0 or i == total:
            tprint(f"[dashboard] 변곡점 scan {i}/{total} ({i/total*100:.0f}%)", flush=True)
        tk = str(row["ticker"])
        mkt = str(row["market"])
        group = str(row["group_name"])
        target = market_dates.get(mkt, market_dates.get("KR", on_date.isoformat()))
        if debug:
            tprint(f"[dashboard][debug] ({i}/{total}) {mkt}/{tk} ({group}) target={target}")
        t0 = time.perf_counter()
        df = csv_io.read(paths.daily_csv(cfg.data_dir, mkt, tk))
        if df.empty or "inflection" not in df.columns:
            if debug:
                tprint(f"[dashboard][debug] ({i}/{total}) {mkt}/{tk} end ({time.perf_counter()-t0:.2f}s) — no inflection col")
            continue
        match = df[df["date"] == target]
        if match.empty:
            if debug:
                tprint(f"[dashboard][debug] ({i}/{total}) {mkt}/{tk} end ({time.perf_counter()-t0:.2f}s) — no row on {target}")
            continue
        rec = match.iloc[0]
        infl = rec.get("inflection")
        if pd.isna(infl) or infl == "" or infl is None:
            if debug:
                tprint(f"[dashboard][debug] ({i}/{total}) {mkt}/{tk} end ({time.perf_counter()-t0:.2f}s) — no inflection")
            continue
        out.append({
            "ticker": tk,
            "group_name": str(row["group_name"]),
            "date": target,
            "inflection": str(infl),
            "close": _maybe_float(rec.get("close")),
            "ma10m": _maybe_float(rec.get("ma10m")),
            "per": _maybe_float(rec.get("per")),
            "pbr": _maybe_float(rec.get("pbr")),
            "rank_in_group": _maybe_int(rec.get("rank_in_group")),
        })
        if debug:
            tprint(f"[dashboard][debug] ({i}/{total}) {mkt}/{tk} end ({time.perf_counter()-t0:.2f}s) — inflection={infl}")
    return out, market_dates


def _maybe_float(v) -> float | None:
    if v is None or v == "":
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if pd.isna(f):
        return None
    return f


def _maybe_int(v) -> int | None:
    f = _maybe_float(v)
    return int(f) if f is not None else None


def _load_rank_snapshot(cfg: config.Config) -> dict[str, int]:
    """data/{kospi,sp500}_daily_rank.csv 의 가장 최근 rank 를 ticker → rank 로 반환.

    legacy fetch_data.py 산출물 — Date index, 각 컬럼은 ticker, 값은 rank.
    파일 없으면 빈 dict.
    """
    out: dict[str, int] = {}
    for fname in ["kospi_daily_rank.csv", "sp500_daily_rank.csv"]:
        p = cfg.data_dir / fname
        if not p.exists():
            continue
        try:
            df = pd.read_csv(p, encoding="utf-8-sig")
        except Exception as e:
            log.warning(f"rank file 읽기 실패 {fname}: {e}")
            continue
        if df.empty or len(df.columns) < 2:
            continue
        last = df.iloc[-1]
        date_col = df.columns[0]
        for tk in df.columns[1:]:
            v = last[tk]
            if pd.notna(v):
                try:
                    out[str(tk)] = int(float(v))
                except (TypeError, ValueError):
                    pass
        log.info(f"{fname}: {date_col}={last[date_col]} → {sum(1 for c in df.columns[1:] if pd.notna(last[c]))} ranks")
    return out


def _load_stock_analysis(
    cfg: config.Config,
    period_table: list[dict],
    rank_map: dict[str, int],
    tickers_with_trades: set[str],
    top_n_kr: int = 20,
    top_n_us: int = 50,
) -> dict[str, list[dict]]:
    """KOSPI200 상위 top_n_kr 종목 + SP500 상위 top_n_us 종목의 분석 데이터를 반환.

    rank_map 기준으로 상위 종목을 선별하고, 각 종목의 최신 일봉(close/per/pbr/ma10m/inflection)과
    period_table 의 수익률을 통합한다.
    """

    def _latest_daily(market: str, ticker: str) -> dict:
        csv_path = paths.daily_csv(cfg.data_dir, market, ticker)
        try:
            df = csv_io.read(csv_path)
            if df.empty:
                return {}
            row = df.iloc[-1]
            def _fval(col: str):
                v = row.get(col)
                try:
                    fv = float(v)
                    return None if pd.isna(fv) else round(fv, 4)
                except (TypeError, ValueError):
                    return None
            def _sval(col: str) -> str:
                v = row.get(col, "")
                return "" if pd.isna(v) else str(v)
            return {
                "date":         _sval("date"),
                "close":        _fval("close"),
                "open":         _fval("open"),
                "high":         _fval("high"),
                "low":          _fval("low"),
                "volume":       _fval("volume"),
                "ma10d":        _fval("ma10d"),
                "ma50d":        _fval("ma50d"),
                "ma10m":        _fval("ma10m"),
                "ma10m_updown": _sval("ma10m_updown"),
                "inflection":   _sval("inflection"),
                "per":          _fval("per"),
                "pbr":          _fval("pbr"),
                "market_cap":   _fval("market_cap"),
            }
        except Exception:
            return {}

    result: dict[str, list[dict]] = {"kospi200": [], "sp500": []}

    for group_key, group_name, market, top_n in [
        ("kospi200", "KOSPI200", "KR", top_n_kr),
        ("sp500",    "SP500",    "US", top_n_us),
    ]:
        # period_table 에서 해당 그룹 종목 추출 → rank 기준 정렬
        group_rows = [r for r in period_table if r["group_name"] == group_name]
        # rank_map 기준 정렬 (rank 없으면 맨 뒤)
        group_rows.sort(key=lambda r: rank_map.get(r["ticker"], 9999))
        top_rows = group_rows[:top_n]

        for pt_row in top_rows:
            ticker = pt_row["ticker"]
            daily = _latest_daily(market, ticker)
            close = daily.get("close")
            ma10m = daily.get("ma10m")
            # MA10M 대비 현재가 괴리율
            ma10m_gap = None
            if close and ma10m and ma10m > 0:
                ma10m_gap = round((close - ma10m) / ma10m * 100, 2)

            result[group_key].append({
                "ticker":       ticker,
                "name":         pt_row["name"],
                "rank":         rank_map.get(ticker),
                "market":       market,
                "currency":     pt_row["currency"],
                "has_trades":   ticker in tickers_with_trades,
                # 최신 일봉 지표
                "date":         daily.get("date", ""),
                "close":        close,
                "ma10m":        ma10m,
                "ma10m_updown": daily.get("ma10m_updown", ""),
                "ma10m_gap":    ma10m_gap,
                "inflection":   daily.get("inflection", ""),
                "per":          daily.get("per"),
                "pbr":          daily.get("pbr"),
                "market_cap":   daily.get("market_cap"),
                # 수익률 (period_returns)
                "period_returns": pt_row.get("period_returns", {}),
            })

    return result


def _build_period_table(cfg: config.Config) -> tuple[list[dict], list[str]]:
    """output/backtest/ 아래 모든 기간 디렉터리를 스캔해
    ticker × period → {type: return_pct} 테이블을 구성한다.

    반환:
        rows   : [{ticker, name, group_name, currency, rank_in_group,
                   period_returns: {period: {best_return, best_type, detail: {type: ret}}}}, ...]
        periods: 정렬된 기간 문자열 목록
    """
    period_list = paths.list_backtest_periods(cfg.output_dir)
    if not period_list:
        return [], []

    enabled_set: set[str] = set(cfg.enabled_types)

    # instruments 이름/그룹 lookup
    inst = csv_io.read(paths.instruments_csv(cfg.data_dir))
    inst_map: dict[str, dict] = {}
    if not inst.empty:
        for _, r in inst.iterrows():
            inst_map[str(r["ticker"])] = {
                "name": str(r["name"]),
                "group_name": str(r["group_name"]),
                "currency": str(r["currency"]),
            }

    # 그룹 내 시총순위 (legacy data/{kospi,sp500}_daily_rank.csv 의 최신 row)
    rank_map = _load_rank_snapshot(cfg)

    # 기간별 _summary.csv 수집
    # ticker → {period → {type → return_pct}}
    ticker_data: dict[str, dict[str, dict[str, float]]] = {}

    n_periods = len(period_list)
    for p_idx, period in enumerate(period_list, start=1):
        bt_root = paths.backtest_root(cfg.output_dir, period)
        type_dirs = [d for d in sorted(bt_root.iterdir())
                     if bt_root.exists() and d.is_dir()] if bt_root.exists() else []
        tprint(f"[dashboard] period_table: period={period} ({p_idx}/{n_periods}) — {len(type_dirs)}개 type 로딩...", flush=True)
        for type_dir in type_dirs:
            summary_path = type_dir / "_summary.csv"
            if not summary_path.exists():
                continue
            sdf = csv_io.read(summary_path)
            if sdf.empty or "ticker" not in sdf.columns or "return_pct" not in sdf.columns:
                continue
            type_name = type_dir.name
            for _, row in sdf.iterrows():
                tk = str(row["ticker"])
                ret = pd.to_numeric(pd.Series([row["return_pct"]]), errors="coerce").iloc[0]
                if pd.isna(ret):
                    continue
                ticker_data.setdefault(tk, {}).setdefault(period, {})[type_name] = float(ret)
        tprint(f"[dashboard] period_table: period={period} 완료 — 누적 {len(ticker_data)}개 ticker", flush=True)

    # rows 구성
    rows: list[dict] = []
    for tk, period_map in sorted(ticker_data.items()):
        meta = inst_map.get(tk, {"name": tk, "group_name": "", "currency": ""})
        period_returns: dict[str, dict] = {}
        for period, type_map in period_map.items():
            # enabled_types 기준으로 best 선택 (없으면 전체 fallback)
            enabled_map = {t: r for t, r in type_map.items() if t in enabled_set}
            cand_map = enabled_map if enabled_map else type_map
            best_type = max(cand_map, key=lambda t: cand_map[t]) if cand_map else None
            best_ret  = cand_map[best_type] if best_type is not None else None
            period_returns[period] = {
                "best_return": round(best_ret, 4) if best_ret is not None else None,
                "best_type":   best_type,
                "detail": {t: round(r, 4) for t, r in type_map.items()},
            }
        rows.append({
            "ticker": tk,
            "name": meta["name"],
            "group_name": meta["group_name"],
            "currency": meta["currency"],
            "rank_in_group": rank_map.get(tk),  # ETF 는 None
            "period_returns": period_returns,
        })

    # best_return 기준으로 정렬 (첫 번째 period의 best_return)
    first_period = period_list[0] if period_list else None
    rows.sort(
        key=lambda r: r["period_returns"].get(first_period, {}).get("best_return") or -9999,
        reverse=True,
    )
    return rows, period_list


_DOC_LABELS: dict[str, str] = {
    "README":                 "README",
    "claude-opus-4-7_guide":  "아키텍처 가이드",
    "req":                    "요구사항",
    "claude-work":            "작업 이력",
    "msg":                    "메시지/노트",
    "gemini_analysis_report": "Gemini 분석",
    "register_etf_ticker":    "ETF 종목 등록",
}

# 원하는 표시 순서 (목록에 없으면 알파벳 순으로 자동 추가 — 새 *.md 파일은 자동 반영)
_DOC_ORDER: list[str] = [
    "README",
    "claude-opus-4-7_guide",
    "req",
    "claude-work",
    "msg",
    "gemini_analysis_report",
    "register_etf_ticker",
]


def _load_docs(cfg: config.Config) -> list[dict]:
    """claude/ 디렉터리의 *.md 파일을 모두 읽어 [{label, filename, content}, ...] 반환.

    - _DOC_ORDER 에 정의된 파일은 그 순서대로 표시.
    - 목록에 없는 새 *.md 파일은 알파벳 순으로 자동 추가됨 (별도 코드 수정 불필요).
    - _DOC_LABELS 에 없는 파일은 파일명(stem)이 그대로 레이블로 사용됨.
    """
    docs_dir = cfg.repo_root / "claude"
    if not docs_dir.exists():
        return []
    raw: dict[str, dict] = {}
    for p in docs_dir.glob("*.md"):
        try:
            content = p.read_text(encoding="utf-8")
        except Exception:
            content = f"(읽기 실패: {p.name})"
        label = _DOC_LABELS.get(p.stem, p.stem)
        raw[p.stem] = {"label": label, "filename": p.name, "content": content}

    ordered: list[dict] = []
    for stem in _DOC_ORDER:
        if stem in raw:
            ordered.append(raw.pop(stem))
    # 나머지 알파벳 순
    for stem in sorted(raw):
        ordered.append(raw[stem])
    return ordered


def _load_etf_history(cfg: config.Config) -> list[dict]:
    """data/gmail_etf_history.json 읽어 이력 반환."""
    p = cfg.data_dir / "gmail_etf_history.json"
    if not p.exists():
        return []
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []


def _load_membership_changes(cfg: config.Config) -> list[dict]:
    """data/universe/membership_changes.csv 읽어 진입/퇴출 이력 반환 (최신순)."""
    p = cfg.data_dir / "universe" / "membership_changes.csv"
    if not p.exists():
        return []
    try:
        df = csv_io.read(p)
        df = df.sort_values("date", ascending=False)
        if "name" not in df.columns:
            df["name"] = ""
        df["name"] = df["name"].fillna("").astype(str)
        # KR ticker 선행 0 복원 (csv에서 int로 읽힌 경우 대비)
        if "market" in df.columns:
            kr_mask = df["market"] == "KR"
            df.loc[kr_mask, "ticker"] = df.loc[kr_mask, "ticker"].astype(str).str.zfill(6)
        # instruments.csv 에서 name 보강
        try:
            inst = csv_io.read(paths.instruments_csv(cfg.data_dir))
            name_map = dict(zip(inst["ticker"].astype(str), inst["name"].astype(str)))
            mask = df["name"].str.strip() == ""
            df.loc[mask, "name"] = df.loc[mask, "ticker"].astype(str).map(name_map).fillna("")
        except Exception:
            pass
        # KRX Open API 종목명(KOSPI, 7일 캐시) — 아래 pykrx(KRX 웹) 조회를 줄인다
        try:
            unnamed = df["name"].str.strip() == ""
            if unnamed.any():
                api_names = hub_store.openapi().names(hub_store.hub())
                df.loc[unnamed, "name"] = df.loc[unnamed, "ticker"].astype(str).map(api_names).fillna("")
        except Exception:
            pass
        # pykrx fallback — 그래도 이름이 없는 KR 종목 (KOSDAQ·ETF)
        try:
            from ..universe._quiet import quiet_pykrx
            from pykrx import stock as _pykrx_stock
            kr_mask = (df["name"].str.strip() == "") & (df.get("market", "") == "KR")
            if "market" not in df.columns:
                kr_mask = df["name"].str.strip() == ""
            missing_tickers = df.loc[kr_mask, "ticker"].astype(str).unique().tolist()
            if missing_tickers:
                tk_name: dict[str, str] = {}
                with quiet_pykrx():
                    for t in missing_tickers:
                        try:
                            n = _pykrx_stock.get_market_ticker_name(t)
                            if n:
                                tk_name[t] = n
                        except Exception:
                            pass
                if tk_name:
                    df.loc[kr_mask, "name"] = df.loc[kr_mask, "ticker"].astype(str).map(
                        lambda t: tk_name.get(t, "")
                    )
        except Exception:
            pass
        return df.to_dict(orient="records")
    except Exception:
        return []


def _load_delisted(cfg: config.Config) -> list[dict]:
    """data/universe/delisted.csv 읽어 상장폐지 감지 이력 반환 (최신순).
    name 컬럼이 없거나 비어 있는 경우 instruments.csv 에서 보강.
    """
    p = cfg.data_dir / "universe" / "delisted.csv"
    if not p.exists():
        return []
    try:
        df = csv_io.read(p)
        df = df.sort_values("detected_date", ascending=False)

        # name 컬럼 보강
        if "name" not in df.columns:
            df["name"] = ""
        try:
            inst = csv_io.read(paths.instruments_csv(cfg.data_dir))
            name_map = dict(zip(inst["ticker"].astype(str), inst["name"].astype(str)))
            mask = df["name"].isna() | (df["name"].astype(str).str.strip() == "")
            df["name"] = df["name"].astype(str)
            df.loc[mask, "name"] = df.loc[mask, "ticker"].astype(str).map(name_map).fillna("")
        except Exception:
            df["name"] = df["name"].fillna("").astype(str)

        return df.to_dict(orient="records")
    except Exception:
        return []


_OPT_GROUPS = ["all", "KOSPI200", "SP500", "ETF_KR", "ETF_US"]
_OPT_LABELS = {
    "all":     "전체 (718종목)",
    "KOSPI200":"KOSPI200",
    "SP500":   "S&P500",
    "ETF_KR":  "ETF_KR",
    "ETF_US":  "ETF_US",
}


def _load_optimize_results(cfg: config.Config) -> dict[str, list[dict]]:
    """output/optimize/streak_grid_{group}.csv 읽어 {group: [rows]} 반환.

    파일이 없는 그룹은 빈 리스트. 기존 streak_grid.csv(단일파일)도 'all'로 fallback.
    """
    opt_dir = cfg.output_dir / "optimize"
    # 메타데이터 로드 (없으면 빈 dict)
    meta_path = opt_dir / "streak_grid_meta.json"
    meta: dict = {}
    if meta_path.exists():
        try:
            import json as _json
            meta = _json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    result: dict[str, list[dict]] = {"_meta": [meta] if meta else []}
    PER_TICKER_GROUPS = ["KOSPI200", "SP500", "ETF_KR", "ETF_US"]

    for g in _OPT_GROUPS:
        p = opt_dir / f"streak_grid_{g}.csv"
        if not p.exists() and g == "all":
            p = opt_dir / "streak_grid.csv"  # 기존 단일 파일 fallback
        if not p.exists():
            result[g] = []
            continue
        try:
            df = pd.read_csv(p)
        except Exception as e:
            log.warning(f"{p.name} 읽기 실패: {e}")
            result[g] = []
            continue
        for col in ["avg_return", "median_return", "hit_rate"]:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")
        for col in ["plus_days", "minus_days", "n_positive", "n_total"]:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce").astype("Int64")
        result[g] = df.fillna("").to_dict(orient="records")

    # ── 전체 그룹 종목별 per-ticker 데이터 로드 ──────────────────────────────
    import json as _j
    for g in PER_TICKER_GROUPS:
        per_dir = opt_dir / "per_ticker" / g
        key_tickers = f"{g}_tickers"
        key_summary = f"{g}_summary"
        if not per_dir.exists():
            result[key_tickers] = {}
            result[key_summary] = {}
            continue
        # 요약 (ticker → 최적 파라미터)
        summary_path = per_dir / "_summary.json"
        result[key_summary] = {}
        if summary_path.exists():
            try:
                result[key_summary] = _j.loads(summary_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        # 종목별 전체 결과 rows
        tickers_data: dict[str, list[dict]] = {}
        for csv_p in sorted(per_dir.glob("*.csv")):
            if csv_p.name.startswith("_"):
                continue
            tk = csv_p.stem
            try:
                df = pd.read_csv(csv_p)
                for col in ["avg_return", "median_return", "hit_rate"]:
                    if col in df.columns:
                        df[col] = pd.to_numeric(df[col], errors="coerce")
                for col in ["plus_days", "minus_days", "n_positive", "n_total"]:
                    if col in df.columns:
                        df[col] = pd.to_numeric(df[col], errors="coerce").astype("Int64")
                tickers_data[tk] = df.fillna("").to_dict(orient="records")
            except Exception as e:
                log.warning(f"per_ticker/{g}/{csv_p.name} 읽기 실패: {e}")
        result[key_tickers] = tickers_data
    return result


def _load_ticker_prices(data_dir: Path, market: str, ticker: str,
                        months: int = 12) -> dict:
    """ticker daily CSV 에서 최근 N개월 종가·거래량·이평선(10일/50일/10개월) 반환.

    Returns:
        {"dates": [...], "closes": [...], "volumes": [...],
         "ma10d": [...], "ma50d": [...], "ma10m": [...]}
        데이터 없으면 빈 dict 반환.
    """
    market_upper = market.upper()
    if market_upper not in ("KR", "US"):
        return {}
    try:
        daily_csv = paths.daily_csv(data_dir, market_upper, ticker)
        df = csv_io.read(daily_csv)
        if df.empty or "close" not in df.columns:
            return {}
        df = df.sort_values("date")
        df["date"] = df["date"].astype(str)
        # 최근 N개월 필터 (ISO date string 비교로 충분)
        import datetime as _dt
        cutoff = (_dt.date.today() - _dt.timedelta(days=months * 31)).isoformat()
        df = df[df["date"] >= cutoff]
        if df.empty:
            return {}

        def _col(name: str) -> list:
            if name not in df.columns:
                return []
            return [None if pd.isna(v) else round(float(v), 4) for v in df[name]]

        result: dict = {
            "dates": df["date"].tolist(),
            "closes": _col("close"),
            "volumes": _col("volume"),
            "ma10d": _col("ma10d"),
            "ma50d": _col("ma50d"),
            "ma10m": _col("ma10m"),
        }
        return result
    except Exception:
        return {}


def _compute_buy_sell_returns(records: list[dict]) -> None:
    """buy-sell 쌍으로 buy_sell_return_pct 계산 (in-place).

    buy_sell_return_pct 컬럼이 없는 기존 CSV 파일을 위한 폴백.
    buy_total = buy 시점의 holding_value + cash
    sell_total = sell 시점의 holding_value + cash
    buy_sell_return_pct = (sell_total - buy_total) / buy_total * 100
    """
    last_buy_total: float | None = None
    for rec in records:
        side = rec.get("side")
        hv = rec.get("holding_value")
        cash = rec.get("cash")
        hv_f = float(hv) if hv is not None else 0.0
        cash_f = float(cash) if cash is not None else None

        if side == "buy" and cash_f is not None:
            last_buy_total = hv_f + cash_f
            rec.setdefault("buy_sell_return_pct", None)
        elif (side == "sell" and cash_f is not None
              and last_buy_total is not None and last_buy_total > 0):
            sell_total = hv_f + cash_f
            rec["buy_sell_return_pct"] = round(
                (sell_total - last_buy_total) / last_buy_total * 100.0, 6
            )
            last_buy_total = None
        else:
            rec.setdefault("buy_sell_return_pct", None)


def _generate_trade_jsons(cfg: config.Config, out_dir: Path) -> int:
    """output/backtest/full/{type}/_all.csv 에서 종목별 거래 이력 JSON 생성.

    dashboard_site/data/trades/{ticker}.json 으로 저장.
    ticker_trades.html 에서 JS fetch로 사용.

    Returns:
        생성된 ticker 수
    """
    # 우선순위: full > 5y > 첫 번째 period
    period_list = paths.list_backtest_periods(cfg.output_dir)
    target_period = None
    for preferred in ["full", "5y"]:
        if preferred in period_list:
            target_period = preferred
            break
    if target_period is None and period_list:
        target_period = period_list[0]
    if target_period is None:
        return 0

    bt_root = paths.backtest_root(cfg.output_dir, target_period)
    if not bt_root or not bt_root.exists():
        return 0

    # instruments 메타 로드
    inst = csv_io.read(paths.instruments_csv(cfg.data_dir))
    inst_map: dict[str, dict] = {}
    if not inst.empty:
        for _, r in inst.iterrows():
            inst_map[str(r["ticker"])] = {
                "name": str(r.get("name", "")),
                "group_name": str(r.get("group_name", "")),
                "currency": str(r.get("currency", "")),
                "market": str(r.get("market", "")),
            }

    # opt_params 캐시: type2_2_opt의 ticker별 plus_days/minus_days 로드
    opt_params_cache: dict[str, dict[str, dict]] = {}
    for _type_dir in (d for d in bt_root.iterdir() if d.is_dir()):
        _opt_json = _type_dir / "_opt_params.json"
        if _opt_json.exists():
            try:
                opt_params_cache[_type_dir.name] = json.loads(_opt_json.read_text(encoding="utf-8"))
            except Exception:
                pass

    # 기간별 수익률 + 주식수: 모든 period의 _summary.csv / _all.csv 스캔
    period_returns_all: dict[str, dict[str, dict[str, float | None]]] = {}
    period_sell_qty_all: dict[str, dict[str, dict[str, dict]]] = {}
    for p_label in period_list:
        p_root = paths.backtest_root(cfg.output_dir, p_label)
        if not p_root or not p_root.exists():
            continue
        for p_type_dir in sorted(d for d in p_root.iterdir() if d.is_dir()):
            p_type_name = p_type_dir.name
            # _summary.csv → return_pct
            sp = p_type_dir / "_summary.csv"
            if sp.exists():
                try:
                    sdf = csv_io.read(sp)
                    if not sdf.empty and "ticker" in sdf.columns and "return_pct" in sdf.columns:
                        for _, r in sdf.iterrows():
                            p_tk = str(r["ticker"])
                            if p_tk.isdigit() and len(p_tk) < 6:
                                p_tk = p_tk.zfill(6)
                            ret = r.get("return_pct")
                            ret_val: float | None = float(ret) if pd.notna(ret) else None
                            period_returns_all.setdefault(p_tk, {}).setdefault(p_type_name, {})[p_label] = ret_val
                except Exception:
                    pass
            # _all.csv → 첫/마지막 주식수 (기간별)
            # Sell 있으면: Sell 직전 보유수량 / Sell 없으면: Buy 기반 holding_qty fallback
            # 처음주식수(첫 BUY qty) / 마지막 가진 주식수(마지막 holding_qty) — 기간별
            all_csv_p = p_type_dir / "_all.csv"
            if all_csv_p.exists():
                try:
                    adf_p = csv_io.read(all_csv_p)
                    if (not adf_p.empty and "ticker" in adf_p.columns
                            and "side" in adf_p.columns
                            and "qty" in adf_p.columns
                            and "holding_qty" in adf_p.columns):
                        all_sorted_p = adf_p.sort_values("date").copy()
                        all_sorted_p["_tk"] = all_sorted_p["ticker"].astype(str).apply(
                            lambda x: x.zfill(6) if x.isdigit() and len(x) < 6 else x
                        )
                        buys_p = all_sorted_p[all_sorted_p["side"] == "buy"]
                        for p_tk_raw, grp_all in all_sorted_p.groupby("_tk"):
                            p_tk = str(p_tk_raw)
                            buy_grp_p = buys_p[buys_p["_tk"] == p_tk]
                            # 처음주식수 = 첫 BUY의 qty
                            fv = pd.to_numeric(buy_grp_p["qty"].iloc[0], errors="coerce") if not buy_grp_p.empty else None
                            # 최종주식수 = 마지막 BUY의 holding_qty
                            lbv = pd.to_numeric(buy_grp_p["holding_qty"].iloc[-1], errors="coerce") if not buy_grp_p.empty else None
                            # 마지막 가진 주식수 = 마지막 행의 holding_qty (SELL 포함)
                            fhv = pd.to_numeric(grp_all["holding_qty"].iloc[-1], errors="coerce")
                            period_sell_qty_all.setdefault(p_tk, {}).setdefault(p_type_name, {})[p_label] = {
                                "first": int(fv) if fv is not None and pd.notna(fv) else None,
                                "last_buy": int(lbv) if lbv is not None and pd.notna(lbv) else None,
                                "final": int(fhv) if pd.notna(fhv) else None,
                            }
                except Exception:
                    pass

    # (type, ticker) → trades 리스트 수집
    ticker_trades: dict[str, dict[str, list]] = {}
    type_dirs = sorted(d for d in bt_root.iterdir() if d.is_dir() and (d / "_all.csv").exists())
    tprint(f"[dashboard] 거래 JSON — {len(type_dirs)}개 type CSV 읽는 중...", flush=True)
    for i, type_dir in enumerate(type_dirs, start=1):
        all_csv = type_dir / "_all.csv"
        t_csv = time.perf_counter()
        adf = csv_io.read(all_csv)
        if adf.empty or "ticker" not in adf.columns:
            tprint(f"[dashboard] 거래 JSON [{i}/{len(type_dirs)}] {type_dir.name} — 데이터 없음 ({time.perf_counter()-t_csv:.1f}s)", flush=True)
            continue
        type_name = type_dir.name
        ticker_count = 0
        for ticker, grp in adf.groupby("ticker"):
            tk = str(ticker)
            # KR 종목 ticker: _all.csv에 선행 0 없이 저장되므로 6자리로 zero-pad
            if tk.isdigit() and len(tk) < 6:
                tk = tk.zfill(6)
            cols = ["date", "side", "price", "qty", "amount",
                    "holding_qty", "holding_value", "cash", "return_pct",
                    "buy_sell_return_pct", "reason"]
            cols = [c for c in cols if c in grp.columns]
            records = grp[cols].fillna("").to_dict(orient="records")
            # None/NaN 정리
            clean = []
            for rec in records:
                clean.append({k: (None if v == "" else v) for k, v in rec.items()})
            # buy_sell_return_pct 가 CSV 에 없으면 buy-sell 쌍으로 계산
            if "buy_sell_return_pct" not in grp.columns:
                _compute_buy_sell_returns(clean)
            ticker_trades.setdefault(tk, {})[type_name] = clean
            ticker_count += 1
        tprint(f"[dashboard] 거래 JSON [{i}/{len(type_dirs)}] {type_dir.name} — {ticker_count}개 ticker ({time.perf_counter()-t_csv:.1f}s)", flush=True)

    trades_dir = out_dir / "data" / "trades"
    trades_dir.mkdir(parents=True, exist_ok=True)

    total = len(ticker_trades)
    tprint(f"[dashboard] 거래 JSON — {total}개 ticker JSON 저장 중...", flush=True)
    count = 0
    _step = max(1, min(100, total // 5))
    for tk, type_map in ticker_trades.items():
        meta = inst_map.get(tk, {"name": tk, "group_name": "", "currency": "", "market": ""})
        prices_data = _load_ticker_prices(cfg.data_dir, meta.get("market", ""), tk)
        # opt_params: type_name → {plus_days, minus_days} for this ticker
        type_params: dict[str, dict] = {}
        for tname, opt_map in opt_params_cache.items():
            if tk in opt_map:
                type_params[tname] = opt_map[tk]
        payload = {
            "ticker": tk,
            "name": meta["name"],
            "group_name": meta["group_name"],
            "currency": meta["currency"],
            "period": target_period,
            "prices": prices_data,
            "types": type_map,
            "type_params": type_params,
            "period_list": period_list,
            "period_returns": period_returns_all.get(tk, {}),
            "period_sell_qty": period_sell_qty_all.get(tk, {}),
        }
        (trades_dir / f"{tk}.json").write_text(
            json.dumps(payload, ensure_ascii=False, default=_json_default),
            encoding="utf-8",
        )
        count += 1
        if count % _step == 0 or count == total:
            tprint(f"[dashboard] 거래 JSON 저장 {count}/{total} ({count/total*100:.0f}%)", flush=True)
    return count


def _json_default(o):
    if isinstance(o, (pd.Timestamp,)):
        return o.isoformat()
    raise TypeError(f"not serializable: {type(o)}")


def _load_market_signals(cfg: config.Config, on_date: date) -> dict:
    """프로그램 비차익 + 금융투자 시장 시그널 로딩 (dashboard용).

    data/market/program_trading.csv, investor_trading.csv 에서 읽어
    최근 1개월(테이블) + 3개월(차트) 데이터를 반환.
    파일이 없으면 빈 구조 반환 (dashboard graceful degradation).
    """
    from ..fetch import market_signals as ms

    market_dir = cfg.data_dir / "market"
    prog_path = market_dir / "program_trading.csv"
    inv_path  = market_dir / "investor_trading.csv"

    # 파일이 없으면 빈 컨텍스트 반환 (make v2-market-signals 미실행 상태)
    prog_df = market_store.read(prog_path)
    inv_df  = market_store.read(inv_path)
    kospi_path = market_dir / "kospi_index.csv"
    kospi_df = market_store.read(kospi_path)

    signals = ms.check_signals(prog_df, inv_df, kospi_df=kospi_df, as_of=on_date)

    today_str = on_date.strftime("%Y-%m-%d")
    prog_thr = signals.get("program_threshold", 0)
    inv_thr  = signals.get("finv_threshold", 0)
    kospi_lookup: dict = signals.get("kospi_data", {})

    # ── 프로그램 비차익 ─────────────────────────────────────────────────
    prog_max_sell = signals.get("program_max_sell", 0)   # 역사적 최대 순매도 (가장 음수)
    prog_max_억 = round(prog_max_sell / 1e8, 0) if prog_max_sell else 0

    # 차트용 3개월(약 63거래일) — 최신이 오른쪽
    prog_chart_3m: list[dict] = []
    if not prog_df.empty and "비차익_순매수" in prog_df.columns:
        c3 = prog_df[prog_df["date"] <= today_str].tail(63)
        abs_max = abs(c3["비차익_순매수"].min()) if not c3.empty else 1
        for _, r in c3.iterrows():
            val = int(r["비차익_순매수"])
            height = round(abs(val) / abs_max * 100, 1) if abs_max else 0
            max_ratio = round(val / prog_max_sell * 100, 1) if prog_max_sell else 0
            prog_chart_3m.append({
                "date": r["date"],
                "val_억": round(val / 1e8, 0),
                "height_pct": height,
                "max_ratio": max_ratio,
                "alert": val <= prog_thr,
                "kospi_close": kospi_lookup.get(r["date"]),
                "kospi_y_pct": None,  # 이후 정규화
            })

    # KOSPI 선 정규화: 차트 창 내 10~90% 범위
    _kc = [d["kospi_close"] for d in prog_chart_3m if d["kospi_close"] is not None]
    if _kc:
        _kmin, _kmax = min(_kc), max(_kc)
        _kr = (_kmax - _kmin) or 1
        for _d in prog_chart_3m:
            if _d["kospi_close"] is not None:
                _d["kospi_y_pct"] = round((_d["kospi_close"] - _kmin) / _kr * 80 + 10, 1)

    # 테이블용 1개월(약 21거래일) — 최신이 맨 위
    prog_table: list[dict] = []
    if not prog_df.empty and "비차익_순매수" in prog_df.columns:
        t1 = prog_df[prog_df["date"] <= today_str].tail(21)
        for _, r in t1.iloc[::-1].iterrows():
            val = int(r["비차익_순매수"])
            max_ratio = round(val / prog_max_sell * 100, 1) if prog_max_sell else 0
            prog_table.append({
                "date": r["date"],
                "val_억": round(val / 1e8, 0),
                "max_억": prog_max_억,
                "max_ratio": max_ratio,
                "alert": val <= prog_thr,
                "kospi_close": kospi_lookup.get(r["date"]),
            })

    # ── 금융투자 ────────────────────────────────────────────────────────
    inv_max_sell = signals.get("finv_max_sell", 0)
    inv_max_억 = round(inv_max_sell / 1e8, 0) if inv_max_sell else 0

    inv_chart_3m: list[dict] = []
    if not inv_df.empty and "금융투자" in inv_df.columns:
        c3i = inv_df[inv_df["date"] <= today_str].tail(63)
        abs_max_i = abs(c3i["금융투자"].min()) if not c3i.empty else 1
        for _, r in c3i.iterrows():
            val_i = int(r["금융투자"])
            height_i = round(abs(val_i) / abs_max_i * 100, 1) if abs_max_i else 0
            max_ratio_i = round(val_i / inv_max_sell * 100, 1) if inv_max_sell else 0
            inv_chart_3m.append({
                "date": r["date"],
                "val_억": round(val_i / 1e8, 0),
                "height_pct": height_i,
                "max_ratio": max_ratio_i,
                "alert": val_i <= inv_thr,
                "kospi_close": kospi_lookup.get(r["date"]),
                "kospi_y_pct": None,
            })

    _kci = [d["kospi_close"] for d in inv_chart_3m if d["kospi_close"] is not None]
    if _kci:
        _kimin, _kimax = min(_kci), max(_kci)
        _kir = (_kimax - _kimin) or 1
        for _di in inv_chart_3m:
            if _di["kospi_close"] is not None:
                _di["kospi_y_pct"] = round((_di["kospi_close"] - _kimin) / _kir * 80 + 10, 1)

    inv_table: list[dict] = []
    if not inv_df.empty and "금융투자" in inv_df.columns:
        t1i = inv_df[inv_df["date"] <= today_str].tail(21)
        for _, r in t1i.iloc[::-1].iterrows():
            val_i = int(r["금융투자"])
            max_ratio_i = round(val_i / inv_max_sell * 100, 1) if inv_max_sell else 0
            inv_table.append({
                "date": r["date"],
                "val_억": round(val_i / 1e8, 0),
                "max_억": inv_max_억,
                "max_ratio": max_ratio_i,
                "alert": val_i <= inv_thr,
                "kospi_close": kospi_lookup.get(r["date"]),
            })

    prog_stats = signals.get("stats", {}).get("program", {})

    return {
        "available": not prog_df.empty,
        "program_signal": signals["program_signal"],
        "finv_signal": signals["finv_signal"],
        "any_signal": signals["program_signal"] or signals["finv_signal"],
        "signals": signals["signals"],
        "program_value_억": round(signals["program_value"] / 1e8, 0) if signals["program_value"] else 0,
        "program_threshold_억": round(prog_thr / 1e8, 0),
        "program_max_억": prog_max_억,
        "program_max_ratio": signals.get("program_max_ratio", 0),
        "program_pct_rank": signals.get("program_pct_rank", 50),
        "finv_value_억": round(signals["finv_value"] / 1e8, 0) if signals["finv_value"] else 0,
        "finv_threshold_억": round(inv_thr / 1e8, 0),
        "finv_max_억": inv_max_억,
        "finv_max_ratio": signals.get("finv_max_ratio", 0),
        "finv_consec": signals["finv_consec"],
        "lookback_days": prog_stats.get("lookback_days", 0),
        "prog_kospi_corr": signals.get("prog_kospi_corr"),
        "finv_kospi_corr": signals.get("finv_kospi_corr"),
        "prog_chart_3m": prog_chart_3m,
        "prog_table": prog_table,
        "inv_chart_3m": inv_chart_3m,
        "inv_table": inv_table,
    }


def _load_foreign_snapshot(cfg: config.Config, days: int = 5) -> dict[str, dict]:
    """KOSPI200 종목별 최근 N일 외국인/기관 순매수 합산 로드.

    data/market/foreign/{ticker}.csv 에서 읽어 {ticker: {외국인합계, 기관합계, 개인}} 반환.
    파일 없으면 빈 dict.
    """
    from ..fetch import foreign_trading as ft
    inst = csv_io.read(paths.instruments_csv(cfg.data_dir))
    if inst.empty:
        return {}
    tickers = inst[inst["group_name"] == "KOSPI200"]["ticker"].astype(str).tolist()
    return ft.load_latest_snapshot(cfg.data_dir, tickers, days=days)


def _load_market_signals_us(cfg: config.Config, on_date: date) -> dict:
    """VIX + 미국채 수익률 곡선 시그널 로딩 (dashboard용).

    data/market/us_vix.csv, data/market/us_yields.csv 에서 읽어
    최근 3개월(차트) + 1개월(테이블) 데이터를 반환.
    파일이 없으면 available=False 반환.
    """
    from ..fetch import market_signals_us as ms_us

    market_dir = cfg.data_dir / "market"
    vix_path    = market_dir / "us_vix.csv"
    yields_path = market_dir / "us_yields.csv"

    vix_df    = market_store.read(vix_path)
    yields_df = market_store.read(yields_path)

    if vix_df.empty and yields_df.empty:
        return {"available": False}

    signals = ms_us.check_us_signals(vix_df, yields_df, as_of=on_date)
    today_str = on_date.strftime("%Y-%m-%d")
    vix_thr = signals.get("vix_threshold", 30.0)

    # VIX 차트 (3개월, 63거래일)
    vix_chart: list[dict] = []
    if not vix_df.empty and "close" in vix_df.columns:
        hist = vix_df[vix_df["date"] <= today_str].tail(63)
        for _, r in hist.iterrows():
            v = float(pd.to_numeric(r["close"], errors="coerce") or 0)
            vix_chart.append({
                "date": r["date"],
                "vix": round(v, 2),
                "alert": v >= vix_thr,
            })

    # VIX 테이블 (1개월, 21거래일)
    vix_table: list[dict] = []
    if not vix_df.empty and "close" in vix_df.columns:
        hist = vix_df[vix_df["date"] <= today_str].tail(21)
        for _, r in hist.iloc[::-1].iterrows():
            v = float(pd.to_numeric(r["close"], errors="coerce") or 0)
            vix_table.append({
                "date": r["date"],
                "vix": round(v, 2),
                "alert": v >= vix_thr,
            })

    # 수익률 곡선 차트 (3개월)
    yield_chart: list[dict] = []
    yield_table: list[dict] = []
    if not yields_df.empty:
        hist_y = yields_df[yields_df["date"] <= today_str].tail(63)
        for _, r in hist_y.iterrows():
            sp = float(pd.to_numeric(r.get("spread"), errors="coerce") or 0) if "spread" in r.index else None
            yield_chart.append({
                "date": r["date"],
                "y10":    (round(float(pd.to_numeric(r.get("y10"),    errors="coerce")), 3) if "y10"    in r.index and pd.notna(r.get("y10"))    else None),
                "y3m":    (round(float(pd.to_numeric(r.get("y3m"),    errors="coerce")), 3) if "y3m"    in r.index and pd.notna(r.get("y3m"))    else None),
                "spread": (round(sp, 3) if sp is not None else None),
                "inverted": sp is not None and sp < 0,
            })
        for _, r in yields_df[yields_df["date"] <= today_str].tail(21).iloc[::-1].iterrows():
            sp = float(pd.to_numeric(r.get("spread"), errors="coerce") or 0) if "spread" in r.index else None
            yield_table.append({
                "date": r["date"],
                "y10":    (round(float(pd.to_numeric(r.get("y10"), errors="coerce")), 3) if "y10" in r.index and pd.notna(r.get("y10")) else None),
                "y3m":    (round(float(pd.to_numeric(r.get("y3m"), errors="coerce")), 3) if "y3m" in r.index and pd.notna(r.get("y3m")) else None),
                "spread": (round(sp, 3) if sp is not None else None),
                "inverted": sp is not None and sp < 0,
            })

    return {
        "available": True,
        "vix_signal": signals["vix_signal"],
        "inversion_signal": signals["inversion_signal"],
        "any_signal": signals.get("any_signal", False),
        "signals": signals["signals"],
        "vix_value": round(signals["vix_value"], 2),
        "vix_threshold": round(vix_thr, 2),
        "vix_pct_rank": signals.get("vix_pct_rank", 50.0),
        "spread": signals["spread"],
        "inversion_days": signals["inversion_days"],
        "vix_chart": vix_chart,
        "vix_table": vix_table,
        "yield_chart": yield_chart,
        "yield_table": yield_table,
    }


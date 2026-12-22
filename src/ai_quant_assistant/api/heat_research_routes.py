"""Read-only quality, archive recovery drill, and Phase 07-09 research routes."""

from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, StrictBool

from ai_quant_assistant.providers.market_heat import SHANGHAI
from ai_quant_assistant.research.heat_quality import (
    CANDIDATE_SOURCES,
    FIELD_DICTIONARY,
    SCHEDULE_TEMPLATES,
    compute_quality,
)


class ConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: StrictBool


def load_open_days(database, start_day: str, end_day: str) -> list[str] | None:
    """Return SSE open trading dates from local DuckDB, or None when calendar is unavailable."""
    if not database or not getattr(database, "path", None) or not database.path.exists():
        return None
    try:
        with database.connect(read_only=True) as conn:
            rows = conn.execute(
                """SELECT trade_date FROM trading_calendar
                   WHERE exchange='SSE' AND is_open
                   AND source NOT LIKE 'fixture%'
                   AND trade_date BETWEEN ? AND ?
                   ORDER BY trade_date""",
                [start_day, end_day],
            ).fetchall()
    except Exception:
        return None
    if not rows:
        return None
    return [r[0].isoformat() for r in rows]


def heat_research_router(store, templates, version, actor, demo_bundle):
    router = APIRouter(tags=["market-heat-research"])

    @router.get("/market/heat/quality", include_in_schema=False)
    def quality_page(request: Request, demo: bool = False, day: str = ""):
        return templates.TemplateResponse(
            request=request,
            name="heat-quality.html",
            context={"username": actor, "asset_version": version, "demo": demo, "day": day},
        )

    @router.get("/api/v1/market-heat/quality")
    def quality_report(
        request: Request,
        days: int = Query(30, ge=7, le=180),
        demo: bool = False,
    ):
        if demo:
            heat, _, _ = demo_bundle()
            all_days = sorted(heat)[-days:]
            # Deterministic mix showcasing complete, partial, and missing days.
            records = {}
            for idx, d in enumerate(all_days):
                if idx == len(all_days) - 2:
                    records[d] = dict(
                        status="partial",
                        version="v1",
                        source="模拟数据",
                        observed=d + "T15:35:00+08:00",
                        missing_fields=["炸板池", "涨停原因文本（暂无可靠源）"],
                        errors=["模拟炸板池超时"],
                        backfillable="近 30 个交易日可重试",
                    )
                elif idx == len(all_days) - 4:
                    records[d] = dict(
                        status="missing",
                        version=None,
                        source=None,
                        observed=None,
                        missing_fields=["全部必需数据"],
                        errors=["模拟当日未执行采集"],
                        backfillable="实时榜不可回补",
                    )
                else:
                    records[d] = dict(
                        status="complete",
                        version="v1",
                        source="模拟数据",
                        observed=d + "T15:32:00+08:00",
                        missing_fields=["涨停原因文本（暂无可靠源）"],
                        errors=[],
                        backfillable="已完成",
                    )
            summary = compute_quality(all_days, records)
            last_success = max(
                (
                    r["observed"]
                    for r in summary["rows"]
                    if r["status"] in ("complete", "partial") and r["observed"]
                ),
                default=None,
            )
            return dict(
                demo=True,
                last_success_at=last_success,
                field_dictionary=FIELD_DICTIONARY,
                schedule_templates=SCHEDULE_TEMPLATES,
                candidate_sources=CANDIDATE_SOURCES,
                **summary,
            )

        now = datetime.now(SHANGHAI)
        end_date = now.date() if now.hour >= 15 else (now.date() - timedelta(days=1))
        start_date = end_date - timedelta(days=max(days * 2, 30))
        open_days = load_open_days(
            getattr(request.app.state, "database", None),
            start_date.isoformat(),
            end_date.isoformat(),
        )
        expected = open_days[-days:] if open_days else None

        records = {}
        last_success = None
        known_days = set(store.dates()) | set(store.archive.dates("close"))
        for d in sorted(known_days):
            arch_meta = store.archive.read_meta(d, "close")
            if arch_meta:
                records[d] = dict(
                    status=arch_meta.get("status", "partial"),
                    version=arch_meta.get("version"),
                    source=arch_meta.get("source"),
                    observed=arch_meta.get("observed"),
                    missing_fields=arch_meta.get("missing_fields") or [],
                    errors=arch_meta.get("warnings") or [],
                    backfillable="实时榜不可回补，其余可按来源保留期补采",
                )
            elif store.path(d).exists():
                v1_meta, _ = store.rows(d)
                has_sent = store.sentiment.path(d).exists()
                missing = ["涨停/跌停明细归档（旧版 v1）"]
                if not has_sent:
                    missing.append("炸板池与昨日涨停池（旧版 v1）")
                records[d] = dict(
                    status="partial",
                    version="legacy-v1",
                    source=v1_meta.get("source"),
                    observed=v1_meta.get("observed"),
                    missing_fields=missing,
                    errors=v1_meta.get("warnings") or [],
                    backfillable="旧版快照保持不变，后续交易日自动生成完整归档",
                )
            obs = records.get(d, {}).get("observed")
            if obs and (last_success is None or obs > last_success):
                last_success = obs

        summary = compute_quality(expected, records)
        return dict(
            demo=False,
            last_success_at=last_success,
            field_dictionary=FIELD_DICTIONARY,
            schedule_templates=SCHEDULE_TEMPLATES,
            candidate_sources=CANDIDATE_SOURCES,
            **summary,
        )

    @router.post("/api/v1/market-heat/quality/restore-drill")
    def restore_drill(body: ConfirmBody, demo: bool = False):
        if demo or not body.confirm:
            raise HTTPException(422, "请在正式页面确认隔离恢复校验")
        return store.archive.restore_drill()

    return router

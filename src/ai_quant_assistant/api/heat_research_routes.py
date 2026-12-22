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

    def _load_relay_day(day: str, *, demo: bool, demo_heat, demo_sent) -> dict | None:
        if demo:
            if day not in demo_heat:
                return None
            _, rows_map = demo_heat[day]
            _, srow = demo_sent[day]
            stocks = {
                k: dict(name=v["name"], change=v["change"], trade_status="trading")
                for k, v in rows_map.items()
                if v["kind"] == "stock"
            }
            up_meta = {}
            for code, um in (srow.get("up_meta") or {}).items():
                amt = rows_map.get(code, {}).get("amount") or 1e8
                up_meta[code] = {
                    **um,
                    "open_count": um.get("zbc", 0),
                    "seal_amount": round(amt * 0.08, 2),
                    "seal_unit": "元",
                }
            up = {c: v["lbc"] for c, v in up_meta.items() if v.get("lbc")}
            zb = {
                c: {**v, "open_count": v.get("zbc", 1)} for c, v in (srow.get("zb") or {}).items()
            }
            down = set(srow.get("down_codes") or ())
            return dict(stocks=stocks, up=up, up_meta=up_meta, zb=zb, down=down)

        arch_path = store.archive.latest_path(day, "close")
        if arch_path:
            rows = store.archive.read_rows(
                day,
                channel="close",
                columns=[
                    "code",
                    "name",
                    "change",
                    "trade_status",
                    "limit_status",
                    "lbc",
                    "fbt",
                    "lbt",
                    "open_count",
                    "seal_amount",
                    "seal_unit",
                ],
                path=arch_path,
            )
            stocks = {}
            up = {}
            up_meta = {}
            zb = {}
            down = set()
            for r in rows:
                c = r["code"]
                if r.get("change") is not None or r.get("trade_status") == "suspended":
                    stocks[c] = dict(
                        name=r.get("name") or c,
                        change=r.get("change"),
                        trade_status=r.get("trade_status") or "trading",
                    )
                ls = r.get("limit_status")
                if ls == "limit_up" and r.get("lbc"):
                    up[c] = r["lbc"]
                    up_meta[c] = dict(
                        lbc=r["lbc"],
                        fbt=r.get("fbt"),
                        lbt=r.get("lbt"),
                        open_count=r.get("open_count"),
                        seal_amount=r.get("seal_amount"),
                        seal_unit=r.get("seal_unit"),
                    )
                elif ls == "broken":
                    zb[c] = dict(fbt=r.get("fbt"), open_count=r.get("open_count"))
                elif ls == "limit_down":
                    down.add(c)
            meta = store.archive.read_meta(day, "close", arch_path) or {}
            req_missing = set(meta.get("required_missing") or ())
            return dict(
                stocks=stocks,
                up=None if "涨停池" in req_missing else up,
                up_meta=up_meta,
                zb=None if "炸板池" in req_missing else zb,
                down=None if "跌停池" in req_missing else down,
            )

        if day not in store.dates():
            return None
        _, rows = store.rows(day)
        stocks = {
            r["key"]: dict(name=r["name"], change=r["change"], trade_status="trading")
            for r in rows
            if r["kind"] == "stock"
        }
        up = up_meta = zb = down = None
        if day in store.sentiment.dates():
            _, srow = store.sentiment.read(day)
            raw_um = srow.get("up_meta")
            if raw_um is not None:
                up_meta = {
                    c: {**v, "open_count": v.get("open_count", v.get("zbc"))}
                    for c, v in raw_um.items()
                }
                up = {c: v["lbc"] for c, v in up_meta.items() if v.get("lbc")}
            raw_zb = srow.get("zb")
            if raw_zb is not None:
                zb = {
                    c: {**v, "open_count": v.get("open_count", v.get("zbc"))}
                    for c, v in raw_zb.items()
                }
            raw_dn = srow.get("down_codes")
            if raw_dn is not None:
                down = set(raw_dn)
        return dict(stocks=stocks, up=up, up_meta=up_meta or {}, zb=zb, down=down)

    @router.get("/market/heat/relay", include_in_schema=False)
    def relay_page(request: Request, demo: bool = False, day: str = ""):
        return templates.TemplateResponse(
            request=request,
            name="heat-relay.html",
            context={"username": actor, "asset_version": version, "demo": demo, "day": day},
        )

    @router.get("/api/v1/market-heat/relay")
    def relay_api(
        request: Request,
        day: str | None = None,
        days: int = Query(90, ge=7, le=180),
        demo: bool = False,
    ):
        from ai_quant_assistant.research.heat_relay import compute_relay

        demo_heat, _, demo_sent = demo_bundle() if demo else ({}, {}, {})
        available = (
            sorted(demo_heat)
            if demo
            else sorted(set(store.dates()) | set(store.archive.dates("close")))
        )
        if not available:
            return dict(
                demo=demo,
                dates=[],
                date=None,
                prev_date=None,
                note="暂无本地快照，交易日收盘更新后即可查看短线接力。",
                promotions={},
                ladder=[],
                fates=[],
                fate_counts={},
                groups=[],
                yesterday_zt_summary={},
                limit_down_continuation={},
                seal_quality={},
                history=[],
            )
        selected = day if day else available[-1]
        if selected not in available:
            raise HTTPException(404, "该日没有本地快照")

        if demo:
            open_days = available
        else:
            open_days = load_open_days(
                getattr(request.app.state, "database", None),
                available[0],
                selected,
            )

        def prev_trading_day(target: str) -> str | None:
            if open_days and target in open_days:
                idx = open_days.index(target)
                return open_days[idx - 1] if idx > 0 else None
            return None

        window = [d for d in available if d <= selected][-days:]
        loaded: dict[str, dict | None] = {}

        def get_day(d: str | None) -> dict | None:
            if not d:
                return None
            if d not in loaded:
                loaded[d] = _load_relay_day(d, demo=demo, demo_heat=demo_heat, demo_sent=demo_sent)
            return loaded[d]

        history = []
        current_result = None
        for d in window:
            pd = prev_trading_day(d)
            res = compute_relay(d, pd, get_day(d), get_day(pd))
            history.append(
                dict(
                    date=d,
                    one_to_two=res["promotions"]["one_to_two"]["rate"],
                    two_to_three=res["promotions"]["two_to_three"]["rate"],
                    high_promotion=res["promotions"]["high_promotion"]["rate"],
                    yzt_median=res["yesterday_zt_summary"]["median"],
                )
            )
            if d == selected:
                current_result = res

        note = None
        if not demo and open_days is None:
            note = "本地交易日历未覆盖，无法确认相邻上一交易日，晋级率已留空。"
        elif current_result and not current_result["can_compare"]:
            note = "缺少相邻上一交易日或涨停池，晋级率与昨日去向暂不可计算。"
        return dict(demo=demo, dates=available, note=note, history=history, **current_result)

    return router

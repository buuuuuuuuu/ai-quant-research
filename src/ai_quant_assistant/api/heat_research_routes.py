"""Read-only quality, archive recovery drill, backup, retry, and schedule routes (Phase 06)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from ai_quant_assistant.providers.market_heat import SHANGHAI
from ai_quant_assistant.research.heat_quality import (
    CANDIDATE_SOURCES,
    FIELD_DICTIONARY,
    compute_quality,
    filter_due_days,
)


class ConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: StrictBool


class RestoreDrillBody(ConfirmBody):
    backup_id: str | None = None


class RetryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: StrictBool
    day: str | None = None
    allow_network: StrictBool = False


class ScheduleUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: StrictBool
    enabled: StrictBool | None = None
    time: str | None = None
    max_retries: int | None = Field(default=None, ge=0, le=5)
    timeout_seconds: int | None = Field(default=None, ge=1, le=1800)
    channels: dict[str, StrictBool] | None = None


def load_open_days_verified(
    database, start_day: str, end_day: str
) -> tuple[list[str] | None, bool]:
    """Return (open_days, is_contiguous) verifying `previous_open_date` and `session_no` chains."""
    if not database or not getattr(database, "path", None) or not database.path.exists():
        return None, False
    try:
        with database.connect(read_only=True) as conn:
            rows = conn.execute(
                """SELECT trade_date, previous_open_date, session_no FROM trading_calendar
                   WHERE exchange='SSE' AND is_open
                   AND source NOT LIKE 'fixture%'
                   AND trade_date BETWEEN ? AND ?
                   ORDER BY trade_date""",
                [start_day, end_day],
            ).fetchall()
    except Exception:
        return None, False
    if not rows:
        return None, False
    days: list[str] = []
    contiguous = True
    for idx, (tdate, prev_open, sess_no) in enumerate(rows):
        dstr = tdate.isoformat()
        if idx > 0:
            prev_tdate, _, prev_sess = rows[idx - 1]
            if prev_open is not None and prev_open != prev_tdate:
                contiguous = False
            if sess_no is not None and prev_sess is not None and sess_no != prev_sess + 1:
                contiguous = False
        days.append(dstr)
    return days, contiguous


def load_open_days(database, start_day: str, end_day: str) -> list[str] | None:
    """Return SSE open trading dates from local DuckDB, or None when calendar is unavailable."""
    days, _ = load_open_days_verified(database, start_day, end_day)
    return days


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
            records = {}
            for idx, d in enumerate(all_days):
                if idx == len(all_days) - 2:
                    records[d] = dict(
                        status="partial",
                        version="v1",
                        source="模拟数据",
                        observed=d + "T15:35:00+08:00",
                        market_time=d + "T15:00:00+08:00",
                        fetched_at=d + "T15:35:00+08:00",
                        available_at=d + "T15:35:00+08:00",
                        published_at=d + "T15:35:02+08:00",
                        missing_fields=["炸板池", "涨停原因文本（暂无可靠源）"],
                        required_missing=["炸板池"],
                        conflict_count=0,
                        conflicts=[],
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
                        required_missing=["全部必需数据"],
                        errors=["模拟当日未执行采集"],
                        backfillable="实时榜不可回补",
                    )
                else:
                    records[d] = dict(
                        status="complete",
                        version="v1",
                        source="模拟数据",
                        observed=d + "T15:32:00+08:00",
                        market_time=d + "T15:00:00+08:00",
                        fetched_at=d + "T15:32:00+08:00",
                        available_at=d + "T15:32:00+08:00",
                        published_at=d + "T15:32:02+08:00",
                        missing_fields=["涨停原因文本（暂无可靠源）"],
                        required_missing=[],
                        conflict_count=0,
                        conflicts=[],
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
                archive_failures=[],
                field_dictionary=FIELD_DICTIONARY,
                schedule_templates=store.schedules.list_tasks(),
                candidate_sources=CANDIDATE_SOURCES,
                **summary,
            )

        now = datetime.now(SHANGHAI)
        end_date = now.date()
        start_date = end_date - timedelta(days=max(days * 2, 30))
        open_days, cal_ok = load_open_days_verified(
            getattr(request.app.state, "database", None),
            start_date.isoformat(),
            end_date.isoformat(),
        )
        tasks = store.schedules.list_tasks()
        task_map = {t["code"]: t for t in tasks}
        close_task = task_map.get("archive_close") or {}
        opinion_task = task_map.get("live_opinion") or {}
        close_due = close_task.get("time") or "15:30"
        opinion_due = opinion_task.get("time") or "22:00"
        opinion_channels = [
            ch for ch, on in (opinion_task.get("channels") or {}).items() if on is True
        ]

        due_days = (
            filter_due_days(
                open_days,
                now=now,
                due_hhmm=close_due,
                enabled_at=close_task.get("enabled_at"),
            )
            if (open_days is not None and cal_ok)
            else None
        )
        expected = due_days[-days:] if due_days is not None else None
        natural_days = [
            (end_date - timedelta(days=offset)).isoformat() for offset in range(days - 1, -1, -1)
        ]

        source_meta = {
            code: {
                "enabled": True,
                "enabled_at": close_task.get("enabled_at"),
                "due_time": close_due,
                "calendar": "trading_days",
            }
            for code in ("stocks", "zt_pool", "dt_pool", "zb_pool", "yesterday_zt")
        }
        source_meta["live_opinion"] = {
            "enabled": bool(opinion_task.get("enabled")),
            "enabled_at": opinion_task.get("enabled_at"),
            "due_time": opinion_due,
            "calendar": "natural_days",
        }

        records = {}
        last_success = None
        known_days = set(store.dates()) | set(store.archive.dates("close"))
        # Read REAL persisted live opinion records (P1-1).
        from ai_quant_assistant.storage.live_opinion import LiveOpinionStore

        live_store = LiveOpinionStore(store)
        live_days = set()
        for ch_name in ("vote", "forum", "snowball"):
            ch_dir = store.root.parent / "market-opinion-live-v1" / ch_name
            if ch_dir.exists():
                for p in ch_dir.glob("????-??-??.parquet"):
                    live_days.add(p.stem)
        known_days |= live_days

        failures_by_day: dict[str, list[str]] = {}
        all_failures = store.archive.read_failures()
        for item in all_failures:
            failures_by_day.setdefault(item.get("date", ""), []).append(
                f"{item.get('stage', 'archive')}: {item.get('reason', '')}"
            )

        for d in sorted(known_days):
            arch_meta = store.archive.read_meta(d, "close")
            day_errs = failures_by_day.get(d, [])
            # Real live opinion status for day `d`.
            live_status = None
            if d in live_days:
                try:
                    live_rec = live_store.read(d)
                    check_chs = opinion_channels or ["vote", "forum", "snowball"]
                    statuses = [(live_rec.get(ch) or {}).get("status") for ch in check_chs]
                    if all(st == "ready" for st in statuses):
                        live_status = "ready"
                    elif any(st in ("ready", "partial") for st in statuses):
                        live_status = "partial"
                except Exception:
                    live_status = "partial"

            if arch_meta:
                records[d] = dict(
                    status=arch_meta.get("status", "partial"),
                    version=arch_meta.get("version"),
                    source=arch_meta.get("source"),
                    observed=arch_meta.get("fetched_at") or arch_meta.get("observed"),
                    market_time=arch_meta.get("market_time"),
                    fetched_at=arch_meta.get("fetched_at") or arch_meta.get("observed"),
                    available_at=arch_meta.get("available_at"),
                    published_at=arch_meta.get("published_at"),
                    missing_fields=arch_meta.get("missing_fields") or [],
                    required_missing=arch_meta.get("required_missing") or [],
                    conflict_count=int(arch_meta.get("conflict_count") or 0),
                    conflicts=arch_meta.get("conflicts") or [],
                    errors=list(arch_meta.get("warnings") or []) + day_errs,
                    backfillable="实时榜不可回补，其余可按来源保留期补采",
                    live_opinion_status=live_status,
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
                    fetched_at=v1_meta.get("observed"),
                    available_at=v1_meta.get("observed"),
                    missing_fields=missing,
                    required_missing=missing,
                    errors=list(v1_meta.get("warnings") or []) + day_errs,
                    backfillable="旧版快照保持不变，可使用缺项修复生成独立归档版本",
                    live_opinion_status=live_status,
                )
            elif d in live_days:
                records[d] = dict(
                    status="missing",
                    missing_fields=["全部必需收盘数据"],
                    required_missing=["全部必需收盘数据"],
                    live_opinion_status=live_status,
                )
            obs = records.get(d, {}).get("observed")
            if obs and (last_success is None or obs > last_success):
                last_success = obs

        summary = compute_quality(
            expected,
            records,
            source_meta=source_meta,
            natural_days=natural_days,
            now=now,
        )
        return dict(
            demo=False,
            last_success_at=last_success,
            archive_failures=all_failures[-20:],
            backups=store.archive.list_backups()[:10],
            field_dictionary=FIELD_DICTIONARY,
            schedule_templates=tasks,
            candidate_sources=CANDIDATE_SOURCES,
            **summary,
        )

    @router.post("/api/v1/market-heat/quality/restore-drill")
    def restore_drill(body: RestoreDrillBody, demo: bool = False):
        if demo or not body.confirm:
            raise HTTPException(422, "请在正式页面确认隔离恢复校验")
        return store.archive.restore_drill(backup_id=body.backup_id)

    @router.post("/api/v1/market-heat/quality/backup")
    def backup_archive(body: ConfirmBody, demo: bool = False):
        if demo or not body.confirm:
            raise HTTPException(422, "请在正式页面确认执行归档增量备份")
        return store.archive.backup_archive()

    @router.post("/api/v1/market-heat/quality/retry-missing")
    def retry_missing(body: RetryBody, demo: bool = False):
        if demo or not body.confirm:
            raise HTTPException(422, "请在正式页面确认执行缺项重试")
        target = body.day or datetime.now(SHANGHAI).date().isoformat()
        try:
            return store.repair_archive(target, allow_network_missing=bool(body.allow_network))
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    @router.get("/api/v1/market-heat/quality/schedules")
    def list_schedules():
        return {"tasks": store.schedules.list_tasks()}

    @router.post("/api/v1/market-heat/quality/schedules/run-due")
    def run_due_schedules(request: Request, body: ConfirmBody, demo: bool = False):
        if demo or not body.confirm:
            raise HTTPException(422, "请在正式页面确认执行当前到期的归档调度任务")
        from ai_quant_assistant.storage.heat_schedule import build_schedule_handlers
        from ai_quant_assistant.storage.live_opinion import LiveOpinionStore

        now = datetime.now(SHANGHAI)
        today = now.date().isoformat()
        open_days, cal_ok = load_open_days_verified(
            getattr(request.app.state, "database", None), today, today
        )
        is_trading = (today in open_days) if (open_days is not None and cal_ok) else None
        live = LiveOpinionStore(store)
        results = store.schedules.tick(
            now=now,
            is_trading_day=is_trading,
            handlers=build_schedule_handlers(store, live_opinion=live),
        )
        return {
            "date": today,
            "is_trading_day": is_trading,
            "executed_count": len(results),
            "results": results,
        }

    @router.post("/api/v1/market-heat/quality/schedules/{code}")
    def update_schedule(code: str, body: ScheduleUpdateBody, demo: bool = False):
        if demo or not body.confirm:
            raise HTTPException(422, "请在正式页面确认修改归档调度配置")
        try:
            task = store.schedules.update_task(
                code,
                enabled=body.enabled,
                run_time=body.time,
                max_retries=body.max_retries,
                timeout_seconds=body.timeout_seconds,
                channels=body.channels,
            )
            return {"task": task}
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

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
                    "pool_memberships",
                    "conflict_flags",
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
            conflicts = {}
            for r in rows:
                c = r["code"]
                if r.get("change") is not None or r.get("trade_status") == "suspended":
                    stocks[c] = dict(
                        name=r.get("name") or c,
                        change=r.get("change"),
                        trade_status=r.get("trade_status") or "trading",
                    )
                ls = r.get("limit_status")
                raw_pools = set((r.get("pool_memberships") or "").split(",")) - {""}
                raw_flags = r.get("conflict_flags")
                if raw_flags:
                    try:
                        parsed = (
                            json.loads(raw_flags) if isinstance(raw_flags, str) else list(raw_flags)
                        )
                    except (TypeError, ValueError):
                        parsed = ["pool_conflict"]
                    if parsed:
                        conflicts[c] = parsed
                if ls == "limit_up" or "up" in raw_pools:
                    if r.get("lbc"):
                        up[c] = r["lbc"]
                    up_meta[c] = dict(
                        lbc=r.get("lbc"),
                        fbt=r.get("fbt"),
                        lbt=r.get("lbt"),
                        open_count=r.get("open_count"),
                        seal_amount=r.get("seal_amount"),
                        seal_unit=r.get("seal_unit"),
                    )
                if ls == "broken" or "zb" in raw_pools:
                    zb[c] = dict(fbt=r.get("fbt"), open_count=r.get("open_count"))
                if ls == "limit_down" or "down" in raw_pools:
                    down.add(c)
            meta = store.archive.read_meta(day, "close", arch_path) or {}
            req_missing = set(meta.get("required_missing") or ())
            return dict(
                stocks=stocks,
                up=None if "涨停池" in req_missing else up,
                up_meta=up_meta,
                zb=None if "炸板池" in req_missing else zb,
                down=None if "跌停池" in req_missing else down,
                conflicts=conflicts,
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
                conflict_evidence=[],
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
            open_days, cal_ok = available, True
        else:
            open_days, cal_ok = load_open_days_verified(
                getattr(request.app.state, "database", None),
                available[0],
                selected,
            )
        cal_verified = bool(open_days and cal_ok and selected in open_days)

        def prev_trading_day(target: str) -> str | None:
            if not cal_verified or not open_days or target not in open_days:
                return None
            idx = open_days.index(target)
            return open_days[idx - 1] if idx > 0 else None

        # Strictly align window to trading calendar dates so missing sessions stay empty!
        if cal_verified and open_days:
            window = [d for d in open_days if d <= selected][-days:]
        else:
            window = [d for d in available if d <= selected][-days:]
        if selected not in window:
            window.append(selected)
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
            day_data = get_day(d)
            if day_data is None and d != selected:
                history.append(
                    dict(
                        date=d,
                        one_to_two=None,
                        two_to_three=None,
                        high_promotion=None,
                        yzt_median=None,
                        missing=True,
                    )
                )
                continue
            pd = prev_trading_day(d)
            res = compute_relay(d, pd, day_data, get_day(pd))
            history.append(
                dict(
                    date=d,
                    one_to_two=res["promotions"]["one_to_two"]["rate"],
                    two_to_three=res["promotions"]["two_to_three"]["rate"],
                    high_promotion=res["promotions"]["high_promotion"]["rate"],
                    yzt_median=res["yesterday_zt_summary"]["median"],
                    missing=False,
                )
            )
            if d == selected:
                current_result = res

        # Defensive guarantee: never unpack None even if selected fell outside calendar tail!
        if current_result is None:
            current_result = compute_relay(selected, None, get_day(selected), None)

        note = None
        if not demo and not cal_verified:
            note = "本地交易日历缺失或存在断链，无法证明相邻交易日连续性，晋级率已暂停输出。"
        elif current_result.get("conflict_evidence"):
            note = f"检测到 {len(current_result['conflict_evidence'])} 条跨池冲突证据，受影响档位已暂停输出确定比例。"
        elif not current_result["can_compare"]:
            note = "缺少相邻上一交易日或涨停池，晋级率与昨日去向暂不可计算。"
        return dict(
            demo=demo,
            dates=available,
            calendar_verified=cal_verified,
            note=note,
            history=history,
            **current_result,
        )

    return router

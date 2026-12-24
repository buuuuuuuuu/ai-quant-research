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
            prev_ok = prev_open is not None and prev_open == prev_tdate
            sess_ok = sess_no is not None and prev_sess is not None and sess_no == prev_sess + 1
            if not (prev_ok or sess_ok):
                contiguous = False
            elif prev_open is not None and prev_open != prev_tdate:
                contiguous = False
            elif sess_no is not None and prev_sess is not None and sess_no != prev_sess + 1:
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
        live_days = set(live_store.dates())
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
                    srcs = live_store.sources(d)
                    check_chs = opinion_channels or ["vote", "forum", "snowball"]
                    statuses = [(srcs.get(ch) or {}).get("status") for ch in check_chs]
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
                    **(
                        {
                            "missing_codes": list(arch_meta.get("missing_codes") or []),
                            "required_missing_codes": list(
                                arch_meta.get("required_missing_codes") or []
                            ),
                        }
                        if (
                            "missing_codes" in arch_meta
                            or "required_missing_codes" in arch_meta
                        )
                        else {}
                    ),
                    missing_fields=arch_meta.get("missing_fields") or [],
                    required_missing=arch_meta.get("required_missing") or [],
                    conflict_count=int(arch_meta.get("conflict_count") or 0),
                    conflicts=arch_meta.get("conflicts") or [],
                    errors=list(arch_meta.get("warnings") or []) + day_errs,
                    backfillable="实时榜不可回补，其余可按来源保留期补采",
                    live_opinion_status=live_status,
                )
            elif store.path(d).exists():
                v1_meta, v1_rows = store.rows(d)
                has_stocks = any(r.get("kind") == "stock" for r in v1_rows)
                has_sent = store.sentiment.path(d).exists()
                srow: dict = {}
                if has_sent:
                    try:
                        _, srow = store.sentiment.read(d)
                    except Exception:
                        srow = {}
                # Structured reconciliation against what legacy-v1 actually persists on disk:
                # market-heat-v1 lacks per-stock close price & trade_status;
                # market-sentiment-v1 persists up_meta, zb, down_codes (codes only, no detail),
                # and aggregate yesterday_zt_change (no raw yesterday_zt pool).
                miss_codes: list[str] = []
                miss_labels: list[str] = []
                if not has_stocks:
                    miss_codes.append("stocks")
                    miss_labels.append("全市场行情")
                else:
                    miss_codes.extend(["close_price", "trade_status"])
                    miss_labels.extend(["个股收盘价（旧版 v1 未落盘）", "交易状态（旧版 v1 未落盘）"])
                if not has_sent or srow.get("up_meta") is None:
                    miss_codes.append("zt_pool")
                    miss_labels.append("涨停池（旧版 v1 缺失）")
                if not has_sent or srow.get("down_codes") is None:
                    miss_codes.append("dt_pool")
                    miss_labels.append("跌停池（旧版 v1 缺失）")
                else:
                    miss_codes.append("dt_detail")
                    miss_labels.append("跌停明细字段（旧版 v1 仅保存代码）")
                if not has_sent or srow.get("zb") is None:
                    miss_codes.append("zb_pool")
                    miss_labels.append("炸板池（旧版 v1 缺失）")
                miss_codes.append("yesterday_zt")
                miss_labels.append("昨日涨停池明细（旧版 v1 仅保存均值）")
                records[d] = dict(
                    status="partial",
                    version="legacy-v1",
                    source=v1_meta.get("source"),
                    observed=v1_meta.get("observed"),
                    fetched_at=v1_meta.get("observed"),
                    available_at=v1_meta.get("observed"),
                    missing_codes=miss_codes,
                    required_missing_codes=list(miss_codes),
                    missing_fields=miss_labels,
                    required_missing=miss_labels,
                    errors=list(v1_meta.get("warnings") or []) + day_errs,
                    backfillable="旧版快照保持不变，可使用缺项修复生成独立归档版本",
                    live_opinion_status=live_status,
                )
            elif d in live_days:
                records[d] = dict(
                    status="missing",
                    missing_codes=["all_required"],
                    required_missing_codes=["all_required"],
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

    @router.get("/api/v1/market-heat/quality/archive-audit")
    def archive_audit(
        request: Request,
        days: int = Query(30, ge=5, le=180),
        demo: bool = False,
    ):
        if demo:
            return {
                "demo": True,
                "calendar_known": True,
                "checked_days": 0,
                "summary": {
                    "complete": 0,
                    "partial_repairable": 0,
                    "partial_unrecoverable": 0,
                    "missing": 0,
                },
                "required_domains": [
                    "stocks",
                    "trade_status",
                    "zt_pool",
                    "dt_pool",
                    "zb_pool",
                    "yesterday_zt",
                ],
                "days": [],
            }
        now = datetime.now(SHANGHAI)
        end_date = now.date()
        start_date = end_date - timedelta(days=days * 2 + 10)
        open_days, cal_ok = load_open_days_verified(
            getattr(request.app.state, "database", None),
            start_date.isoformat(),
            end_date.isoformat(),
        )
        cal_known = bool(open_days is not None and cal_ok)
        if cal_known:
            close_task = next(
                (t for t in store.schedules.list_tasks() if t.get("code") == "archive_close"),
                {},
            )
            due_days = filter_due_days(
                open_days,
                now=now,
                due_hhmm=close_task.get("time") or "15:30",
                enabled_at=close_task.get("enabled_at"),
            )
            expected = due_days[-days:]
        else:
            expected = None
        return {
            "demo": False,
            **store.archive.audit_archive_completeness(
                days=expected,
                heat_store=store,
                calendar_known=cal_known,
            ),
        }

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
                    "in_universe",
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
                # Distinguish real market quotes from pool-only supplementary records.
                if r.get("in_universe") is not False and (
                    r.get("change") is not None or r.get("trade_status") == "suspended"
                ):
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
            from ai_quant_assistant.research.heat_quality import resolve_missing_codes

            meta = store.archive.read_meta(day, "close", arch_path) or {}
            miss_codes = resolve_missing_codes(meta) if meta else set()
            return dict(
                stocks=stocks,
                up=None if "zt_pool" in miss_codes else up,
                up_meta=up_meta,
                zb=None if "zb_pool" in miss_codes else zb,
                down=None if "dt_pool" in miss_codes else down,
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
                anomaly_evidence=[],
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
            ppd = prev_trading_day(pd) if pd else None
            res = compute_relay(d, pd, day_data, get_day(pd), prev_prev=get_day(ppd))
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
        elif current_result.get("yesterday_zt_summary", {}).get("discrepancy_note"):
            note = current_result["yesterday_zt_summary"]["discrepancy_note"]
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

    def _breadth_demo_panel():
        from datetime import date as _date
        from datetime import timedelta as _td
        from functools import lru_cache
        from math import sin as _sin

        @lru_cache(maxsize=1)
        def _build():
            days = []
            cur = _date(2025, 11, 1)
            while len(days) < 270:
                if cur.weekday() < 5:
                    days.append(cur.isoformat())
                cur += _td(days=1)
            industries = ["电子", "机械", "医药", "银行"]
            codes = [f"{600000 + i:06d}" for i in range(1, 25)]
            closes = {c: [] for c in codes}
            bench = []
            for t in range(len(days)):
                b = round(0.8 * _sin(t / 7) + (0.6 if t % 9 == 0 else 0.0), 2)
                bench.append(b)
                for idx, c in enumerate(codes):
                    if idx == 23 and t < 255:
                        closes[c].append(None)  # simulate recent IPO with insufficient history
                        continue
                    drift = (idx % 5 - 2) * 0.06
                    val = (
                        20.0
                        + idx * 0.8
                        + 3.5 * _sin(t / 13 + idx * 0.7)
                        + 1.4 * _sin(t / 4 + idx * 0.3)
                        + drift * t * 0.25
                    )
                    # Create a clean index-up / median-down divergence on every 9th day.
                    if t % 9 == 0 and idx >= 4:
                        val -= 0.75
                    closes[c].append(round(max(1.0, val), 2))
            return days, codes, industries, closes, bench

        return _build()

    @router.get("/market/heat/breadth", include_in_schema=False)
    def breadth_page(request: Request, demo: bool = False, day: str = ""):
        return templates.TemplateResponse(
            request=request,
            name="heat-breadth.html",
            context={"username": actor, "asset_version": version, "demo": demo, "day": day},
        )

    @router.get("/api/v1/market-heat/breadth")
    def breadth_api(
        request: Request,
        day: str | None = None,
        days: int = Query(90, ge=7, le=180),
        demo: bool = False,
    ):
        from ai_quant_assistant.research.heat_breadth import compute_breadth

        if demo:
            all_days, codes, industries, closes, bench = _breadth_demo_panel()
            selected = day if day else all_days[-1]
            if selected not in all_days:
                raise HTTPException(404, "该日没有模拟数据")
            end_idx = all_days.index(selected)
            start_idx = max(0, end_idx - days + 1)
            history = []
            current = None
            for i in range(start_idx, end_idx + 1):
                uni = []
                for idx, c in enumerate(codes):
                    c_now = closes[c][i]
                    c_prev = closes[c][i - 1] if i > 0 else None
                    chg = round((c_now / c_prev - 1) * 100, 2) if (c_now and c_prev) else None
                    uni.append(
                        dict(
                            code=c,
                            name=f"{'ST' if idx == 1 else ''}{industries[idx % 4]}{idx + 1}",
                            industry=industries[idx % 4],
                            change=chg,
                            trade_status="trading" if c_now is not None else "suspended",
                            is_st=(idx == 1),
                        )
                    )
                sub_closes = {c: closes[c][: i + 1] for c in codes}
                res = compute_breadth(
                    all_days[i],
                    uni,
                    sub_closes,
                    benchmark_change=bench[i],
                    price_basis="qfq（模拟）",
                    scope_note="模拟 24 只跨 4 行业样本（含 1 只次新股与 1 只 ST 股）",
                )
                history.append(
                    dict(
                        date=all_days[i],
                        ma20_rate=res["ma20"]["rate"],
                        ma60_rate=res["ma60"]["rate"],
                        benchmark_change=res["benchmark_change"],
                        median_change=res["median_change"],
                        index_up_median_down=res["index_up_median_down"],
                    )
                )
                if i == end_idx:
                    current = res
            return dict(
                demo=True,
                dates=all_days[-180:],
                note="模拟演示数据（含 270 个交易日以展示 252 日新高与指数/中位数背离）。",
                backfill_plan=dict(
                    price_basis="qfq（模拟）",
                    source="确定性模拟面板",
                    available_days=len(all_days),
                    note="模拟数据不连接上游。",
                ),
                history=history,
                **current,
            )

        # Real mode: read-only from local DuckDB Schema v23 (published_daily_bar JOIN security_master).
        from ai_quant_assistant.research.heat_breadth import (
            build_backfill_plan,
            compute_breadth_from_duckdb,
        )

        db = getattr(request.app.state, "database", None)
        avail_days: list[str] = []
        sec_count = 0
        if db and getattr(db, "path", None) and db.path.exists():
            try:
                with db.connect(read_only=True) as conn:
                    d_rows = conn.execute(
                        """SELECT DISTINCT trade_date FROM published_daily_bar
                           WHERE adjustment='qfq' ORDER BY trade_date"""
                    ).fetchall()
                    avail_days = [r[0].isoformat() for r in d_rows]
                    sec_count = int(
                        conn.execute("SELECT COUNT(*) FROM security_master").fetchone()[0]
                    )
            except Exception:
                avail_days = []

        if not avail_days:
            heat_days = store.dates()
            plan = build_backfill_plan(
                price_basis="qfq",
                source="本地 published_daily_bar（空）",
                available_days=0,
                security_count=sec_count,
                note="暂未发现本地前复权日线。请在数据中心或确认下方回补计划后按批次增量同步。",
            )
            if not heat_days:
                return dict(
                    demo=False,
                    dates=[],
                    date=None,
                    note="本地尚无可用 qfq 日线与收盘快照；请先在数据中心确认补齐历史日线。",
                    price_basis="qfq",
                    scope_note="无本地日线覆盖",
                    target_count=0,
                    benchmark_change=None,
                    median_change=None,
                    index_up_median_down=False,
                    ma20=dict(numerator=0, denominator=0, rate=None, coverage=None),
                    ma60=dict(numerator=0, denominator=0, rate=None, coverage=None),
                    high252=dict(count=0, denominator=0, rate=None, coverage=None),
                    low60=dict(count=0, denominator=0, rate=None, coverage=None),
                    advance=dict(numerator=0, denominator=0, rate=None, coverage=None),
                    industry_breadth=dict(up_count=0, total_count=0, rate=None, rows=[]),
                    excluded_reasons={},
                    samples=[],
                    history=[],
                    backfill_plan=plan,
                )
            selected = day if day else heat_days[-1]
            if selected not in heat_days:
                raise HTTPException(404, "该日没有本地快照")
            meta, rows = store.rows(selected)
            uni = [
                dict(
                    code=r["key"],
                    name=r["name"],
                    industry=None,
                    change=r["change"],
                    trade_status="trading",
                    is_st=("ST" in str(r["name"]).upper()),
                )
                for r in rows
                if r["kind"] == "stock"
            ]
            res = compute_breadth(
                selected,
                uni,
                {},
                benchmark_change=meta.get("benchmark"),
                price_basis="qfq（暂无长窗口）",
                scope_note="仅从当日 market-heat-v1 读取涨跌幅，缺少连续日线历史",
            )
            return dict(
                demo=False,
                dates=heat_days,
                note="当前本地尚无前复权历史日线（published_daily_bar 为空），MA20/MA60/新高/新低暂显示为空。",
                backfill_plan=build_backfill_plan(
                    price_basis="qfq",
                    source="market-heat-v1（仅当日涨跌幅）",
                    available_days=len(heat_days),
                    security_count=len(uni),
                    earliest_date=heat_days[0],
                    latest_date=heat_days[-1],
                ),
                history=[
                    dict(
                        date=selected,
                        ma20_rate=None,
                        ma60_rate=None,
                        benchmark_change=res["benchmark_change"],
                        median_change=res["median_change"],
                        index_up_median_down=res["index_up_median_down"],
                        missing=False,
                    )
                ],
                **res,
            )

        selected = day if day else avail_days[-1]
        if selected not in avail_days:
            raise HTTPException(404, "该日没有本地 qfq 日线")
        full_cal, cal_ok = load_open_days_verified(db, avail_days[0], selected)
        cal_verified = bool(full_cal and cal_ok and selected in full_cal)
        if cal_verified and full_cal:
            cal_days = [d for d in full_cal if d <= selected][-days:]
            eval_start = cal_days[0]
            # Look back 255 calendar open sessions before eval_start for MA60/252d high warm-up.
            prior_cal = [d for d in full_cal if d < eval_start]
            window_start = prior_cal[-255:][0] if prior_cal else eval_start
        else:
            eval_start = selected
            window_start = selected
            cal_days = [d for d in (full_cal or []) if d <= selected][-days:] or [selected]
        with db.connect(read_only=True) as conn:
            history, current = compute_breadth_from_duckdb(
                conn,
                selected,
                window_start,
                eval_start,
                calendar_days=cal_days,
                calendar_verified=cal_verified,
                include_samples=True,
            )
            from ai_quant_assistant.research.heat_breadth import inspect_backfill_coverage

            cov = inspect_backfill_coverage(
                conn,
                target_days=252,
                end_date=selected if day else None,
                today=datetime.now(SHANGHAI).date().isoformat(),
            )
        missing_cal = (
            len([d for d in cal_days if d not in set(avail_days)])
            if (cal_verified and cal_days)
            else None
        )
        plan = build_backfill_plan(
            price_basis="qfq",
            source="本地 published_daily_bar JOIN security_master",
            available_days=cov["available_days"],
            security_count=cov["security_count"],
            covered_security_count=cov["covered_security_count"],
            uncovered_security_count=cov["uncovered_security_count"],
            total_missing_bars=cov["total_missing_bars"],
            window_start=cov["window_start"],
            window_end=cov["window_end"],
            earliest_date=cov["earliest_date"],
            latest_date=cov["latest_date"],
            missing_calendar_days=missing_cal,
            mode="incremental",
        )
        from ai_quant_assistant.storage.heat_backfill import HeatBackfillStore
        from ai_quant_assistant.storage.operations import check_backfill_disk_budget

        bf_store = getattr(request.app.state, "heat_backfill_store", None)
        if bf_store is None:
            bf_store = HeatBackfillStore(store.root.parent / "market-archive-v1")
            request.app.state.heat_backfill_store = bf_store
        backfill_state = _apply_live_coverage_view(db, bf_store.read())
        bg_status = bf_store.background_status()
        if bg_status.get("state"):
            bg_status["state"] = _apply_live_coverage_view(db, bg_status["state"])
        db_bytes = (
            db.path.stat().st_size
            if (db and getattr(db, "path", None) and db.path.is_file())
            else 0
        )
        disk_budget = check_backfill_disk_budget(
            db.path.parent if (db and getattr(db, "path", None)) else store.root,
            estimated_disk_mb=float(plan.get("estimated_disk_mb") or 0.0),
            database_bytes=db_bytes,
            free_bytes_override=getattr(request.app.state, "disk_free_bytes_override", None),
        )
        plan["disk_budget"] = disk_budget
        if not cal_verified:
            note = "本地交易日历缺失、存在断链或缺少所选交易日，MA20/MA60/新高/新低及涨跌对比已暂停输出。"
        else:
            parts = [
                f"基于本地已发布前复权日线计算（已入库 {sec_count} 只证券，{len(avail_days)} 个交易日）。"
            ]
            if len(avail_days) < 252:
                parts.append("不足 252 日，新高窗口仍在积累中。")
            if current.get("coverage_note"):
                parts.append(current["coverage_note"])
            if current.get("benchmark_note"):
                parts.append(current["benchmark_note"])
            note = "".join(parts)
        return dict(
            demo=False,
            dates=avail_days[-180:],
            note=note,
            backfill_plan=plan,
            backfill_state=backfill_state,
            backfill_background_running=bg_status["background_running"],
            backfill_pause_requested=bg_status["pause_requested"],
            disk_budget=disk_budget,
            history=history,
            **current,
        )

    def _apply_live_coverage_view(db, state: dict) -> dict:
        if (
            db is None
            or not getattr(db, "path", None)
            or not db.path.is_file()
            or not isinstance(state, dict)
            or not state.get("confirmed")
            or not state.get("start_date")
            or not state.get("end_date")
        ):
            return state
        try:
            from datetime import datetime as _dt

            from ai_quant_assistant.providers.market_heat import SHANGHAI
            from ai_quant_assistant.research.heat_breadth import inspect_backfill_coverage

            with db.connect(read_only=True) as conn:
                cov = inspect_backfill_coverage(
                    conn,
                    target_days=int(state.get("target_days") or 252),
                    start_date=str(state["start_date"]),
                    end_date=str(state["end_date"]),
                    today=_dt.now(SHANGHAI).date().isoformat(),
                )
            uncov = max(0, int(cov.get("uncovered_security_count") or 0))
            out = dict(state)
            out["uncovered_security_count"] = uncov
            q_done = (
                int(out.get("pending_count") or 0) == 0
                and int(out.get("failed_count") or 0) == 0
                and int(out.get("failed_partition_count") or 0) == 0
            )
            out["queue_done"] = q_done
            out["all_covered"] = (
                q_done
                and int(out.get("exhausted_count") or 0) == 0
                and int(out.get("skipped_count") or 0) == 0
                and uncov == 0
            )
            if out.get("status") == "complete" and not out["all_covered"]:
                out["status"] = "partial"
            elif out.get("status") == "partial" and out["all_covered"]:
                out["status"] = "complete"
            return out
        except Exception:  # noqa: BLE001
            return state

    def _get_bf_store(request: Request):
        from ai_quant_assistant.storage.heat_backfill import HeatBackfillStore

        bf_store = getattr(request.app.state, "heat_backfill_store", None)
        if bf_store is None:
            bf_store = HeatBackfillStore(store.root.parent / "market-archive-v1")
            request.app.state.heat_backfill_store = bf_store
        return bf_store

    def _compute_disk_budget(request: Request, db, estimated_disk_mb: float) -> dict:
        from ai_quant_assistant.storage.operations import check_backfill_disk_budget

        db_bytes = (
            db.path.stat().st_size
            if (db and getattr(db, "path", None) and db.path.is_file())
            else 0
        )
        return check_backfill_disk_budget(
            db.path.parent if (db and getattr(db, "path", None)) else store.root,
            estimated_disk_mb=float(estimated_disk_mb or 0.0),
            database_bytes=db_bytes,
            free_bytes_override=getattr(request.app.state, "disk_free_bytes_override", None),
        )

    @router.get("/api/v1/market-heat/breadth/backfill")
    def breadth_backfill_status(request: Request):
        db = getattr(request.app.state, "database", None)
        return _apply_live_coverage_view(db, _get_bf_store(request).read())

    @router.get("/api/v1/market-heat/breadth/backfill/status")
    def breadth_backfill_background_status(request: Request):
        db = getattr(request.app.state, "database", None)
        bg = _get_bf_store(request).background_status()
        if bg.get("state"):
            bg["state"] = _apply_live_coverage_view(db, bg["state"])
        return bg

    @router.post("/api/v1/market-heat/breadth/backfill/pause")
    def breadth_backfill_pause(request: Request, body: dict | None = None, demo: bool = False):
        if demo:
            raise HTTPException(422, "模拟模式下不可暂停正式补齐任务")
        bf_store = _get_bf_store(request)
        state = bf_store.pause()
        return {"status": state["status"], "message": "已发送暂停信号，将在当前批次完成后停止。", "state": state}

    @router.post("/api/v1/market-heat/breadth/backfill")
    def breadth_backfill(request: Request, body: dict, demo: bool = False):
        if demo or not isinstance(body, dict) or body.get("confirm") is not True:
            raise HTTPException(422, "请在正式页面确认历史日线补齐计划")
        action = str(body.get("action") or "").strip().lower()
        bf_store = _get_bf_store(request)
        if action == "pause":
            state = bf_store.pause()
            return {"status": state["status"], "executed": False, "message": "已发送暂停信号，将在当前批次完成后停止。", "state": state}
        execute = bool(body.get("execute") is True) or action == "start_background"
        start_bg = action == "start_background"
        allow_network = bool(body.get("allow_network") is True)
        retry_only = bool(body.get("retry_only") is True)
        max_batches = int(body.get("max_batches") or 1)
        if not (1 <= max_batches <= 10):
            raise HTTPException(422, "单次执行批次数必须在 1 到 10 之间")

        from ai_quant_assistant.research.heat_breadth import (
            build_backfill_plan,
            inspect_backfill_coverage,
        )
        from ai_quant_assistant.storage.heat_backfill import build_market_sync_executor

        cur_state = bf_store.read()
        # Server strictly distinguishes plan confirmation from execution: unconfirmed -> HTTP 409.
        if execute and not cur_state.get("confirmed"):
            raise HTTPException(
                409,
                "补齐计划尚未确认，请先点击「确认补齐计划」再执行下载。",
            )
        confirmed = bool(execute and cur_state.get("confirmed"))

        # Inherit omitted params from confirmed checkpoint; validate any explicitly supplied value.
        if body.get("batch_size") is not None:
            batch_size = int(body["batch_size"])
        elif confirmed:
            batch_size = int(cur_state.get("batch_size") or 50)
        else:
            batch_size = 50
        if not (10 <= batch_size <= 200):
            raise HTTPException(422, "每批数量必须在 10 到 200 之间")

        raw_mode = body.get("mode")
        if raw_mode is not None and str(raw_mode).strip():
            mode = str(raw_mode).strip()
        elif confirmed:
            mode = str(cur_state.get("mode") or "incremental").strip()
        else:
            mode = "incremental"
        if mode not in ("incremental", "resync"):
            raise HTTPException(422, "同步模式仅支持 incremental（增量补齐）或 resync（重新同步）")

        db = getattr(request.app.state, "database", None)
        if db is None or not getattr(db, "path", None) or not db.path.exists():
            raise HTTPException(
                503,
                "本地数据库不可用，无法确定证券范围；未覆盖已有补齐计划，未发起联网下载。",
            )

        raw_start = body.get("start_date")
        req_start_provided = raw_start is not None and bool(str(raw_start).strip())
        raw_end = body.get("end_date")
        req_end_provided = raw_end is not None and bool(str(raw_end).strip())
        raw_target = body.get("target_days")
        req_target_provided = raw_target is not None

        if req_target_provided:
            target_days = int(raw_target)
        elif confirmed:
            target_days = int(cur_state.get("target_days") or 252)
        else:
            target_days = 252
        if not (1 <= target_days <= 2000):
            raise HTTPException(422, "目标覆盖交易日数必须在 1 到 2000 之间")

        # Strict consistency check for BOTH normal execution and failure retry against confirmed checkpoint.
        if confirmed:
            if body.get("batch_size") is not None and int(cur_state["batch_size"]) != batch_size:
                raise HTTPException(
                    409,
                    f"已确认计划的每批数量为 {cur_state['batch_size']} 只，当前参数为 {batch_size} 只；"
                    "请先重新点击「确认补齐计划」或保持原参数。",
                )
            if (
                raw_mode is not None
                and str(raw_mode).strip()
                and str(cur_state.get("mode") or "incremental") != mode
            ):
                raise HTTPException(
                    409,
                    f"已确认计划的同步模式为 {cur_state.get('mode') or 'incremental'}，当前参数为 {mode}；"
                    "请先重新点击「确认补齐计划」或保持原模式。",
                )
            saved_start = str(cur_state.get("start_date") or "")
            saved_end = str(cur_state.get("end_date") or "")
            saved_target = int(cur_state.get("target_days") or 252)
            if req_start_provided and str(raw_start).strip() != saved_start:
                raise HTTPException(
                    409,
                    f"已确认计划的起始日期为 {saved_start or '未设定'}，当前参数为 {str(raw_start).strip()}；"
                    "请先重新点击「确认补齐计划」或保持原窗口。",
                )
            if req_end_provided and str(raw_end).strip() != saved_end:
                raise HTTPException(
                    409,
                    f"已确认计划的结束日期为 {saved_end or '未设定'}，当前参数为 {str(raw_end).strip()}；"
                    "请先重新点击「确认补齐计划」或保持原窗口。",
                )
            if req_target_provided and target_days != saved_target:
                raise HTTPException(
                    409,
                    f"已确认计划的目标覆盖天数为 {saved_target} 日，当前参数为 {target_days} 日；"
                    "请先重新点击「确认补齐计划」或保持原参数。",
                )
            req_start = saved_start or None
            req_end = saved_end or None
        else:
            req_start = str(raw_start).strip() if req_start_provided else None
            req_end = str(raw_end).strip() if req_end_provided else None

        today_str = datetime.now(SHANGHAI).date().isoformat()
        # Never swallow DB or security_master query errors — surface HTTP 503 and preserve checkpoint.
        try:
            with db.connect(read_only=True) as conn:
                cov = inspect_backfill_coverage(
                    conn,
                    target_days=target_days,
                    start_date=req_start,
                    end_date=req_end,
                    today=today_str,
                )
        except Exception as exc:
            raise HTTPException(
                503,
                f"读取本地证券主表或行情覆盖失败：{exc}；未覆盖已有补齐计划，未发起联网下载。",
            ) from exc

        if cov["security_count"] == 0:
            raise HTTPException(
                409,
                "本地 security_master 为空，证券范围无法确定；请先同步证券主表。未覆盖已有补齐计划，未发起联网下载。",
            )

        start_date = cov["window_start"]
        end_date = cov["window_end"]
        plan = build_backfill_plan(
            price_basis="qfq",
            source="本地 published_daily_bar JOIN security_master",
            available_days=cov["available_days"],
            security_count=cov["security_count"],
            covered_security_count=cov["covered_security_count"],
            uncovered_security_count=cov["uncovered_security_count"],
            total_missing_bars=cov["total_missing_bars"],
            window_start=start_date,
            window_end=end_date,
            earliest_date=cov["earliest_date"],
            latest_date=cov["latest_date"],
            target_days=target_days,
            batch_size=batch_size,
            mode=mode,
        )
        disk_budget = _compute_disk_budget(
            request, db, float(plan.get("estimated_disk_mb") or 0.0)
        )
        plan["disk_budget"] = disk_budget
        target_symbols = cov["all_symbols"] if mode == "resync" else cov["uncovered_symbols"]

        # If caller explicitly requests executing the next bounded batch(es):
        if execute:
            if not disk_budget["ok"]:
                raise HTTPException(507, disk_budget["reason"] or "磁盘可用空间不足，已阻止补齐")

            skipped_covered = 0
            def _live_coverage_check() -> dict:
                with db.connect(read_only=True) as conn:
                    return inspect_backfill_coverage(
                        conn,
                        target_days=target_days,
                        start_date=start_date,
                        end_date=end_date,
                        today=today_str,
                    )
            if mode == "incremental":
                # Re-verify current DB coverage against saved checkpoint so externally completed
                # symbols (pending/failed/exhausted/skipped) are moved to completed and NEVER re-downloaded.
                cur_state, skipped_covered = bf_store.reconcile_covered(
                    set(cov["covered_symbols"]),
                    uncovered_count=int(cov.get("uncovered_security_count") or 0),
                    start_date=start_date,
                    end_date=end_date,
                    target_days=target_days,
                    mode=mode,
                )
                if (
                    not retry_only
                    and cur_state["pending_count"] == 0
                    and cur_state["failed_count"] == 0
                ):
                    ex_cnt = int(cur_state.get("exhausted_count") or 0)
                    sk_cnt = int(cur_state.get("skipped_count") or 0)
                    uncovered_cnt = int(cov.get("uncovered_security_count") or 0)
                    if ex_cnt > 0 or sk_cnt > 0 or uncovered_cnt > 0:
                        gaps = []
                        if sk_cnt:
                            gaps.append(f"跳过 {sk_cnt} 只")
                        if ex_cnt:
                            gaps.append(f"重试耗尽 {ex_cnt} 只")
                        if uncovered_cnt:
                            gaps.append(f"实际未覆盖 {uncovered_cnt} 只")
                        return dict(
                            status="partial",
                            executed=False,
                            queue_done=True,
                            all_covered=False,
                            uncovered_security_count=uncovered_cnt,
                            skipped_covered_count=skipped_covered,
                            message=(
                                f"核对当前窗口（{start_date} ~ {end_date}）后，待执行队列已完毕，"
                                f"但尚未全部满足覆盖要求（{'，'.join(gaps)}）"
                                + (f"（跳过已补齐 {skipped_covered} 只）" if skipped_covered else "")
                                + "；如需重新尝试请切换「重新同步」或检查明细。"
                            ),
                            plan=plan,
                            state=cur_state,
                        )
                    return dict(
                        status="complete",
                        executed=False,
                        queue_done=True,
                        all_covered=True,
                        uncovered_security_count=0,
                        skipped_covered_count=skipped_covered,
                        message=(
                            f"核对当前窗口（{start_date} ~ {end_date}）后，全部 {cov['security_count']} 只证券已满足覆盖要求"
                            + (f"（跳过已补齐 {skipped_covered} 只）" if skipped_covered else "")
                            + "，无需执行下载；如需强制全量重新同步，请选择「重新同步」。"
                        ),
                        plan=plan,
                        state=cur_state,
                    )
                if retry_only and cur_state["failed_count"] == 0:
                    ex_cnt = int(cur_state.get("exhausted_count") or 0)
                    sk_cnt = int(cur_state.get("skipped_count") or 0)
                    uncovered_cnt = int(cov.get("uncovered_security_count") or 0)
                    not_all = ex_cnt > 0 or sk_cnt > 0 or uncovered_cnt > 0
                    if not_all:
                        gaps = []
                        if sk_cnt:
                            gaps.append(f"跳过 {sk_cnt} 只")
                        if ex_cnt:
                            gaps.append(f"重试耗尽 {ex_cnt} 只")
                        if uncovered_cnt:
                            gaps.append(f"实际未覆盖 {uncovered_cnt} 只")
                        msg = f"自动重试队列已清空，但仍有未覆盖项（{'，'.join(gaps)}），未标记全部完成。"
                    else:
                        msg = "失败队列中的证券已满足目标窗口覆盖要求，无需重试。"
                    return dict(
                        status="partial" if not_all else cur_state["status"],
                        executed=False,
                        queue_done=cur_state["pending_count"] == 0,
                        all_covered=not not_all and cur_state["pending_count"] == 0,
                        uncovered_security_count=uncovered_cnt,
                        skipped_covered_count=skipped_covered,
                        message=msg,
                        plan=plan,
                        state=cur_state,
                    )

            executor = getattr(request.app.state, "breadth_backfill_executor", None)
            if executor is None and allow_network and db is not None:
                executor = build_market_sync_executor(
                    db,
                    settings=getattr(request.app.state, "settings", None),
                    cache_dir=store.root.parent / "heat-backfill",
                    mode=mode,
                )
            if executor is None:
                return dict(
                    status="needs_confirmation",
                    executed=False,
                    skipped_covered_count=skipped_covered,
                    message=(
                        "已保存确认后的分批补齐断点，未发起联网下载。"
                        "如需执行真实日线同步，请在页面明确勾选并确认允许联网。"
                    ),
                    plan=plan,
                    state=_apply_live_coverage_view(db, bf_store.read()),
                )
            op_lock = getattr(request.app.state, "operation_lock", None)
            if start_bg:
                try:
                    bg = bf_store.start_background(
                        executor=executor,
                        retry_only=retry_only,
                        operation_lock=op_lock,
                        disk_check=lambda: _compute_disk_budget(
                            request, db, float(plan.get("estimated_disk_mb") or 0.0)
                        ),
                        coverage_check=_live_coverage_check,
                        pause_seconds=float(body.get("pause_seconds") or 0.25),
                        max_retries=int(body.get("max_retries") or 2),
                    )
                except (RuntimeError, ValueError) as exc:
                    raise HTTPException(409, str(exc)) from exc
                return dict(
                    status="running",
                    executed=True,
                    background_running=bg["background_running"],
                    skipped_covered_count=skipped_covered,
                    message="已启动后台分批历史日线补齐任务，可随时点击「暂停」。",
                    plan=plan,
                    state=_apply_live_coverage_view(db, bg["state"]),
                )
            try:
                state = bf_store.run_next_batch(
                    executor=executor,
                    max_batches=max_batches,
                    retry_only=retry_only,
                    operation_lock=op_lock,
                    disk_check=lambda: _compute_disk_budget(
                        request, db, float(plan.get("estimated_disk_mb") or 0.0)
                    ),
                    coverage_check=_live_coverage_check,
                    pause_seconds=float(body.get("pause_seconds") or 0.0),
                    max_retries=int(body.get("max_retries") or 0),
                )
            except RuntimeError as exc:
                raise HTTPException(409, str(exc)) from exc
            # Re-verify actual post-run DB coverage via inspect_backfill_coverage() so
            # final status/plan never equate "queue finished" with "all data covered".
            after_cov = cov
            try:
                after_cov = _live_coverage_check()
                plan = build_backfill_plan(
                    price_basis="qfq",
                    source="本地 published_daily_bar JOIN security_master",
                    available_days=after_cov["available_days"],
                    security_count=after_cov["security_count"],
                    covered_security_count=after_cov["covered_security_count"],
                    uncovered_security_count=after_cov["uncovered_security_count"],
                    total_missing_bars=after_cov["total_missing_bars"],
                    window_start=start_date,
                    window_end=end_date,
                    earliest_date=after_cov["earliest_date"],
                    latest_date=after_cov["latest_date"],
                    target_days=target_days,
                    batch_size=batch_size,
                    mode=mode,
                )
                plan["disk_budget"] = disk_budget
            except Exception:  # noqa: BLE001
                after_cov = cov
            if mode == "incremental":
                state, extra_reconciled = bf_store.reconcile_covered(
                    set(after_cov.get("covered_symbols") or ()),
                    uncovered_count=int(after_cov.get("uncovered_security_count") or 0),
                    start_date=start_date,
                    end_date=end_date,
                    target_days=target_days,
                    mode=mode,
                )
                skipped_covered += extra_reconciled
            else:
                state = _apply_live_coverage_view(db, state)
            ex_cnt = int(state.get("exhausted_count") or 0)
            sk_cnt = int(state.get("skipped_count") or 0)
            uncovered_cnt = int(after_cov.get("uncovered_security_count") or 0)
            queue_done = (
                state["pending_count"] == 0
                and state["failed_count"] == 0
                and state.get("failed_partition_count", 0) == 0
            )
            all_covered = (
                queue_done and ex_cnt == 0 and sk_cnt == 0 and uncovered_cnt == 0
            )
            if state["status"] == "complete" and not all_covered:
                resp_status = "partial"
            else:
                resp_status = state["status"]
            return dict(
                status=resp_status,
                executed=True,
                queue_done=queue_done,
                all_covered=all_covered,
                uncovered_security_count=uncovered_cnt,
                skipped_covered_count=skipped_covered,
                message=(
                    f"已完成 {state['completed_batches']} 批（{state['completed_count']}/{state['total_symbols']} 只），"
                    f"待处理 {state['pending_count']} 只，跳过 {sk_cnt} 只，"
                    f"失败 {state['failed_count']} 只"
                    + (f"，重试耗尽 {ex_cnt} 只" if ex_cnt else "")
                    + (
                        f"（失败分区 {state['failed_partition_count']} 个）"
                        if state.get("failed_partition_count")
                        else ""
                    )
                    + (f"，实际未覆盖 {uncovered_cnt} 只" if uncovered_cnt else "")
                    + (f"，跳过已补齐 {skipped_covered} 只" if skipped_covered else "")
                    + (
                        "；队列已执行完毕，但仍有未覆盖证券。"
                        if (queue_done and not all_covered)
                        else "。"
                    )
                ),
                plan=plan,
                state=state,
            )

        # Plan confirmation only: save checkpoint without hitting network.
        if mode == "incremental" and not target_symbols:
            cur_saved = bf_store.read()
            same_checkpoint = (
                bool(cur_saved.get("confirmed"))
                and str(cur_saved.get("mode") or "incremental") == mode
                and str(cur_saved.get("start_date") or "") == str(start_date)
                and str(cur_saved.get("end_date") or "") == str(end_date)
                and int(cur_saved.get("target_days") or 252) == int(target_days)
            )
            if not same_checkpoint:
                return dict(
                    status="complete",
                    executed=False,
                    queue_done=True,
                    all_covered=True,
                    uncovered_security_count=0,
                    skipped_covered_count=0,
                    checkpoint_preserved=True,
                    message=(
                        f"当前窗口（{start_date} ~ {end_date}）内全部 {cov['security_count']} 只在库证券均已覆盖 "
                        f"{target_days} 个有效交易日，增量补齐无需执行；已保留其他窗口的历史断点（未清理其失败记录与重试次数）。"
                    ),
                    plan=plan,
                    state=_apply_live_coverage_view(db, cur_saved),
                )
            cur_state, reconciled_now = bf_store.reconcile_covered(
                set(cov["covered_symbols"]),
                uncovered_count=0,
                start_date=start_date,
                end_date=end_date,
                target_days=target_days,
                mode=mode,
            )
            ex_cnt = int(cur_state.get("exhausted_count") or 0)
            sk_cnt = int(cur_state.get("skipped_count") or 0)
            fl_cnt = int(cur_state.get("failed_count") or 0)
            pd_cnt = int(cur_state.get("pending_count") or 0)
            all_clean = ex_cnt == 0 and sk_cnt == 0 and fl_cnt == 0 and pd_cnt == 0
            return dict(
                status="complete" if all_clean else "partial",
                executed=False,
                queue_done=(pd_cnt == 0 and fl_cnt == 0),
                all_covered=all_clean,
                uncovered_security_count=0,
                skipped_covered_count=reconciled_now,
                checkpoint_preserved=False,
                message=(
                    f"所有 {cov['security_count']} 只在库证券均已覆盖目标窗口（{start_date} ~ {end_date}）内 "
                    f"{target_days} 个有效交易日，增量补齐计划无需执行；如需强制全量重新同步，请选择「重新同步」。"
                ),
                plan=plan,
                state=cur_state,
            )
        try:
            state = bf_store.confirm_plan(
                symbols=target_symbols,
                start_date=start_date,
                end_date=end_date,
                batch_size=batch_size,
                target_days=target_days,
                mode=mode,
            )
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        mode_text = "重新同步（全量）" if mode == "resync" else "增量补齐（仅缺口）"
        return dict(
            status="planned",
            executed=False,
            background_running=bf_store.is_background_running(),
            message=(
                f"已确认并保存{mode_text}断点（窗口 {start_date} ~ {end_date}，每批 {batch_size} 只，共 {state['total_symbols']} 只，预计 {state['remaining_batches']} 批）。"
                "未立即发起联网下载；确认网络窗口后可按批次执行。"
            ),
            plan=plan,
            state=state,
        )

    def _cycle_demo_series() -> list[dict]:
        from datetime import date as _date
        from datetime import timedelta as _td

        scores = (
            [18, 16, 15, 17, 16, 18, 15]
            + [28, 32, 36, 40, 44, 46]
            + [52, 58, 64, 70, 74, 76]
            + [82, 85, 88, 86, 84, 82]
            + [72, 68, 64, 62, 61, 60]
            + [48, 38, 28, 22, 18]
            + [None]
            + [
                25,
                30,
                35,
                42,
                48,
                55,
                62,
                68,
                72,
                74,
                66,
                60,
                58,
                64,
                72,
                82,
                85,
                78,
                70,
                62,
                55,
                50,
                54,
                62,
                70,
            ]
        )
        days = []
        cur = _date(2026, 9, 1)
        while len(days) < len(scores):
            if cur.weekday() < 5:
                days.append(cur.isoformat())
            cur += _td(days=1)
        return [dict(date=d, score=s) for d, s in zip(days, scores, strict=True)]

    def _contemporaneous_evidence(
        request: Request, target_day: str | None, *, demo: bool, db
    ) -> dict:
        empty = dict(
            date=target_day,
            relay_status="unavailable",
            relay_note="暂无收盘快照" if not target_day else f"{target_day} 无接力快照",
            one_to_two_rate=None,
            one_to_two_num=None,
            one_to_two_den=None,
            max_height=None,
            breadth_status="unavailable",
            breadth_note="暂无本地日线覆盖" if not target_day else f"{target_day} 无本地 qfq 日线",
            ma20_rate=None,
            ma20_num=None,
            ma20_den=None,
            median_change=None,
            benchmark_change=None,
            opinion_status="unavailable",
            opinion_channels_ready=0,
            opinion_channels_total=3,
            opinion_note="独立舆情不参与温度 H 加权",
        )
        if not target_day:
            return empty

        # 1) Real relay numeric evidence strictly on target_day.
        relay_dates = (
            set(demo_bundle()[0])
            if demo
            else (set(store.dates()) | set(store.archive.dates("close")))
        )
        if target_day in relay_dates:
            try:
                r = relay_api(request, day=target_day, days=7, demo=demo)
                p12 = (r.get("promotions") or {}).get("one_to_two") or {}
                empty["relay_status"] = "ok"
                empty["one_to_two_rate"] = p12.get("rate")
                empty["one_to_two_num"] = p12.get("numerator")
                empty["one_to_two_den"] = p12.get("denominator")
                empty["max_height"] = r.get("max_height")
                if p12.get("rate") is not None:
                    empty["relay_note"] = (
                        f"一进二 {p12['rate']:.1f}% ({p12.get('numerator')}/{p12.get('denominator')})"
                        + (f" · 最高 {r['max_height']} 板" if r.get("max_height") else "")
                        + " · 独立参考，不参与温度 H 加权"
                    )
                elif r.get("conflict_evidence"):
                    empty["relay_note"] = f"跨池冲突 {len(r['conflict_evidence'])} 条，晋级率暂停"
                else:
                    empty["relay_note"] = r.get("note") or "缺少相邻交易日或分母为 0"
            except HTTPException:
                pass

        # 2) Real breadth numeric evidence strictly on target_day.
        try:
            if demo:
                b_avail = set(_breadth_demo_panel()[0])
            elif db and getattr(db, "path", None) and db.path.exists():
                with db.connect(read_only=True) as conn:
                    cnt = int(
                        conn.execute(
                            "SELECT COUNT(*) FROM published_daily_bar WHERE adjustment='qfq' AND trade_date=?",
                            [target_day],
                        ).fetchone()[0]
                    )
                b_avail = {target_day} if cnt > 0 else set()
            else:
                b_avail = set()
            if target_day in b_avail:
                br = breadth_api(request, day=target_day, days=7, demo=demo)
                m20 = br.get("ma20") or {}
                cov_status = br.get("coverage_status") or m20.get("coverage_status")
                cov = br.get("coverage") if br.get("coverage") is not None else m20.get("coverage")
                tgt = br.get("target_count")
                empty["ma20_rate"] = m20.get("rate")
                empty["ma20_num"] = m20.get("numerator")
                empty["ma20_den"] = m20.get("denominator")
                empty["coverage"] = cov
                empty["coverage_status"] = cov_status
                empty["median_change"] = br.get("median_change")
                empty["benchmark_change"] = br.get("benchmark_change")
                if cov_status == "insufficient_sample":
                    empty["breadth_status"] = "insufficient_sample"
                    cov_txt = f"{cov:.1f}%" if cov is not None else "—"
                    empty["breadth_note"] = (
                        f"样本不足（覆盖 {cov_txt}，有效 {m20.get('denominator')}/{tgt} 只，低于 70% 门槛，不可代表全市场广度）"
                    )
                elif m20.get("rate") is not None:
                    empty["breadth_status"] = (
                        "low_coverage" if cov_status == "low_coverage" else "ok"
                    )
                    med = (
                        f" · 个股中位 {br['median_change']:+.2f}%"
                        if br.get("median_change") is not None
                        else ""
                    )
                    low_warn = (
                        f" · 覆盖不足 {cov:.1f}%"
                        if cov_status == "low_coverage" and cov is not None
                        else ""
                    )
                    empty["breadth_note"] = (
                        f"站上 MA20 {m20['rate']:.1f}% ({m20.get('numerator')}/{m20.get('denominator')}){med}{low_warn} · 不参与温度 H 加权"
                    )
                elif not br.get("calendar_verified", True):
                    empty["breadth_status"] = "unavailable"
                    empty["breadth_note"] = "交易日历未验证连续性，MA20 已暂停"
                else:
                    empty["breadth_status"] = "unavailable"
                    empty["breadth_note"] = "有效 MA20 样本不足（需 20 个连续交易日）"
        except Exception:
            pass

        # 3) Real independent opinion evidence strictly on target_day.
        if demo:
            empty["opinion_status"] = "demo"
            empty["opinion_note"] = f"{target_day}（模拟）独立舆情仅作同期参考，不参与温度 H 加权。"
        else:
            try:
                from ai_quant_assistant.storage.live_opinion import LABELS, LiveOpinionStore

                srcs = LiveOpinionStore(store).sources(target_day)
                ready = [LABELS.get(k, k) for k, v in srcs.items() if v.get("status") == "ready"]
                partial = [
                    LABELS.get(k, k) for k, v in srcs.items() if v.get("status") == "partial"
                ]
                empty["opinion_channels_ready"] = len(ready)
                empty["opinion_channels_total"] = len(LABELS)
                if ready:
                    empty["opinion_status"] = "ok" if len(ready) == len(LABELS) else "partial"
                    empty["opinion_note"] = (
                        f"已就绪 {len(ready)}/{len(LABELS)} 渠道（{'、'.join(ready)}）"
                        + (f"；部分 {len(partial)}" if partial else "")
                        + " · 独立留存，不参与温度 H 加权"
                    )
                elif partial:
                    empty["opinion_status"] = "partial"
                    empty["opinion_note"] = (
                        f"部分覆盖（{'、'.join(partial)}） · 独立留存，不参与温度 H 加权"
                    )
                else:
                    empty["opinion_note"] = f"{target_day} 无独立舆情记录（不参与温度 H 加权）"
            except Exception:
                empty["opinion_note"] = f"{target_day} 独立舆情读取暂不可用"
        return empty

    @router.get("/market/heat/cycle", include_in_schema=False)
    def cycle_page(request: Request, demo: bool = False, day: str = ""):
        return templates.TemplateResponse(
            request=request,
            name="heat-cycle.html",
            context={"username": actor, "asset_version": version, "demo": demo, "day": day},
        )

    @router.get("/api/v1/market-heat/cycle")
    def cycle_api(
        request: Request,
        day: str | None = None,
        demo: bool = False,
    ):
        from ai_quant_assistant.research.heat_cycle import compute_cycle

        db = getattr(request.app.state, "database", None)
        if demo:
            obs = _cycle_demo_series()
            all_dates = [o["date"] for o in obs]
            cutoff = day if (day and day in all_dates) else all_dates[-1]
            res = compute_cycle(obs, cutoff=cutoff, calendar_verified=True)
            return dict(
                demo=True,
                dates=all_dates,
                cutoff=cutoff,
                note="模拟演示序列：涵盖冰点、修复、发酵、高潮、分歧、退潮、横盘、急跌与缺失日重新预热。",
                evidence=_contemporaneous_evidence(request, cutoff, demo=True, db=db),
                **res,
            )

        sent_dates = store.sentiment.dates()
        if not sent_dates:
            empty = compute_cycle([], cutoff=day, calendar_verified=False)
            return dict(
                demo=False,
                dates=[],
                cutoff=day,
                note="暂无赚钱效应历史快照（至少需 6 个连续有效交易日才能判定周期）。",
                evidence=_contemporaneous_evidence(request, None, demo=False, db=db),
                **empty,
            )
        end = day if day else sent_dates[-1]
        eligible_sent = [d for d in sent_dates if d <= end]
        open_days, chain_ok = load_open_days_verified(db, sent_dates[0], end)
        cal_verified = bool(
            open_days
            and chain_ok
            and open_days[0] <= sent_dates[0]
            and end in open_days
            and set(eligible_sent).issubset(set(open_days))
        )
        timeline = open_days if cal_verified else eligible_sent
        hist = store.sentiment.history(eligible_sent)
        obs = [dict(date=d, score=hist.get(d, {}).get("score")) for d in timeline]
        res = compute_cycle(obs, cutoff=end, calendar_verified=cal_verified)
        note = (
            f"规则 {res['rule_version']}（首版待验证参数）。温度 H 为近 3 个连续交易日 S 均值，动量 D = H(T) − H(T−3)。"
            if cal_verified
            else "本地交易日历缺失或不完整（含内部交易日断链），无法证明相邻交易日连续性，已暂停阶段判断（不压缩缺失日）。"
        )
        return dict(
            demo=False,
            dates=sent_dates,
            cutoff=end,
            note=note,
            evidence=_contemporaneous_evidence(request, end, demo=False, db=db),
            **res,
        )

    @router.get("/api/v1/market-heat/summary")
    def hub_summary(
        request: Request,
        day: str | None = None,
        demo: bool = False,
    ):
        """Strict date-aligned summary strip for /market/heat.

        When `day` is specified, NEVER silently falls back to a newer or latest date
        if a sub-domain lacks data for `day`; returns `status="unavailable", date=None` instead.
        """
        db = getattr(request.app.state, "database", None)
        q = quality_report(request, days=30, demo=demo)

        # 1) Relay — strict match on `day` when provided.
        relay_dates = (
            set(demo_bundle()[0])
            if demo
            else (set(store.dates()) | set(store.archive.dates("close")))
        )
        if day is not None and day not in relay_dates:
            relay_summary = dict(
                status="unavailable",
                date=None,
                requested_date=day,
                reason=f"所选日期 {day} 无接力快照",
                one_to_two_rate=None,
                one_to_two_num=None,
                one_to_two_den=None,
                max_height=None,
                conflicts=0,
            )
        else:
            relay = relay_api(request, day=day, days=7, demo=demo)
            p12 = (relay.get("promotions") or {}).get("one_to_two") or {}
            relay_summary = dict(
                status="ok" if relay.get("date") else "unavailable",
                date=relay.get("date"),
                requested_date=day or relay.get("date"),
                reason=relay.get("note") if p12.get("rate") is None else None,
                one_to_two_rate=p12.get("rate"),
                one_to_two_num=p12.get("numerator"),
                one_to_two_den=p12.get("denominator"),
                max_height=relay.get("max_height"),
                conflicts=len(relay.get("conflict_evidence") or []),
            )

        # 2) Breadth — strict match on `day` when provided.
        if demo:
            br_dates = set(_breadth_demo_panel()[0])
        elif db and getattr(db, "path", None) and db.path.exists():
            try:
                with db.connect(read_only=True) as conn:
                    rows = conn.execute(
                        "SELECT DISTINCT trade_date FROM published_daily_bar WHERE adjustment='qfq'"
                    ).fetchall()
                    br_dates = {r[0].isoformat() for r in rows}
            except Exception:
                br_dates = set()
        else:
            br_dates = set()

        if day is not None and day not in br_dates:
            breadth_summary = dict(
                status="unavailable",
                date=None,
                requested_date=day,
                reason=f"所选日期 {day} 无本地 qfq 日线",
                ma20_rate=None,
                ma20_num=None,
                ma20_den=None,
                median_change=None,
            )
        else:
            try:
                br = breadth_api(request, day=day, days=7, demo=demo)
                m20 = br.get("ma20") or {}
                cov_status = br.get("coverage_status") or m20.get("coverage_status")
                cov = br.get("coverage") if br.get("coverage") is not None else m20.get("coverage")
                if not br.get("date"):
                    b_status = "unavailable"
                elif cov_status == "insufficient_sample":
                    b_status = "insufficient_sample"
                else:
                    b_status = "ok"
                breadth_summary = dict(
                    status=b_status,
                    date=br.get("date"),
                    requested_date=day or br.get("date"),
                    reason=br.get("coverage_note") or (br.get("note") if m20.get("rate") is None else None),
                    ma20_rate=m20.get("rate"),
                    ma20_num=m20.get("numerator"),
                    ma20_den=m20.get("denominator"),
                    target_count=br.get("target_count"),
                    coverage=cov,
                    coverage_status=cov_status,
                    coverage_label=br.get("coverage_label") or m20.get("coverage_label"),
                    median_change=br.get("median_change"),
                )
            except HTTPException:
                breadth_summary = dict(
                    status="unavailable",
                    date=None,
                    requested_date=day,
                    reason=f"所选日期 {day} 无广度数据" if day else "暂无广度数据",
                    ma20_rate=None,
                    ma20_num=None,
                    ma20_den=None,
                    target_count=None,
                    coverage=None,
                    coverage_status="unavailable",
                    coverage_label="样本不足",
                    median_change=None,
                )

        # 3) Cycle — strict match on `day` when provided.
        cycle_dates = (
            {o["date"] for o in _cycle_demo_series()} if demo else set(store.sentiment.dates())
        )
        if day is not None and day not in cycle_dates:
            cycle_summary = dict(
                status="unavailable",
                date=None,
                requested_date=day,
                reason=f"所选日期 {day} 无赚钱效应快照",
                stage=None,
                temp_h=None,
                calendar_verified=False,
            )
        else:
            cyc = cycle_api(request, day=day, demo=demo)
            cur = cyc.get("current") or {}
            cycle_summary = dict(
                status="ok" if cur.get("date") else "unavailable",
                date=cur.get("date"),
                requested_date=day or cur.get("date"),
                reason=None if cur.get("date") else cyc.get("note"),
                stage=cur.get("display_label") or cur.get("stage") or "观察中",
                temp_h=cur.get("temp_h"),
                calendar_verified=cyc.get("calendar_verified", False),
            )

        q_rows = q.get("rows") or []
        q_latest = max((r["date"] for r in q_rows if r.get("date")), default=None)
        q_selected_day = day or relay_summary.get("date") or cycle_summary.get("date")
        q_selected_row = next((r for r in q_rows if r.get("date") == q_selected_day), None)
        q_differs = bool(q_selected_day and q_latest and q_selected_day != q_latest)
        return dict(
            demo=demo,
            date=q_selected_day,
            relay=relay_summary,
            breadth=breadth_summary,
            cycle=cycle_summary,
            quality=dict(
                date=q_latest,
                latest_date=q_latest,
                selected_day=q_selected_day,
                selected_day_status=q_selected_row.get("status") if q_selected_row else None,
                as_of_mode="latest_ops",
                cutoff_differs_from_selected=q_differs,
                calendar_known=q.get("calendar_known", False),
                completeness_rate=q.get("completeness_rate"),
                complete_count=q.get("complete_count"),
                expected_count=q.get("expected_count"),
                partial_count=q.get("partial_count"),
                missing_count=q.get("missing_count"),
            ),
        )

    return router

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

        # Real mode: read-only from local DuckDB published_daily_bar (adjustment='qfq') if populated.
        db = getattr(request.app.state, "database", None)
        avail_days: list[str] = []
        if db and getattr(db, "path", None) and db.path.exists():
            try:
                with db.connect(read_only=True) as conn:
                    d_rows = conn.execute(
                        """SELECT DISTINCT trade_date FROM published_daily_bar
                           WHERE adjustment='qfq' ORDER BY trade_date"""
                    ).fetchall()
                avail_days = [r[0].isoformat() for r in d_rows]
            except Exception:
                avail_days = []

        if not avail_days:
            # Honest fallback using archived heat dates with zero fabricated MA60/252 highs.
            heat_days = store.dates()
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
                    backfill_plan=dict(
                        price_basis="qfq",
                        source="本地 published_daily_bar（空）",
                        available_days=0,
                        note="暂未发现本地前复权日线。请在数据中心查看覆盖并按批次确认增量下载。",
                    ),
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
                backfill_plan=dict(
                    price_basis="qfq",
                    source="market-heat-v1（仅当日涨跌幅）",
                    available_days=len(heat_days),
                    note="252 日新高需要连续 252 个交易日的前复权收盘价，建议先在数据中心按批次确认补齐。",
                ),
                history=[
                    dict(
                        date=selected,
                        ma20_rate=None,
                        ma60_rate=None,
                        benchmark_change=res["benchmark_change"],
                        median_change=res["median_change"],
                        index_up_median_down=res["index_up_median_down"],
                    )
                ],
                **res,
            )

        selected = day if day else avail_days[-1]
        if selected not in avail_days:
            raise HTTPException(404, "该日没有本地 qfq 日线")
        end_idx = avail_days.index(selected)
        need_start_idx = max(0, end_idx - (days + 255))
        window_days = avail_days[need_start_idx : end_idx + 1]
        day_pos = {d: i for i, d in enumerate(window_days)}
        with db.connect(read_only=True) as conn:
            bar_rows = conn.execute(
                """SELECT symbol, trade_date, close, pct_chg
                   FROM published_daily_bar
                   WHERE adjustment='qfq' AND trade_date BETWEEN ? AND ?
                   ORDER BY symbol, trade_date""",
                [window_days[0], selected],
            ).fetchall()
        series_map: dict[str, list[float | None]] = {}
        pct_map: dict[str, dict[str, float | None]] = {}
        for sym, tdate, close, pct_chg in bar_rows:
            dstr = tdate.isoformat()
            pos = day_pos[dstr]
            arr = series_map.setdefault(sym, [None] * len(window_days))
            arr[pos] = float(close) if close is not None else None
            pct_map.setdefault(sym, {})[dstr] = float(pct_chg) if pct_chg is not None else None

        eval_start = max(0, len(window_days) - days)
        history = []
        current = None
        for i in range(eval_start, len(window_days)):
            d = window_days[i]
            uni = [
                dict(
                    code=sym,
                    name=sym,
                    industry=None,
                    change=pct_map.get(sym, {}).get(d),
                    trade_status="trading" if series_map[sym][i] is not None else "unknown",
                    is_st=False,
                )
                for sym in sorted(series_map)
            ]
            res = compute_breadth(
                d,
                uni,
                {sym: series_map[sym][: i + 1] for sym in series_map},
                benchmark_change=None,
                price_basis="qfq",
                scope_note=f"本地已发布前复权日线样本（共 {len(series_map)} 只，不含未收录股票）",
            )
            history.append(
                dict(
                    date=d,
                    ma20_rate=res["ma20"]["rate"],
                    ma60_rate=res["ma60"]["rate"],
                    benchmark_change=res["benchmark_change"],
                    median_change=res["median_change"],
                    index_up_median_down=res["index_up_median_down"],
                )
            )
            if i == len(window_days) - 1:
                current = res

        return dict(
            demo=False,
            dates=avail_days[-180:],
            note=f"基于本地已发布前复权日线计算（覆盖 {len(series_map)} 只证券，{len(avail_days)} 个交易日）。"
            + ("不足 252 日，新高窗口仍在积累中。" if len(avail_days) < 252 else ""),
            backfill_plan=dict(
                price_basis="qfq",
                source="本地 published_daily_bar",
                available_days=len(avail_days),
                note="只读统计当前已入库范围；如需扩展股票池或历史长度，请在数据中心确认后分批同步。",
            ),
            history=history,
            **current,
        )

    def _cycle_demo_series() -> list[dict]:
        from datetime import date as _date
        from datetime import timedelta as _td

        # Deterministic sequence hitting ALL 6 stages (冰点, 修复, 发酵, 高潮, 分歧, 退潮),
        # sideways flat segment, sharp drop, jump, and a missing-data gap (None).
        scores = (
            [18, 16, 15, 17, 16, 18, 15]  # 冰点
            + [28, 32, 36, 40, 44, 46]  # 修复
            + [52, 58, 64, 70, 74, 76]  # 发酵
            + [82, 85, 88, 86, 84, 82]  # 高潮
            + [72, 68, 64, 62, 61, 60]  # 分歧 + 横盘
            + [48, 38, 28, 22, 18]  # 急跌 -> 退潮 -> 冰点
            + [None]  # 缺失日 -> 清空并重新预热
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

        if demo:
            obs = _cycle_demo_series()
            res = compute_cycle(obs, cutoff=day)
            return dict(
                demo=True,
                note="模拟演示序列：涵盖冰点、修复、发酵、高潮、分歧、退潮、横盘、急跌与缺失日重新预热。",
                evidence=dict(
                    relay_note="独立展示，点击上方「短线接力」核对连板梯队与晋级率。",
                    breadth_note="独立展示，点击上方「市场广度」核对 MA20/MA60 与新高新低。",
                    opinion_note="独立舆情不参与温度 H 或赚钱效应 S 加权。",
                ),
                **res,
            )

        # Real mode: strictly ordered by SSE trading calendar; missing calendar dates stay None.
        sent_dates = store.sentiment.dates()
        if not sent_dates:
            empty = compute_cycle([], cutoff=day)
            return dict(
                demo=False,
                note="暂无赚钱效应历史快照（至少需 6 个连续有效交易日才能判定周期）。",
                evidence=dict(
                    relay_note="暂无收盘快照",
                    breadth_note="请前往市场广度页查看本地日线覆盖",
                    opinion_note="独立舆情不参与温度 H 加权",
                ),
                **empty,
            )
        end = day if day else sent_dates[-1]
        open_days = load_open_days(
            getattr(request.app.state, "database", None),
            sent_dates[0],
            end,
        )
        timeline = open_days if open_days else [d for d in sent_dates if d <= end]
        hist = store.sentiment.history([d for d in timeline if d in set(sent_dates)])
        obs = [dict(date=d, score=hist.get(d, {}).get("score")) for d in timeline]
        res = compute_cycle(obs, cutoff=end)
        note = (
            "本地交易日历未覆盖，暂按已有快照日期展示；请同步核心交易日历以确保连续性校验准确。"
            if open_days is None
            else f"规则 {res['rule_version']}（首版待验证参数）。温度 H 为近 3 个连续交易日 S 均值，动量 D = H(T) − H(T−3)。"
        )
        return dict(
            demo=False,
            note=note,
            evidence=dict(
                relay_note="独立展示，点击上方「短线接力」核对当日晋级率与梯队。",
                breadth_note="独立展示，点击上方「市场广度」核对当日 MA20/MA60 与新低新高。",
                opinion_note="独立舆情不参与温度 H 加权。",
            ),
            **res,
        )

    return router

"""Pure helpers for archive field mapping, schedule templates, and completeness metrics."""

from __future__ import annotations

from datetime import datetime

ARCHIVE_VERSION = "archive-v1"

# Source -> storage -> missing meaning -> backfillable window -> downstream consumers
FIELD_DICTIONARY = [
    {
        "field": "全市场个股收盘价与涨跌幅",
        "source": "东方财富 push2 / 数据中心备用",
        "persisted": True,
        "location": "market-archive-v1/close/{day}/v*.parquet & market-heat-v1/{day}.parquet",
        "missing_meaning": "未采集或当日行情时间戳未过北京时间 15:00（不代表停牌）",
        "backfill": "当日收盘后；历史日线需由本地日线目录补齐",
        "downstream": "市场广度、昨日涨停逐股收益、赚钱效应",
        "partial_note": "部分备用样本可能缺少收盘价或新股",
    },
    {
        "field": "当日证券范围与交易状态",
        "source": "东方财富行情列表（含名称 ST 标识）",
        "persisted": True,
        "location": "market-archive-v1/close/{day}/v*.parquet",
        "missing_meaning": "无法区分停牌与上游漏采时标记 unknown",
        "backfill": "不可仅凭当日名单反推历史范围",
        "downstream": "市场广度分母、短线接力去向",
        "partial_note": "无交易所停牌证据时标为未知",
    },
    {
        "field": "涨停池明细（首封、末封、开板次数、封单金额及单位）",
        "source": "东方财富 getTopicZTPool",
        "persisted": True,
        "location": "market-archive-v1/close/{day}/v*.parquet（复用 market-sentiment-v1 up_meta）",
        "missing_meaning": "整池未采集或该股未入涨停池；封单金额单位固定为元，与成交额分开",
        "backfill": "通常仅近期可查，不可用普通日线估算开板或封单",
        "downstream": "连板梯队、晋级率、封板质量与回封占比",
        "partial_note": "仅收盘涨停股具备首末封与封单金额",
    },
    {
        "field": "炸板池明细（首封、开板次数）",
        "source": "东方财富 getTopicZBPool",
        "persisted": True,
        "location": "market-archive-v1/close/{day}/v*.parquet（复用 market-sentiment-v1 zb）",
        "missing_meaning": "整池未采集或当日未触板炸板",
        "backfill": "通常仅近 30 个交易日",
        "downstream": "封板率、昨日炸板今日收益、今日去向",
        "partial_note": "仅炸板未封股具备该记录",
    },
    {
        "field": "跌停池明细（价格、成交额、封单金额、连续跌停天数）",
        "source": "东方财富 getTopicDTPool",
        "persisted": True,
        "location": "market-archive-v1/close/{day}/v*.parquet（复用 market-sentiment-v1 down_codes）",
        "missing_meaning": "整池未采集或该股未入跌停池",
        "backfill": "通常仅近期可查",
        "downstream": "跌停延续率、昨日跌停今日收益、亏钱效应",
        "partial_note": "仅跌停池覆盖股票具备明细",
    },
    {
        "field": "昨日涨停股今日逐股涨跌幅",
        "source": "东方财富 getYesterdayZTPool + 当日有效行情交集",
        "persisted": True,
        "location": "market-archive-v1/close/{day}/v*.parquet（yesterday_zt_change 与逐股行）",
        "missing_meaning": "未采集或当日无匹配有效行情，禁止用均值反推逐股值",
        "backfill": "需相邻交易日收盘快照或近期昨日涨停池",
        "downstream": "赚钱效应、昨日首板/连板收益统计",
        "partial_note": "停牌或退市股票无当日有效涨跌幅",
    },
    {
        "field": "涨停原因文本",
        "source": "公开专题池暂未提供已核验涨停原因字段",
        "persisted": False,
        "location": "market-archive-v1/close/{day}/v*.parquet（reason 字段保留为空）",
        "missing_meaning": "行业分类（hybk）不等同于涨停原因，未取得可靠来源时标缺失",
        "backfill": "暂无免费权威源",
        "downstream": "仅作展示备注，不参与评分",
        "partial_note": "预留独立来源与时间字段",
    },
    {
        "field": "晚间独立舆情与关注度",
        "source": "百度投票 / 雪球讨论 / 股吧抽样（默认关闭）",
        "persisted": True,
        "location": "market-opinion-live-v1/{day}.parquet & market-attention-v1/{day}.parquet",
        "missing_meaning": "未启用、失败或非采集日，独立保存不修改收盘结果",
        "backfill": "实时榜无法回填历史",
        "downstream": "投资者行为、同期参考证据",
        "partial_note": "仅保存聚合计数，不保存帖子正文或个人信息",
    },
]

# All templates are disabled by default; existing user schedules are never overwritten.
SCHEDULE_TEMPLATES = [
    {
        "code": "archive_close",
        "time": "15:30",
        "timezone": "Asia/Shanghai",
        "calendar": "trading_days",
        "label": "收盘归档",
        "description": "交易日收盘后采集市场热度、全量板块、涨跌停/炸板明细与版本化归档。",
        "enabled": False,
    },
    {
        "code": "archive_retry_missing",
        "time": "16:00",
        "timezone": "Asia/Shanghai",
        "calendar": "trading_days",
        "label": "缺项重试",
        "description": "仅重试当日缺失的可选来源，不覆盖已成功的完整版本。",
        "enabled": False,
    },
    {
        "code": "after_hours_supplement",
        "time": "18:00",
        "timezone": "Asia/Shanghai",
        "calendar": "trading_days",
        "label": "盘后补充",
        "description": "补充日终修订或本地日线广度历史校验（需明确确认）。",
        "enabled": False,
    },
    {
        "code": "live_opinion",
        "time": "22:00",
        "timezone": "Asia/Shanghai",
        "calendar": "natural_days",
        "label": "独立舆情",
        "description": "按既有自然日开关采集晚间独立舆情，与收盘归档完全隔离。",
        "enabled": False,
    },
    {
        "code": "archive_verify_backup",
        "time": "23:00",
        "timezone": "Asia/Shanghai",
        "calendar": "natural_days",
        "label": "归档校验与增量备份",
        "description": "核对归档校验值并生成清单。服务器已有 ai-quant-backup.timer 时避免重复备份。",
        "enabled": False,
    },
]

CANDIDATE_SOURCES = [
    {
        "code": "eastmoney_topic",
        "name": "东方财富专题池（主源）",
        "status": "verified",
        "note": "涨停/跌停/炸板/昨日涨停池，提供首末封、开板次数与封单金额。",
    },
    {
        "code": "tencent_quote",
        "name": "腾讯行情（sh000300 备用）",
        "status": "verified_subset",
        "note": "仅对经验证的指数收盘与涨跌幅做整批备用，不估算开板或封单。",
    },
    {
        "code": "sina_quote",
        "name": "新浪财经行情（候选备用）",
        "status": "candidate",
        "note": "仅可作为经验证可比价格字段的候选备用，不含开板次数或封单金额。",
    },
    {
        "code": "tdx_ths",
        "name": "通达信 / 同花顺公开接口",
        "status": "unverified",
        "note": "未核实字段一致性与授权边界，暂不启用且不阻断现有采集。",
    },
]


SOURCE_DEFINITIONS = [
    {
        "code": "stocks",
        "label": "全市场行情",
        "required": True,
        "missing_label": "全市场行情",
        "due_time": "15:30",
        "calendar": "trading_days",
        "default_enabled": True,
    },
    {
        "code": "zt_pool",
        "label": "涨停池",
        "required": True,
        "missing_label": "涨停池",
        "due_time": "15:30",
        "calendar": "trading_days",
        "default_enabled": True,
    },
    {
        "code": "dt_pool",
        "label": "跌停池",
        "required": True,
        "missing_label": "跌停池",
        "due_time": "15:30",
        "calendar": "trading_days",
        "default_enabled": True,
    },
    {
        "code": "zb_pool",
        "label": "炸板池",
        "required": True,
        "missing_label": "炸板池",
        "due_time": "15:30",
        "calendar": "trading_days",
        "default_enabled": True,
    },
    {
        "code": "yesterday_zt",
        "label": "昨日涨停池",
        "required": True,
        "missing_label": "昨日涨停池",
        "due_time": "15:30",
        "calendar": "trading_days",
        "default_enabled": True,
    },
    {
        "code": "live_opinion",
        "label": "晚间独立舆情",
        "required": False,
        "missing_label": "晚间独立舆情",
        "due_time": "22:00",
        "calendar": "natural_days",
        "default_enabled": False,
    },
]

# Structured missing-field codes (replaces fragile Chinese label matching).
MISSING_CODE_LABELS: dict[str, str] = {
    "stocks": "全市场行情",
    "zt_pool": "涨停池",
    "dt_pool": "跌停池",
    "dt_detail": "跌停明细字段（旧版仅保存代码）",
    "zb_pool": "炸板池",
    "yesterday_zt": "昨日涨停池",
    "close_price": "个股收盘价缺失或无效",
    "pct_change": "个股涨跌幅缺失或无效",
    "trade_status": "交易状态未知",
    "reason_text": "涨停原因文本（暂无可靠源）",
    "all_required": "全部必需数据",
}

OPTIONAL_MISSING_CODES = frozenset({"reason_text"})
STOCK_ROW_DEFECT_CODES = frozenset({"close_price", "pct_change", "trade_status"})
_LEGACY_LABEL_TO_CODES: dict[str, tuple[str, ...]] = {
    "全市场行情": ("stocks",),
    "涨停池": ("zt_pool",),
    "跌停池": ("dt_pool",),
    "炸板池": ("zb_pool",),
    "昨日涨停池": ("yesterday_zt",),
    "全部必需数据": ("all_required",),
    "全部必需收盘数据": ("all_required",),
    "涨停/跌停明细归档（旧版 v1）": ("zt_pool", "dt_pool"),
    "炸板池与昨日涨停池（旧版 v1）": ("zb_pool", "yesterday_zt"),
}


def resolve_missing_codes(rec: dict | None) -> set[str]:
    """Return structured missing codes for a day quality record.

    Prefers explicit `missing_codes` / `required_missing_codes` written by archive v2+.
    Falls back to mapping known legacy manifest entries only when structured codes are absent.
    """
    if not rec:
        return {"all_required"}
    if "missing_codes" in rec or "required_missing_codes" in rec:
        return set(rec.get("missing_codes") or ()) | set(rec.get("required_missing_codes") or ())
    codes: set[str] = set()
    raw = list(rec.get("required_missing") or ()) + list(rec.get("missing_fields") or ())
    for item in raw:
        mapped = _LEGACY_LABEL_TO_CODES.get(item)
        if mapped:
            codes.update(mapped)
        elif item in MISSING_CODE_LABELS:
            codes.add(item)
        elif isinstance(item, str) and item.startswith("个股收盘价"):
            codes.add("close_price")
        elif isinstance(item, str) and item.startswith("个股涨跌幅"):
            codes.add("pct_change")
        elif isinstance(item, str) and item.startswith("交易状态未知"):
            codes.add("trade_status")
        elif isinstance(item, str) and item.startswith("涨停原因"):
            codes.add("reason_text")
    return codes


def filter_due_days(
    open_days: list[str] | None,
    *,
    now: datetime,
    due_hhmm: str = "15:30",
    enabled_at: str | None = None,
) -> list[str] | None:
    """Exclude future days, today before `due_hhmm`, and days prior to `enabled_at`."""
    if open_days is None:
        return None
    today = now.date().isoformat()
    cur_hhmm = now.strftime("%H:%M")
    en_day = enabled_at[:10] if (enabled_at and len(enabled_at) >= 10) else None
    en_hhmm = enabled_at[11:16] if (enabled_at and len(enabled_at) >= 16) else None
    due = []
    for d in sorted(dict.fromkeys(open_days)):
        if en_day is not None:
            if d < en_day:
                continue
            if d == en_day and en_hhmm is not None and due_hhmm < en_hhmm:
                continue
        if d < today:
            due.append(d)
        elif d == today and cur_hhmm >= due_hhmm:
            due.append(d)
    return due


def compute_quality(
    expected_days: list[str] | None,
    day_records: dict[str, dict],
    *,
    source_enabled: dict[str, bool] | None = None,
    source_meta: dict[str, dict] | None = None,
    natural_days: list[str] | None = None,
    now: datetime | None = None,
):
    """Compute strict completeness metrics without fabricating ratios on unknown calendars.

    Per-source completeness respects enabled status, `enabled_at`, actual scheduled `due_time`,
    calendar kind (`trading_days` vs `natural_days`), and required fields.
    """
    enabled_map: dict[str, bool] = {}
    meta_map: dict[str, dict] = {}
    for s in SOURCE_DEFINITIONS:
        code = s["code"]
        sm = (source_meta or {}).get(code) or {}
        if code in (source_enabled or {}):
            is_en = bool(source_enabled[code])
        elif "enabled" in sm:
            is_en = bool(sm["enabled"])
        else:
            is_en = s["default_enabled"]
        enabled_map[code] = is_en
        meta_map[code] = {
            "enabled": is_en,
            "enabled_at": sm.get("enabled_at"),
            "due_time": sm.get("due_time") or s["due_time"],
            "calendar": sm.get("calendar") or s["calendar"],
        }

    def _source_rows_for_unknown() -> list[dict]:
        rows_out = []
        for s in SOURCE_DEFINITIONS:
            code = s["code"]
            m = meta_map[code]
            if not m["enabled"]:
                rows_out.append(
                    dict(
                        code=code,
                        label=s["label"],
                        required=s["required"],
                        enabled=False,
                        due_time=m["due_time"],
                        calendar=m["calendar"],
                        due_days=0,
                        complete_days=None,
                        partial_days=None,
                        missing_days=None,
                        completeness_rate=None,
                        note="未启用，不计入分母",
                    )
                )
            elif m["calendar"] == "natural_days" and natural_days is not None and now is not None:
                due_list = (
                    filter_due_days(
                        natural_days, now=now, due_hhmm=m["due_time"], enabled_at=m["enabled_at"]
                    )
                    or []
                )
                s_comp = s_part = s_miss = 0
                for d in due_list:
                    rec = day_records.get(d) or {}
                    st = rec.get("live_opinion_status")
                    if st == "ready":
                        s_comp += 1
                    elif st == "partial":
                        s_part += 1
                    else:
                        s_miss += 1
                den = len(due_list)
                rows_out.append(
                    dict(
                        code=code,
                        label=s["label"],
                        required=s["required"],
                        enabled=True,
                        due_time=m["due_time"],
                        calendar=m["calendar"],
                        due_days=den,
                        complete_days=s_comp,
                        partial_days=s_part,
                        missing_days=s_miss,
                        completeness_rate=round(100.0 * s_comp / den, 1) if den > 0 else None,
                        note=(
                            f"自然日完整 {s_comp}/{den}，部分 {s_part}，缺失 {s_miss}"
                            if den > 0
                            else "无已到期自然日"
                        ),
                    )
                )
            else:
                rows_out.append(
                    dict(
                        code=code,
                        label=s["label"],
                        required=s["required"],
                        enabled=True,
                        due_time=m["due_time"],
                        calendar=m["calendar"],
                        due_days=None,
                        complete_days=None,
                        partial_days=None,
                        missing_days=None,
                        completeness_rate=None,
                        note="交易日历未知，暂不计算完整率。",
                    )
                )
        return rows_out

    if expected_days is None:
        return dict(
            calendar_known=False,
            expected_count=None,
            complete_count=None,
            partial_count=None,
            missing_count=None,
            conflict_days=None,
            completeness_rate=None,
            completeness_note="交易日历未知，暂不计算完整率。",
            by_source=_source_rows_for_unknown(),
            rows=[],
        )

    days = sorted(dict.fromkeys(expected_days))
    complete = partial = missing = conflict_days = 0
    rows = []
    for day in days:
        rec = day_records.get(day) or {
            "status": "missing",
            "missing_fields": ["全部必需数据"],
            "errors": ["未采集"],
        }
        status = rec.get("status")
        c_count = int(rec.get("conflict_count") or 0)
        if status == "complete" and c_count == 0:
            complete += 1
        elif status == "partial" or (status == "complete" and c_count > 0):
            status = "partial"
            partial += 1
        else:
            status = "missing"
            missing += 1
        if c_count > 0:
            conflict_days += 1
        miss_codes = sorted(resolve_missing_codes(rec))
        rows.append(
            dict(
                date=day,
                status=status,
                observed=rec.get("observed"),
                market_time=rec.get("market_time"),
                fetched_at=rec.get("fetched_at") or rec.get("observed"),
                available_at=rec.get("available_at"),
                published_at=rec.get("published_at"),
                version=rec.get("version"),
                conflict_count=c_count,
                conflicts=list(rec.get("conflicts") or []),
                missing_codes=miss_codes,
                required_missing_codes=list(
                    rec.get("required_missing_codes")
                    if "required_missing_codes" in rec
                    else [c for c in miss_codes if c not in OPTIONAL_MISSING_CODES]
                ),
                missing_fields=list(rec.get("missing_fields") or []),
                required_missing=list(rec.get("required_missing") or []),
                errors=list(rec.get("errors") or []),
                backfillable=rec.get("backfillable"),
                task_id=rec.get("task_id"),
                source=rec.get("source"),
                live_opinion_status=rec.get("live_opinion_status"),
            )
        )

    by_source = []
    for s in SOURCE_DEFINITIONS:
        code = s["code"]
        m = meta_map[code]
        if not m["enabled"]:
            by_source.append(
                dict(
                    code=code,
                    label=s["label"],
                    required=s["required"],
                    enabled=False,
                    due_time=m["due_time"],
                    calendar=m["calendar"],
                    due_days=0,
                    complete_days=None,
                    partial_days=None,
                    missing_days=None,
                    completeness_rate=None,
                    note="未启用，不计入分母",
                )
            )
            continue
        base_days = (
            natural_days if (m["calendar"] == "natural_days" and natural_days is not None) else days
        )
        due_list = (
            filter_due_days(base_days, now=now, due_hhmm=m["due_time"], enabled_at=m["enabled_at"])
            if now
            else base_days
        )
        s_comp = s_part = s_miss = 0
        for d in due_list or []:
            rec = day_records.get(d)
            if code == "live_opinion":
                st = (rec or {}).get("live_opinion_status")
                if st == "ready":
                    s_comp += 1
                elif st == "partial":
                    s_part += 1
                else:
                    s_miss += 1
                continue
            if not rec or rec.get("status") == "missing":
                s_miss += 1
                continue
            code_set = resolve_missing_codes(rec)
            if code in code_set or "all_required" in code_set:
                s_miss += 1
            elif code == "stocks" and (code_set & STOCK_ROW_DEFECT_CODES):
                s_part += 1
            elif code == "dt_pool" and "dt_detail" in code_set:
                s_part += 1
            elif int(rec.get("conflict_count") or 0) > 0 and code in (
                "zt_pool",
                "dt_pool",
                "zb_pool",
            ):
                s_part += 1
            else:
                s_comp += 1
        den = len(due_list or [])
        s_rate = round(100.0 * s_comp / den, 1) if den > 0 else None
        cal_label = "自然日" if m["calendar"] == "natural_days" else "交易日"
        by_source.append(
            dict(
                code=code,
                label=s["label"],
                required=s["required"],
                enabled=True,
                due_time=m["due_time"],
                calendar=m["calendar"],
                due_days=den,
                complete_days=s_comp,
                partial_days=s_part,
                missing_days=s_miss,
                completeness_rate=s_rate,
                note=(
                    f"{cal_label}完整 {s_comp}/{den}，部分 {s_part}，缺失 {s_miss}"
                    if den > 0
                    else f"无已到期{cal_label}"
                ),
            )
        )

    total = len(days)
    rate = round(100.0 * complete / total, 1) if total > 0 else None
    note = (
        f"完整 {complete}/{total} 日"
        + (f"，部分 {partial} 日，缺失 {missing} 日" if total > 0 else "")
        + (f"，跨池冲突 {conflict_days} 日" if conflict_days > 0 else "")
        if total > 0
        else "当前区间内无已到期应采交易日。"
    )
    return dict(
        calendar_known=True,
        expected_count=total,
        complete_count=complete,
        partial_count=partial,
        missing_count=missing,
        conflict_days=conflict_days,
        completeness_rate=rate,
        completeness_note=note,
        by_source=by_source,
        rows=rows,
    )

"""Pure helpers for archive field mapping, schedule templates, and completeness metrics."""

from __future__ import annotations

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


def compute_quality(expected_days: list[str] | None, day_records: dict[str, dict]):
    """Compute strict completeness metrics without fabricating ratios on unknown calendars.

    Each entry in `day_records` maps day -> {"status": "complete"|"partial"|"missing", ...}.
    Duplicate retries for the same day must already be deduplicated by day key.
    """
    if expected_days is None:
        return dict(
            calendar_known=False,
            expected_count=None,
            complete_count=None,
            partial_count=None,
            missing_count=None,
            completeness_rate=None,
            completeness_note="交易日历未知，暂不计算完整率。",
            rows=[],
        )
    # Deduplicate and keep sorted order; closed/non-due days are excluded by caller.
    days = sorted(dict.fromkeys(expected_days))
    complete = partial = missing = 0
    rows = []
    for day in days:
        rec = day_records.get(day) or {
            "status": "missing",
            "missing_fields": ["全部必需数据"],
            "errors": ["未采集"],
        }
        status = rec.get("status")
        if status == "complete":
            complete += 1
        elif status == "partial":
            partial += 1
        else:
            status = "missing"
            missing += 1
        rows.append(
            dict(
                date=day,
                status=status,
                observed=rec.get("observed"),
                version=rec.get("version"),
                missing_fields=list(rec.get("missing_fields") or []),
                errors=list(rec.get("errors") or []),
                backfillable=rec.get("backfillable"),
                task_id=rec.get("task_id"),
                source=rec.get("source"),
            )
        )
    total = len(days)
    rate = round(100.0 * complete / total, 1) if total > 0 else None
    note = (
        f"完整 {complete}/{total} 日"
        + (f"，部分 {partial} 日，缺失 {missing} 日" if total > 0 else "")
        if total > 0
        else "当前区间内无已到期应采交易日。"
    )
    return dict(
        calendar_known=True,
        expected_count=total,
        complete_count=complete,
        partial_count=partial,
        missing_count=missing,
        completeness_rate=rate,
        completeness_note=note,
        rows=rows,
    )

"""Display-only activity and disagreement indicators on independently dated observations."""

from datetime import datetime

from ai_quant_assistant.providers.market_heat import SHANGHAI
from ai_quant_assistant.research import investor_topics
from ai_quant_assistant.research.market_sentiment import weighted_score

WINDOW = 60
MIN_HISTORY = 20
DISPLAY = 90


def _check(day, kind, row):
    """Validate the aggregates before using them as denominators or history."""
    if not isinstance(row, dict) or row.get("status") != "ready":
        return (
            "样本未采全"
            if isinstance(row, dict) and row.get("status") == "partial"
            else "缺少有效记录"
        )
    try:
        stamp = datetime.fromisoformat(row["observed"])
        if (
            row.get("day", day) != day
            or stamp.tzinfo is None
            or stamp.astimezone(SHANGHAI).date().isoformat() != day
        ):
            return "采集日期不符"
        fields = {
            "vote": ("up", "down", "total"),
            "forum": ("count", "target", "bullish", "bearish", "neutral", "posts"),
            "snowball": ("discussions", "count"),
        }[kind]
        if any(type(row[k]) is not int or not 0 <= row[k] <= 10**15 for k in fields):
            return "计数异常"
        if kind == "vote" and row["up"] + row["down"] != row["total"]:
            return "票数不符"
        if kind == "forum":
            if not (0 < row["count"] == row["target"] <= 20):
                return "股吧覆盖不足"
            if row["bullish"] + row["bearish"] + row["neutral"] != row["posts"]:
                return "标题数量不符"
        if kind == "snowball" and row["count"] != 200:
            return "讨论榜未满 200 只"
    except (KeyError, ValueError, TypeError, OverflowError):
        return "采集时间或字段异常"
    return None


def _observed(row):
    return (
        datetime.fromisoformat(row["observed"]).astimezone(SHANGHAI).isoformat(timespec="seconds")
    )


def _composite(parts, minimum):
    score, breakdown, weight = weighted_score(
        [item["name"] for item in parts],
        [item["weight"] for item in parts],
        [item["value"] for item in parts],
        [item["reason"] for item in parts],
        min_weight=minimum,
    )
    for item, detail in zip(parts, breakdown, strict=True):
        detail.update(evidence=item["evidence"], observed=item["observed"])
    return dict(score=score, weight=weight, parts=breakdown)


def topic_history(forums, *, close):
    rows = []
    for day, forum in sorted(forums.items()):
        reason = _check(day, "forum", forum)
        observed = _observed(forum) if not reason else None
        if close and observed and observed[11:16] < "15:00":
            reason = "不属于收盘时段"
        if isinstance(forum, dict) and (forum.get("demo") or forum.get("source") == "模拟数据"):
            reason = "模拟记录无法用于真实分析"
        row = investor_topics.observation(forum, reason)
        if isinstance(forum, dict):
            if forum.get("status") == "failed":
                row["reason"] = "股吧采集失败，请到市场热度查看原因"
            if not close and not reason:
                method = forum.get("method")
                if method in ("人气榜及热门概念", "成交额前 10（备用）"):
                    row["method"] = method
            if forum.get("last_error") and not reason:
                row["retained"] = True
        rows.append(dict(day=day, observed=observed, **row))
    investor_topics.add_divergence(rows)
    return {row["day"]: row for row in rows}


def behavior_series(archive, *, close=False):
    """Take only the previous 60 snapshots. Ties occupy the middle of their range."""
    topics = topic_history(
        {d: r.get("forum") if isinstance(r, dict) else None for d, r in archive.items()},
        close=close,
    )
    past = {"snowball": [], "vote": []}
    output = []
    for day, sources in sorted(archive.items()):
        sources = sources if isinstance(sources, dict) else {}
        activity, split = [], []
        for kind, label, weight, field in [
            ("snowball", "雪球近七日讨论", 60, "discussions"),
            ("vote", "百度上证投票", 40, "total"),
        ]:
            row = sources.get(kind)
            reason = _check(day, kind, row)
            current = row[field] if not reason else None
            observed = _observed(row) if not reason else None
            history = [x for x in past[kind][-WINDOW:] if x is not None]
            n = len(history)
            value = None
            evidence = f"历史 {n} 次"
            if current is not None:
                evidence = f"{current:,} 次 · " + evidence
                if n < MIN_HISTORY:
                    reason = f"还需 {MIN_HISTORY - n} 次可比记录"
                else:
                    lower = sum(x < current for x in history)
                    ties = history.count(current)
                    value = 100 * (lower + 0.5 * ties) / n
                    evidence += f" · 低于本次 {lower} 次，同值 {ties} 次"
            activity.append(
                dict(
                    name=label,
                    weight=weight,
                    value=value,
                    reason=reason,
                    evidence=evidence,
                    observed=observed,
                )
            )
            past[kind].append(current)
        for kind, label, up, down, threshold in [
            ("vote", "百度上证投票", "up", "down", 30),
            ("forum", "股吧标题", "bullish", "bearish", 10),
        ]:
            row = sources.get(kind)
            reason = _check(day, kind, row)
            value = observed = None
            evidence = "—"
            if not reason:
                a, b = row[up], row[down]
                observed = _observed(row)
                evidence = f"多 {a:,} · 空 {b:,}"
                if kind == "forum":
                    evidence += f" · 中性 {row['neutral']:,} · {row['count']} 个股吧"
                if a + b < threshold:
                    reason = f"有效方向样本不足 {threshold} 条"
                else:
                    value = 200 * min(a, b) / (a + b)
            split.append(
                dict(
                    name=label,
                    weight=50,
                    value=value,
                    reason=reason,
                    evidence=evidence,
                    observed=observed,
                )
            )
        warnings = [
            name + "最近一次更新失败，沿用同日上次成功记录"
            for key, name in [("vote", "百度"), ("snowball", "雪球"), ("forum", "股吧")]
            if isinstance(sources.get(key), dict) and sources[key].get("last_error")
        ]
        output.append(
            dict(
                date=day,
                topics=topics[day],
                activity=_composite(activity, 60),
                split=_composite(split, 50),
                warnings=warnings,
            )
        )
    return output[-DISPLAY:]

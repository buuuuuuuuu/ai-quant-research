"""Descriptive forward index changes from archived close observations only."""

from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass
from itertools import pairwise
from math import isfinite, prod
from statistics import fmean, median
from typing import Literal

from ai_quant_assistant.research.investor_topics import PAIRS, TOPICS, labels

Dimension = Literal[
    "money",
    "attention",
    "quadrant",
    "family",
    "novice",
    "veteran",
    "frenzy",
    "panic",
    "experience",
    "emotion",
]
TOPIC_BANDS = ("低于 1", "1 至不足 3", "3 至不足 5", "5 至 100")
MIN_SAMPLES = 60
BANDS = ("低于 30", "30 至不足 50", "50 至不足 70", "70 至 100")
QUADRANTS = ("冰点", "恐慌 / 分歧", "温和上行", "亢奋")


@dataclass(frozen=True)
class Snapshot:
    change: float | None
    money: float | None
    attention: float | None
    topics: dict | None = None


@dataclass(frozen=True)
class Session:
    day: str
    number: int | None
    previous: str | None
    following: str | None


def _group(point: Snapshot, dimension: Dimension) -> str | None:
    if dimension in PAIRS:
        return (point.topics or {}).get("groups", {}).get(dimension)
    if dimension in TOPICS:
        score = (point.topics or {}).get("scores", {}).get(dimension)
        return None if score is None else TOPIC_BANDS[bisect_right((1, 3, 5), score)]
    if dimension == "quadrant":
        if point.money is None or point.attention is None:
            return None
        return QUADRANTS[2 * (point.money >= 50) + (point.attention >= 50)]
    score = getattr(point, dimension)
    return None if score is None else BANDS[bisect_right((30, 50, 70), score)]


def _outcome(points, sessions, index, horizon, last_day):
    window = sessions[index : index + horizon + 1]
    factors = []
    for left, right in pairwise(window):
        if (
            left.number is None
            or right.number != left.number + 1
            or right.previous != left.day
            or left.following != right.day
        ):
            return "calendar_gap", None, None, right.day
        point = points.get(right.day)
        if (
            point is None
            or point.change is None
            or not isfinite(point.change)
            or not -100 < point.change <= 100
        ):
            return "missing_change", None, None, right.day
        factors.append(1 + point.change / 100)
    if len(factors) < horizon:
        if window[-1].day < last_day:
            return "calendar_gap", None, None, last_day
        return "pending", None, None, None
    return "ok", window[-1].day, round(100 * (prod(factors) - 1), 10), None


def _summary(values):
    return dict(
        count=len(values),
        mean=round(fmean(values), 6) if values else None,
        median=round(median(values), 6) if values else None,
        up_rate=round(100 * sum(v > 0 for v in values) / len(values), 4) if values else None,
    )


def study(
    points: dict[str, Snapshot],
    sessions: list[Session],
    dimension: Dimension,
    horizon: int | None,
    cutoff: str,
):
    """Inputs are keyed by ISO session day. Never count the signal day's change."""
    if horizon not in (None, 1, 5, 10, 20):
        raise ValueError("不支持的观察期限")
    days = sorted(day for day in points if day <= cutoff)
    sessions = [s for s in sessions if s.day <= cutoff]
    positions = {s.day: i for i, s in enumerate(sessions)}
    groups = {day: _group(points[day], dimension) for day in days}
    scored = sum(group is not None for group in groups.values())
    verified = sum(group is not None and day in positions for day, group in groups.items())
    status = (
        "collecting"
        if scored < MIN_SAMPLES
        else "calendar_required"
        if verified < MIN_SAMPLES
        else "ready"
    )
    result = dict(
        status=status,
        dimension=dimension,
        horizon=horizon,
        minimum=MIN_SAMPLES,
        snapshots=len(days),
        scored=scored,
        verified=verified,
        start=days[0] if days else None,
        end=days[-1] if days else None,
        cutoff=cutoff,
        calendar_end=sessions[-1].day if sessions else None,
    )
    if horizon is None or status != "ready":
        return result

    names = QUADRANTS if dimension == "quadrant" else BANDS
    if dimension in TOPICS:
        names = TOPIC_BANDS
    elif dimension in PAIRS:
        names = labels(dimension)
    buckets = {name: [] for name in names}
    rows = []
    for day in reversed(days):
        point = points[day]
        group = groups[day]
        end = change = gap = None
        if group is None:
            reason = "missing_score"
        elif day not in positions:
            reason = "calendar_missing"
        else:
            reason, end, change, gap = _outcome(points, sessions, positions[day], horizon, days[-1])
            if change is not None:
                buckets[group].append(change)
        detail = {}
        if dimension in TOPICS or dimension in PAIRS:
            topic = point.topics or {}
            detail = dict(
                titles=topic.get("titles"),
                bars=topic.get("bars"),
                observed=topic.get("observed"),
                reason=topic.get("reason"),
            )
            if dimension in PAIRS:
                detail["changes"] = [topic.get("delta", {}).get(k) for k in PAIRS[dimension]]
                if group is None and not detail["reason"]:
                    detail["reason"] = "前五次快照不完整"
            else:
                detail.update(
                    score=topic.get("scores", {}).get(dimension),
                    hits=topic.get("hits", {}).get(dimension),
                )
        rows.append(
            dict(
                **detail,
                day=day,
                money=point.money,
                attention=point.attention,
                group=group,
                status=reason,
                end=end,
                change=change,
                gap=gap,
            )
        )
    valid = [r["change"] for r in rows if r["status"] == "ok"]
    overall = _summary(valid)
    stats = [
        dict(
            group=name,
            **_summary(values),
            difference=round(fmean(values) - fmean(valid), 6) if values else None,
        )
        for name, values in buckets.items()
    ]
    return dict(
        **result,
        overall=overall,
        groups=stats,
        rows=rows,
        counts=dict(Counter(r["status"] for r in rows)),
    )

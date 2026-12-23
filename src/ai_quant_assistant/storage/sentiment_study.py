"""Read only small archived fields. Never reconstruct missing scores from today's lists."""

import json
import logging
from dataclasses import replace
from datetime import date, datetime
from math import isfinite

import pyarrow.parquet as pq

from ai_quant_assistant.providers.market_heat import SHANGHAI
from ai_quant_assistant.research.investor_behavior import topic_history
from ai_quant_assistant.research.sentiment_study import Session, Snapshot
from ai_quant_assistant.storage.investor_behavior import closing_opinion

log = logging.getLogger(__name__)


def _observed(stamp, day):
    observed = datetime.fromisoformat(stamp)
    if observed.tzinfo is None:
        return False
    local = observed.astimezone(SHANGHAI)
    return local.date().isoformat() == day and local.hour >= 15


def _field(path, key, day):
    if not path.exists():
        return None
    try:
        with pq.ParquetFile(path) as file:
            meta = json.loads(file.metadata.metadata[key])
            if meta["date"] != day or meta.get("source") == "模拟数据":
                return None
            if key == b"attention":
                if any(
                    not _observed(s["observed"], day)
                    for s in meta["sources"]
                    if s["count"] is not None
                ):
                    return None
                value = meta["score"]
            elif not _observed(meta["observed"], day):
                return None
            elif key == b"heat":
                value = meta["benchmark"]
            else:
                (row,) = file.read(columns=["day", "score"], use_threads=False).to_pylist()
                if row["day"] != day:
                    return None
                value = row["score"]
        if type(value) in (int, float) and isfinite(value):
            if key == b"heat" or 0 <= value <= 100:
                return value
    except (ValueError, KeyError, TypeError, OSError, OverflowError, AttributeError):
        log.warning("Invalid archived %s observation on %s", key, day)
    return None


def read_archive(store, database, cutoff, *, include_topics=False):
    points = {}
    for day in store.dates():
        if day > cutoff:
            continue
        try:
            date.fromisoformat(day)
        except ValueError:
            continue
        points[day] = Snapshot(
            _field(store.path(day), b"heat", day),
            _field(store.sentiment.path(day), b"sentiment", day),
            _field(store.attention.path(day), b"attention", day),
        )
    if include_topics:
        topics = topic_history(
            {day: closing_opinion(store, day, "forum") for day in points}, close=True
        )
        points = {d: replace(point, topics=topics[d]) for d, point in points.items()}
    if not points or not database.path.exists():
        return points, []
    with database.connect(read_only=True) as conn:
        calendar = conn.execute(
            """SELECT trade_date, session_no, previous_open_date, next_open_date
               FROM trading_calendar WHERE exchange='SSE' AND is_open
               AND source NOT LIKE 'fixture%' AND trade_date BETWEEN ? AND ?
               ORDER BY trade_date""",
            [min(points), cutoff],
        ).fetchall()
    return points, [
        Session(day.isoformat(), n, prev and prev.isoformat(), nxt and nxt.isoformat())
        for day, n, prev, nxt in calendar
    ]

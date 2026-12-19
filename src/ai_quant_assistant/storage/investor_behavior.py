"""Read a bounded set of live OR closing snapshots. No network, repair, or writes."""

from datetime import date

from ai_quant_assistant.research.investor_behavior import DISPLAY, WINDOW, behavior_series

READ_ERRORS = (ValueError, KeyError, TypeError, AttributeError, OSError, IndexError)


def closing_opinion(heat, day, kind):
    try:
        row = heat.opinion(day, kind)
        if row.get("source") != "模拟数据" and not row.get("demo"):
            return row
    except READ_ERRORS:
        pass
    return None


def _closing(heat, day):
    sources = {}
    for kind in ("vote", "forum"):
        sources[kind] = closing_opinion(heat, day, kind)
    try:
        record = heat.attention.summary(day)
        if record.get("date") == day:
            snow = next((item for item in record["sources"] if item["key"] == "tweet7d"), None)
            if snow:
                sources["snowball"] = dict(
                    status="ready",
                    count=snow["count"],
                    observed=snow["observed"],
                    discussions=record["raw"]["tweet7d"],
                )
    except READ_ERRORS:
        sources["snowball"] = None
    return sources


def _days(values, today):
    days = []
    for day in values:
        try:
            if date.fromisoformat(day).isoformat() == day and day <= today:
                days.append(day)
        except ValueError:
            continue
    return sorted(days)[-(WINDOW + DISPLAY) :]


def market_behavior(heat, live, mode, today):
    dates = {"live": _days(live.dates(), today), "close": _days(heat.dates(), today)}
    if mode == "auto":
        mode = "close" if dates["close"][-1:] > dates["live"][-1:] else "live"
    archive = {}
    for day in dates[mode]:
        try:
            archive[day] = live.sources(day) if mode == "live" else _closing(heat, day)
        except READ_ERRORS:
            archive[day] = {}
    return dict(mode=mode, rows=behavior_series(archive, close=mode == "close"), demo=False)

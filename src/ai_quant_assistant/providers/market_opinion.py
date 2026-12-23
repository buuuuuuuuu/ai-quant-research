"""Opt-in, read-only opinion samples. Discard forum text and author fields immediately."""

import json
import re
from datetime import datetime
from time import monotonic, sleep

from curl_cffi import requests

from ai_quant_assistant.providers.market_heat import FEED_ERRORS, SHANGHAI, FeedError, _reason
from ai_quant_assistant.research import investor_topics

VOTE = "https://finance.pae.baidu.com/vapi/v1/stockvoterecords"
FORUM = "https://guba.eastmoney.com/list,{}.html"
UP = re.compile("看涨|看多|涨停|拉升|突破|利好|起飞|大涨")
DOWN = re.compile("看跌|看空|跌停|跳水|破位|利空|崩盘|大跌")
UNCLEAR = re.compile("不|没|无|别|难以|[?？]|能否|是否|吗")


def now():
    return datetime.now(SHANGHAI)


def number(value):
    if not re.fullmatch(r"[0-9]{1,12}", str(value)):
        raise FeedError("计数格式异常")
    return int(value)


def vote_counts(up, down):
    total = up + down
    return dict(up=up, down=down, total=total, up_pct=round(up * 100 / total, 2) if total else None)


def parse_vote(data):
    record = data["Result"]["voteRecords"]
    if (
        str(data["ResultCode"]) != "0"
        or record["code"] != "000001"
        or record["market"] != "ab"
        or record["finance_type"] != "index"
        or record["selectType"] != "day"
    ):
        raise FeedError("非上证指数当日投票")
    rows = [item for item in record["voteRes"] if item["type"] == "day"]
    if len(rows) != 1:
        raise FeedError("当日投票缺失或重复")
    return vote_counts(number(rows[0]["voteUp"]), number(rows[0]["voteDown"]))


def classify(title):
    up, down = bool(UP.search(title)), bool(DOWN.search(title))
    if up == down or UNCLEAR.search(title):
        return "neutral"
    return "bullish" if up else "bearish"


def parse_forum(text, code, day, *, include_topics=False):
    marker = re.search(r"\bvar\s+article_list\s*=\s*", text)
    if not marker:
        raise FeedError("列表结构已变化")
    data, _ = json.JSONDecoder().raw_decode(text, marker.end())
    if data["bar_code"] != code or data["rc"] != 1 or not data["re"]:
        raise FeedError("未返回对应股吧列表")
    page_time = datetime.fromisoformat(data["time"])
    if page_time.tzinfo is None or page_time.astimezone(SHANGHAI).date().isoformat() != day:
        raise FeedError("列表日期不一致")
    if not any(row.get("stockbar_code") == code for row in data["re"]):
        raise FeedError("没有可核对的本股记录")
    totals = dict(posts=0, reads=0, comments=0, bullish=0, bearish=0, neutral=0)
    if include_topics:
        totals["topics"] = investor_topics.empty_counts()
    seen = set()
    for item in data["re"]:
        if (
            item.get("stockbar_code") != code
            or item["post_type"] != 0
            or item["post_top_status"] != 0
        ):
            continue
        published = datetime.fromisoformat(item["post_publish_time"])
        if published.tzinfo is not None:
            published = published.astimezone(SHANGHAI)
        if published.date().isoformat() != day:
            continue
        key = number(item["post_id"])
        if key in seen:
            continue
        seen.add(key)
        totals["posts"] += 1
        totals[classify(item["post_title"])] += 1
        if include_topics:
            investor_topics.count_title(totals["topics"], item["post_title"])
        totals["reads"] += number(item["post_click_count"])
        totals["comments"] += number(item["post_comment_count"])
    return totals


def fetch(url, timeout, params=None):
    try:
        response = requests.get(
            url,
            params=params,
            timeout=timeout,
            allow_redirects=False,
            headers={"Referer": "https://gushitong.baidu.com/"} if url == VOTE else {},
        )
    except requests.RequestsError as exc:
        raise FeedError("连接失败或超时") from exc
    if response.status_code != 200:
        raise FeedError(f"HTTP {response.status_code}")
    return response


def collect_vote():
    params = dict(
        code="000001",
        market="ab",
        finance_type="index",
        select_type="day",
        from_smart_app="0",
        method="query",
        finClientType="pc",
    )
    return parse_vote(fetch(VOTE, 12, params).json())


def sample_codes(rows, ranks):
    stocks = {
        r["key"]: r["amount"]
        for r in rows
        if r["kind"] == "stock" and re.fullmatch("[0-9]{6}", r["key"])
    }
    codes = sorted(stocks.keys() & ranks.keys(), key=lambda c: (ranks[c], c))[:10]
    boards = sorted(
        (r for r in rows if r["kind"] == "concept" and r["score"] is not None),
        key=lambda r: (-r["score"], r["key"]),
    )[:5]
    for board in boards:
        available = stocks.keys() & set(board["members"])
        codes.extend(sorted(available, key=lambda c: (-stocks[c], c))[:2])
    return list(dict.fromkeys(codes))


def collect_forum(day, codes, saved, report):
    if not codes:
        raise FeedError("缺少可抽样的人气榜或概念成分")
    samples = dict(saved)
    deadline = monotonic() + 75
    error = None
    for code in codes:
        if code in samples:
            continue
        if now().date().isoformat() != day:
            raise FeedError("采集跨日")
        report(f"股吧抽样，已完成 {len(samples)}/{len(codes)} 只")
        sleep(1)
        remaining = deadline - monotonic()
        if remaining <= 0:
            error = "已达到抽样时限"
            break
        try:
            row = parse_forum(
                fetch(FORUM.format(code), min(12, remaining)).text, code, day, include_topics=True
            )
            samples[code] = dict(**row, observed=now().isoformat(timespec="seconds"))
        except FEED_ERRORS as exc:
            error = _reason(exc)
            if error in ("HTTP 403", "HTTP 429", "列表结构已变化"):
                break
    totals = {
        k: sum(r[k] for r in samples.values()) if samples else None
        for k in ("posts", "reads", "comments", "bullish", "bearish", "neutral")
    }
    return dict(
        **totals,
        topics=investor_topics.combine(samples) if set(samples) == set(codes) else None,
        samples=samples,
        count=len(samples),
        target=len(codes),
        error=error,
    )

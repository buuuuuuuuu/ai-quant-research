"""Optional public leaderboards. Publish only validated whole responses per source."""

import logging
import re
from datetime import datetime
from time import monotonic

from curl_cffi import requests

from ai_quant_assistant.providers.market_heat import (
    DATA_CENTER,
    FEED_ERRORS,
    SHANGHAI,
    FeedError,
    _number,
    _reason,
)

XQ = "https://xueqiu.com/service/v5/stock/screener/screen"
BAIDU = "https://finance.pae.baidu.com/selfselect/listsugrecomm"
SURGE = "https://emappdata.eastmoney.com/stockrank/getAllHisRcList"
log = logging.getLogger(__name__)


def _code(value, prefixed=False):
    if not re.fullmatch(r"(?:SH|SZ|BJ)[0-9]{6}" if prefixed else r"[0-9]{6}", value):
        raise FeedError("证券代码异常")
    return value[-6:]


def _count(value, signed=False):
    if not re.fullmatch(r"-?[0-9]+" if signed else r"[0-9]+", str(value)):
        raise FeedError("榜单数值异常")
    return int(value)


def _unique(rows, key, value):
    result = {}
    for r in rows:
        code = key(r)
        if code in result:
            raise FeedError("榜单代码重复")
        result[code] = value(r)
    return result


class AttentionFeed:
    def __init__(self, day):
        self.day = day

    def request(self, url, params):
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise FeedError("超过采集时限")
        ref = {
            XQ: "https://xueqiu.com/hq",
            BAIDU: "https://gushitong.baidu.com/",
            SURGE: "https://guba.eastmoney.com/",
            DATA_CENTER: "https://data.eastmoney.com/",
        }
        try:
            response = self.session.request(
                "POST" if url == SURGE else "GET",
                url,
                **({"json": params} if url == SURGE else {"params": params}),
                headers={"Referer": ref[url], "Accept": "application/json"},
                timeout=min(18, remaining),
            )
        except requests.RequestsError as exc:
            raise FeedError("连接失败或超时") from exc
        if response.status_code != 200:
            raise FeedError(f"HTTP {response.status_code}")
        return response.json()

    def surge(self):
        rows = self.request(
            SURGE,
            dict(
                appId="appId01",
                globalId="786e4c21-70dc-435a-93bb-38",
                marketType="",
                pageNo=1,
                pageSize=100,
            ),
        )["data"]
        values = _unique(rows, lambda r: _code(r["sc"], True), lambda r: _count(r["hrcrk"]))
        if len(rows) != 100 or set(values.values()) != set(range(1, 101)):
            raise FeedError("飙升榜不完整")
        return values

    def search(self):
        rows = self.request(
            BAIDU,
            dict(
                bizType="wisexmlnew",
                dsp="iphone",
                product="search",
                style="tablelist",
                market="ab",
                type="今日",
                day=self.day.replace("-", ""),
                hour=datetime.now(SHANGHAI).hour,
                pn=0,
                rn=12,
                finClientType="pc",
            ),
        )["Result"]["list"]["body"]
        if len(rows) != 12 or any(r["market"] != "ab" for r in rows):
            raise FeedError("A 股热搜榜不完整")
        return _unique(rows, lambda r: _code(r["code"]), lambda r: _count(r["heat"]))

    def ranking(self, field):
        # A live leaderboard can shift across pages. Use one fixed, comparable window.
        data = self.request(
            XQ, dict(category="CN", size=200, order="desc", order_by=field, only_count=0, page=1)
        )["data"]
        values = _unique(
            data["list"],
            lambda r: _code(r["symbol"], True),
            lambda r: _count(r[field], signed=field == "follow7d"),
        )
        if (
            len(values) != 200
            or _count(data["count"]) < 200
            or list(values.values()) != sorted(values.values(), reverse=True)
        ):
            raise FeedError("前 200 名不完整或排序异常")
        return values

    def discussion(self):
        """Query just the seven-day discussion leaderboard on explicit request."""
        self.deadline = monotonic() + 20
        with requests.Session(impersonate="chrome") as self.session:
            values = self.ranking("tweet7d")
        return dict(count=len(values), discussions=sum(values.values()))

    def focus(self):
        result = {}
        total = None
        size = 500
        for page in range(1, 51):
            data = self.request(
                DATA_CENTER,
                dict(
                    reportName="RPT_DMSK_TS_STOCKNEW",
                    columns="SECURITY_CODE,TRADE_DATE,FOCUS",
                    sortColumns="SECURITY_CODE",
                    sortTypes="1",
                    pageSize=size,
                    pageNumber=page,
                ),
            )["result"]
            rows = data["data"]
            if total is None:
                total = _count(data["count"])
            if (
                not total
                or _count(data["count"]) != total
                or len(rows) != min(size, total - len(result))
            ):
                raise FeedError("榜单分页缺失或变化")
            for r in rows:
                if r["TRADE_DATE"][:10] != self.day:
                    raise FeedError("尚未发布同日数据")
                code = _code(r["SECURITY_CODE"])
                if code in result:
                    raise FeedError("分页代码重复")
                result[code] = _number(r["FOCUS"])
            if len(result) == total:
                return {k: v for k, v in result.items() if v is not None}
        raise FeedError("榜单分页超限")

    def collect(self, report, existing=()):
        data, sources, warnings = {}, [], []
        for key, label, fetch, budget in (
            ("surge", "东财飙升", self.surge, 20),
            ("search", "百度热搜", self.search, 20),
            ("tweet7d", "雪球近七日讨论", lambda: self.ranking("tweet7d"), 20),
            ("follow7d", "雪球本周新增关注", lambda: self.ranking("follow7d"), 20),
            ("focus", "千股千评关注指数", self.focus, 65),
        ):
            if key in existing:
                continue
            if datetime.now(SHANGHAI).date().isoformat() != self.day:
                raise FeedError("热情度采集跨日")
            report("采集" + label)
            self.deadline = monotonic() + budget
            try:
                with requests.Session(impersonate="chrome") as self.session:
                    values = fetch()
                if not values:
                    raise FeedError("榜单为空")
                data[key] = values
            except FEED_ERRORS as exc:
                warnings.append(label + "未采集（" + _reason(exc) + "）")
                log.warning("Market attention %s", warnings[-1])
            sources.append(
                dict(
                    key=key,
                    label=label,
                    count=len(data[key]) if key in data else None,
                    observed=datetime.now(SHANGHAI).isoformat(timespec="seconds"),
                )
            )
        return data, sources, warnings

"""Explicit after-close Eastmoney snapshot. No backfilling from today's membership."""

import math
import re
from datetime import datetime
from time import monotonic
from zoneinfo import ZoneInfo

from curl_cffi import requests

SHANGHAI = ZoneInfo("Asia/Shanghai")
BASE = "https://push2.eastmoney.com/api/qt/clist/get"
STOCKS = "m:0 t:6,m:0 t:80,m:1 t:2,m:1 t:23,m:0 t:81 s:2048"
TOKEN = "bd1d9ddb04089700cf9c27f6f7426281"


class FeedError(ValueError):
    pass


def _number(value):
    if value in (None, "", "-", "--"):
        return None
    result = float(value)
    if not math.isfinite(result):
        raise FeedError("行情数值无效")
    return result


class HeatFeed:
    def __init__(self, now=None):
        self.now = now or datetime.now(SHANGHAI)
        self.day = self.now.date().isoformat()
        self.deadline = monotonic() + 240

    def request(self, url, params=None, body=None):
        if monotonic() >= self.deadline:
            raise FeedError("已达到采集时限")
        try:
            response = requests.request(
                "POST" if body else "GET",
                url,
                params=params,
                json=body,
                timeout=10,
                impersonate="chrome",
                headers={"Referer": "https://quote.eastmoney.com/"},
            )
            response.raise_for_status()
            data = response.json()["data"]
            if data is None:
                raise FeedError("无数据")
            return data
        except (requests.RequestsError, KeyError, ValueError, TypeError) as exc:
            raise FeedError("东方财富接口暂不可用或格式变化") from exc

    def listing(self, scope, max_pages=100, top=False):
        rows = {}
        total = None
        for page in range(1, max_pages + 1):
            data = self.request(
                BASE,
                {
                    "pn": page,
                    "pz": 100,
                    "po": 1,
                    "np": 1,
                    "ut": TOKEN,
                    "fltt": 2,
                    "invt": 2,
                    "fid": "f6" if top else "f12",
                    "fs": scope,
                    "fields": "f12,f14,f3,f6,f100,f124",
                },
            )
            if total is None:
                total = int(data["total"])
            batch = data["diff"]
            if not isinstance(batch, list) or total != int(data["total"]) or total <= 0:
                raise FeedError("行情分页发生变化")
            for item in batch:
                code = item["f12"]
                if not isinstance(code, str) or code in rows:
                    raise FeedError("证券代码重复或格式异常")
                rows[code] = item
            if len(rows) == total or (top and len(rows) >= min(16, total)):
                return rows
        raise FeedError("行情分页不完整")

    def benchmark(self):
        data = self.request(
            "https://push2his.eastmoney.com/api/qt/stock/kline/get",
            {
                "secid": "1.000300",
                "fields1": "f1,f2,f3,f4,f5,f6",
                "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
                "klt": 101,
                "fqt": 0,
                "end": "20500101",
                "lmt": 2,
                "ut": TOKEN,
            },
        )
        fields = data["klines"][-1].split(",")
        pct = _number(fields[8])
        if data["code"] != "000300" or fields[0] != self.day or pct is None:
            raise FeedError("未取得今日沪深300收盘数据，请在交易日收盘后更新。")
        return pct

    def limits(self, up):
        data = self.request(
            "https://push2ex.eastmoney.com/getTopic" + ("ZT" if up else "DT") + "Pool",
            {
                "ut": "7eea3edcaed734bea9cbfc24409ed989",
                "dpt": "wz.ztzt",
                "Pageindex": 0,
                "pagesize": 10000,
                "sort": "fbt:asc" if up else "fund:asc",
                "date": self.day.replace("-", ""),
            },
        )
        rows = data["pool"]
        values = {row["c"]: int(row["lbc"]) if up else 1 for row in rows}
        if (
            len(values) != int(data.get("tc", len(rows)))
            or len(rows) != len(values)
            or any(not re.fullmatch(r"[0-9]{6}", c) or v < 1 for c, v in values.items())
        ):
            raise FeedError("涨跌停池缺失或重复")
        return values

    def popularity(self):
        rows = self.request(
            "https://emappdata.eastmoney.com/stockrank/getAllCurrentList",
            body={
                "appId": "appId01",
                "globalId": "786e4c21-70dc-435a-93bb-38",
                "marketType": "",
                "pageNo": 1,
                "pageSize": 100,
            },
        )
        ranks = {r["sc"][2:]: int(r["rk"]) for r in rows}
        if (
            len(rows) != 100
            or set(ranks.values()) != set(range(1, 101))
            or any(not re.fullmatch(r"[0-9]{6}", c) for c in ranks)
        ):
            raise FeedError("人气榜不完整")
        return ranks

    def stocks(self):
        rows = self.listing(STOCKS)
        stocks = {}
        for code, r in rows.items():
            change, amount = _number(r["f3"]), _number(r["f6"])
            if change is None or not amount or amount < 0 or not re.fullmatch(r"[0-9]{6}", code):
                continue
            if datetime.fromtimestamp(int(r["f124"]), SHANGHAI).date() != self.now.date():
                continue
            sector = r.get("f100")
            stocks[code] = dict(
                name=str(r["f14"]),
                amount=amount,
                change=change,
                industry=sector if isinstance(sector, str) and sector not in ("-", "--") else "",
            )
        if len(stocks) < 1000 or len(stocks) < 0.9 * len(rows):
            raise FeedError("当日有效股票不足全表的 90% 或少于 1,000 家，保留旧快照。")
        return stocks, len(rows)

    def fetch(self, report):
        if self.now.weekday() >= 5 or self.now.hour < 15:
            raise FeedError("仅在交易日北京时间 15 点后采集当日收盘快照。")
        report("核对沪深300收盘日")
        benchmark = self.benchmark()
        report("读取 A 股收盘行情")
        stocks, count = self.stocks()
        warnings = []
        if not any(s["industry"] for s in stocks.values()):
            warnings.append("缺少行业分类，行业榜及个股联动分不可用")

        def optional(label, fn):
            report("读取" + label)
            try:
                return fn()
            except (KeyError, TypeError, IndexError, ValueError, OverflowError, OSError):
                warnings.append(label + "不可用")
                return None

        up = optional("涨停池", lambda: self.limits(True))
        down = optional("跌停池", lambda: self.limits(False))
        ranks = optional("人气榜", self.popularity)
        boards = optional("概念榜", lambda: self.listing("m:90 t:3 f:!50", top=True))
        concepts = {}
        for code, item in list((boards or {}).items())[:16]:
            if not re.fullmatch(r"BK[0-9]{3,8}", code):
                continue

            def collect(board=code):
                return sorted(stocks.keys() & self.listing(f"b:{board} f:!50", max_pages=25).keys())

            members = optional(code + " 成分", collect)
            if members:
                concepts[code] = {"name": str(item.get("f14") or code), "members": members}
        return dict(
            date=self.day,
            benchmark=benchmark,
            stocks=stocks,
            up=up,
            down=down,
            ranks=ranks,
            concepts=concepts,
            count=count,
            warnings=warnings,
        )

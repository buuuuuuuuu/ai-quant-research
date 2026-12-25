"""Explicit after-close snapshot with independent quote and benchmark fallbacks. No backfilling from today's membership."""

import logging
import math
import re
from datetime import datetime
from time import monotonic, sleep
from zoneinfo import ZoneInfo

from curl_cffi import requests

log = logging.getLogger(__name__)
DATA_CENTER = "https://datacenter-web.eastmoney.com/api/data/v1/get"
TENCENT = "https://qt.gtimg.cn/q=sh000300"
SHANGHAI = ZoneInfo("Asia/Shanghai")
BASE = "https://push2.eastmoney.com/api/qt/clist/get"
STOCKS = "m:0 t:6,m:0 t:80,m:1 t:2,m:1 t:23,m:0 t:81 s:2048"
TOKEN = "bd1d9ddb04089700cf9c27f6f7426281"


FEED_ERRORS = (KeyError, TypeError, AttributeError, IndexError, ValueError, OverflowError, OSError)


class FeedError(ValueError):
    pass


class TemporaryFeedError(FeedError):
    """A transport or server error that may clear on a second attempt."""


def _reason(exc):
    return str(exc) if isinstance(exc, FeedError) else "数据格式异常"


def _number(value):
    if value in (None, "", "-", "--"):
        return None
    result = float(value)
    if not math.isfinite(result):
        raise FeedError("行情数值无效")
    return result


def _opt_int(value):
    if value in (None, "", "-", "--"):
        return None
    result = int(value)
    return result if result >= 0 else None


def _fmt_time(value):
    if value in (None, "", "-", "--"):
        return None
    text = str(value).strip()
    if not re.fullmatch(r"[0-9]{1,6}", text):
        return None
    padded = text.zfill(6)
    return f"{padded[0:2]}:{padded[2:4]}:{padded[4:6]}"


class HeatFeed:
    def __init__(self, now=None):
        self.now = now or datetime.now(SHANGHAI)
        self.day = self.now.date().isoformat()
        self.deadline = monotonic() + 300

    def _response(self, url, params=None, body=None):
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise FeedError("已达到采集时限")
        referer = {
            DATA_CENTER: "https://data.eastmoney.com/",
            TENCENT: "https://gu.qq.com/",
        }.get(url, "https://quote.eastmoney.com/")
        try:
            response = requests.request(
                "POST" if body else "GET",
                url,
                params=params,
                json=body,
                timeout=min(12, remaining),
                impersonate="chrome",
                headers={"Referer": referer},
            )
        except requests.exceptions.Timeout as exc:
            raise TemporaryFeedError("请求超时") from exc
        except requests.RequestsError as exc:
            raise TemporaryFeedError("连接失败") from exc
        if response.status_code in {500, 502, 503, 504}:
            raise TemporaryFeedError(f"HTTP {response.status_code}")
        if response.status_code != 200:
            raise FeedError(f"HTTP {response.status_code}")
        return response

    def request(self, url, params=None, body=None):
        response = self._response(url, params, body)
        try:
            payload = response.json()
        except ValueError as exc:
            raise FeedError("返回内容不是 JSON") from exc
        key = "result" if url == DATA_CENTER else "data"
        if not isinstance(payload, dict) or key not in payload:
            raise FeedError("返回格式异常")
        if payload[key] is None:
            raise FeedError("未返回数据")
        return payload[key]

    def listing(self, scope, max_pages=100, top=False, fields="f12,f14,f3,f6,f100,f124"):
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
                    "fields": fields,
                },
            )
            if total is None:
                total = int(data["total"])
            batch = data["diff"]
            if isinstance(batch, dict):
                batch = list(batch.values())
            if not isinstance(batch, list) or total != int(data["total"]) or total <= 0:
                raise FeedError("行情分页发生变化")
            for item in batch:
                code = item["f12"]
                if not isinstance(code, str) or code in rows:
                    raise FeedError("证券代码重复或格式异常")
                rows[code] = item
            if not batch or len(rows) > total:
                raise FeedError("行情分页不完整")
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

    def tencent_benchmark(self):
        raw = self._response(TENCENT).content.decode("gb18030").strip()
        match = re.fullmatch(r'v_sh000300="([^"]+)";?', raw)
        fields = match[1].split("~") if match else []
        if len(fields) < 33 or fields[2] != "000300":
            raise FeedError("沪深300代码或格式异常")
        stamp = datetime.strptime(fields[30], "%Y%m%d%H%M%S")
        if stamp.date() != self.now.date() or stamp.hour < 15:
            raise FeedError("未取得今日沪深300收盘数据，请在交易日收盘后更新。")
        close, previous, pct = map(_number, (fields[3], fields[4], fields[32]))
        if not close or close < 0 or not previous or previous < 0 or pct is None:
            raise FeedError("沪深300收盘值缺失")
        if abs((close / previous - 1) * 100 - pct) > 0.02:
            raise FeedError("沪深300涨跌幅与收盘值不符")
        return pct

    def center_stocks(self, report):
        # Use the latest A-share disclosures only as a roster. All prices, dates,
        # names and industry values must come from the attached live quote fields.
        params = {
            "reportName": "RPT_LICO_FN_CPD",
            "columns": "SECURITY_CODE,SECUCODE",
            "pageSize": 500,
            "sortColumns": "SECURITY_CODE",
            "sortTypes": 1,
            "filter": '(ISNEW="1")(SECURITY_TYPE_CODE="058001001")',
            "quoteColumns": ",".join(
                f"{field}~01~SECURITY_CODE~{field}"
                for field in ("f2", "f3", "f6", "f8", "f124", "f100", "f14", "f21")
            ),
        }
        rows = {}
        page = 1
        while True:
            query = {**params, "pageNumber": page}
            try:
                data = self.request(DATA_CENTER, query)
            except TemporaryFeedError:
                report(f"东方财富数据中心第 {page} 页暂时无法获取，重试一次")
                sleep(0.5)
                data = self.request(DATA_CENTER, query)
            if page == 1:
                total, pages = int(data["count"]), int(data["pages"])
                if not 1 <= pages <= 100 or pages != math.ceil(total / params["pageSize"]):
                    raise FeedError("股票清单页数异常")
            if (int(data["count"]), int(data["pages"])) != (total, pages):
                raise FeedError("股票清单分页变化")
            batch = data["data"]
            if not isinstance(batch, list) or len(batch) != min(
                params["pageSize"], total - len(rows)
            ):
                raise FeedError("股票清单分页不完整")
            for item in batch:
                code = item["SECURITY_CODE"]
                if (
                    not re.fullmatch(r"[0-9]{6}", code)
                    or item["SECUCODE"] not in (code + ".SH", code + ".SZ", code + ".BJ")
                    or code in rows
                ):
                    raise FeedError("股票清单代码重复或异常")
                rows[code] = item
            report(f"东方财富数据中心已读取 {page}/{pages} 页")
            if page == pages:
                return self._valid_stocks(rows)
            page += 1

    def _pool(self, endpoint, sort, pagesize=10000):
        data = self.request(
            f"https://push2ex.eastmoney.com/{endpoint}",
            {
                "ut": "7eea3edcaed734bea9cbfc24409ed989",
                "dpt": "wz.ztzt",
                "Pageindex": 0,
                "pagesize": pagesize,
                "sort": sort,
                "date": self.day.replace("-", ""),
            },
        )
        rows = data.get("pool") or []
        tc = int(data.get("tc", len(rows)))
        if len(rows) != tc:
            raise FeedError("专题股池分页不完整")
        seen = set()
        for row in rows:
            code = row.get("c")
            if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code) or code in seen:
                raise FeedError("专题股池代码缺失或重复")
            seen.add(code)
        return rows

    def limits(self, up):
        rows = self._pool(
            "getTopic" + ("ZT" if up else "DT") + "Pool", "fbt:asc" if up else "fund:asc"
        )
        values = {row["c"]: int(row["lbc"]) if up else 1 for row in rows}
        if any(v < 1 for v in values.values()):
            raise FeedError("涨跌停池连板数异常")
        return values

    def zt_detail(self):
        rows = self._pool("getTopicZTPool", "fbt:asc")
        up = {}
        meta = {}
        for row in rows:
            code = row["c"]
            lbc = int(row["lbc"])
            if lbc < 1:
                raise FeedError("涨停池连板数异常")
            up[code] = lbc
            seal = _number(row.get("fund"))
            meta[code] = dict(
                lbc=lbc,
                fbt=_fmt_time(row.get("fbt")),
                lbt=_fmt_time(row.get("lbt")),
                zbc=_opt_int(row.get("zbc")),
                open_count=_opt_int(row.get("zbc")),
                seal_amount=seal,
                seal_unit="元" if seal is not None else None,
                amount=_number(row.get("amount")),
                price=_number(row.get("p")) / 1000 if _number(row.get("p")) is not None else None,
                change=_number(row.get("zdp")),
                industry=str(row["hybk"]).strip() if row.get("hybk") else None,
                # Eastmoney ZTPool exposes industry (hybk), not verified limit-up reason text.
                reason=None,
                reason_source=None,
            )
        return up, meta

    def dt_detail(self):
        rows = self._pool("getTopicDTPool", "fund:asc")
        down = {}
        meta = {}
        for row in rows:
            code = row["c"]
            down[code] = 1
            seal = _number(row.get("fund"))
            meta[code] = dict(
                fbt=_fmt_time(row.get("fbt")),
                lbt=_fmt_time(row.get("lbt")),
                open_count=_opt_int(row.get("oc") if "oc" in row else row.get("zbc")),
                seal_amount=seal,
                seal_unit="元" if seal is not None else None,
                amount=_number(row.get("amount")),
                price=_number(row.get("p")) / 1000 if _number(row.get("p")) is not None else None,
                change=_number(row.get("zdp")),
                industry=str(row["hybk"]).strip() if row.get("hybk") else None,
                days_down=_opt_int(row.get("days")),
            )
        return down, meta

    def zb_pool(self):
        rows = self._pool("getTopicZBPool", "fbt:asc", pagesize=5000)
        return {
            row["c"]: dict(
                fbt=_fmt_time(row.get("fbt")),
                zbc=_opt_int(row.get("zbc")),
                open_count=_opt_int(row.get("zbc")),
                amount=_number(row.get("amount")),
                price=_number(row.get("p")) / 1000 if _number(row.get("p")) is not None else None,
                change=_number(row.get("zdp")),
                industry=str(row["hybk"]).strip() if row.get("hybk") else None,
            )
            for row in rows
        }

    def yesterday_zt_pool(self):
        rows = self._pool("getYesterdayZTPool", "zs:desc", pagesize=5000)
        return {
            row["c"]: dict(
                change=_number(row.get("zdp")),
                lbc=_opt_int(row.get("lbc")),
                price=_number(row.get("p")) / 1000 if _number(row.get("p")) is not None else None,
                amount=_number(row.get("amount")),
                fbt=_fmt_time(row.get("yfbt")),
                industry=str(row["hybk"]).strip() if row.get("hybk") else None,
            )
            for row in rows
        }

    def board_listing(self, kind):
        scope = "m:90 t:2 f:!50" if kind == "industry" else "m:90 t:3 f:!50"
        raw = self.listing(
            scope,
            max_pages=25,
            top=False,
            fields="f12,f14,f3,f6,f8,f104,f105,f128,f136,f140",
        )
        items = []
        for code, row in raw.items():
            if not re.fullmatch(r"BK[0-9]{3,8}", code):
                continue
            name = str(row.get("f14") or "").strip()
            if not name or name in ("-", "--"):
                continue
            leader_name = row.get("f128")
            leader_code = row.get("f140")
            items.append(
                dict(
                    code=code,
                    kind=kind,
                    name=name,
                    change=_number(row.get("f3")),
                    amount=_number(row.get("f6")),
                    turnover=_number(row.get("f8")),
                    adv=_opt_int(row.get("f104")),
                    dec=_opt_int(row.get("f105")),
                    leader_name=(
                        str(leader_name)
                        if isinstance(leader_name, str) and leader_name not in ("", "-", "--")
                        else None
                    ),
                    leader_code=(
                        str(leader_code)
                        if isinstance(leader_code, str) and re.fullmatch(r"[0-9]{6}", leader_code)
                        else None
                    ),
                    leader_change=_number(row.get("f136")),
                )
            )
        return items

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
        return self._valid_stocks(self.listing(STOCKS, fields="f12,f14,f3,f6,f100,f124,f21,f2,f8"))

    def _valid_stocks(self, rows):
        stocks = {}
        for code, r in rows.items():
            change, amount = _number(r["f3"]), _number(r["f6"])
            if change is None or not amount or amount < 0 or not re.fullmatch(r"[0-9]{6}", code):
                continue
            if not isinstance(r.get("f14"), str) or r["f14"] in ("", "-", "--"):
                continue
            if r.get("f124") in (None, "", "-", "--"):
                continue
            stamp = datetime.fromtimestamp(int(r["f124"]), SHANGHAI)
            if stamp.date() != self.now.date() or stamp.hour < 15:
                continue
            try:
                cap = _number(r.get("f21"))
            except FEED_ERRORS:
                cap = None
            try:
                price = _number(r.get("f2"))
            except FEED_ERRORS:
                price = None
            if price is not None and price <= 0:
                price = None
            try:
                turn = _number(r.get("f8"))
            except FEED_ERRORS:
                turn = None
            if turn is not None and turn < 0:
                turn = None
            name = str(r["f14"])
            sector = r.get("f100")
            stocks[code] = dict(
                name=name,
                float_cap=cap,
                price=price,
                turnover=turn,
                amount=amount,
                change=change,
                trade_status="trading",
                is_st=("ST" in name.upper()),
                industry=sector if isinstance(sector, str) and sector not in ("-", "--") else "",
                quote_time=stamp.isoformat(timespec="seconds"),
            )
        if len(stocks) < 1000 or len(stocks) < 0.9 * len(rows):
            raise FeedError("当日有效股票不足全表的 90% 或少于 1,000 家，保留旧快照。")
        return stocks, len(rows)

    def fetch(self, report, extra_board_picker=None):
        if self.now.weekday() >= 5 or self.now.hour < 15:
            raise FeedError("仅在交易日北京时间 15 点后采集当日收盘快照。")
        warnings = []
        sources = {}

        def required(label, primary, backup, backup_name):
            errors = []
            for source, fn in (("东方财富", primary), (backup_name, backup)):
                report(f"正在读取{label}（{source}）")
                try:
                    value = fn()
                except FEED_ERRORS as exc:
                    reason = _reason(exc)
                    errors.append(f"{source} {reason}")
                    log.warning(
                        "Market heat %s %s: %s (%s)", label, source, reason, type(exc).__name__
                    )
                    continue
                sources[label] = source
                return value
            raise FeedError(f"{label}采集失败，" + "，".join(errors) + "。未写入新快照。")

        benchmark = required("沪深300", self.benchmark, self.tencent_benchmark, "腾讯行情")
        stocks, count = required(
            "A 股行情", self.stocks, lambda: self.center_stocks(report), "东方财富数据中心"
        )
        if sources["A 股行情"] == "东方财富数据中心":
            warnings.append("备用清单按最新财报收录的 A 股取样，可能缺少新股")
        if not any(s["industry"] for s in stocks.values()):
            warnings.append("缺少行业分类，行业榜及个股联动分不可用")

        def optional(label, fn):
            report("读取" + label)
            try:
                return fn()
            except FEED_ERRORS as exc:
                warnings.append(f"{label}不可用（{_reason(exc)}）")
                return None

        up_pair = optional("涨停池", self.zt_detail)
        up, up_meta = up_pair if up_pair is not None else (None, None)
        down_pair = optional("跌停池", self.dt_detail)
        down, dt_meta = down_pair if down_pair is not None else (None, None)
        zb = optional("炸板池", self.zb_pool)
        yesterday_zt = optional("昨日涨停池", self.yesterday_zt_pool)
        ranks = optional("人气榜", self.popularity)
        rank_time = datetime.now(SHANGHAI).isoformat(timespec="seconds") if ranks else None

        industries = optional("全部行业板块", lambda: self.board_listing("industry")) or []
        all_concepts = optional("全部概念板块", lambda: self.board_listing("concept")) or []
        board_quotes = industries + all_concepts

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

        # Collect members for hot top-30 & cold bottom-10 concepts beyond the v1 top-16.
        extra_members = {}
        if extra_board_picker and all_concepts:
            targets = [
                code
                for code in extra_board_picker(all_concepts, benchmark)
                if code not in concepts and re.fullmatch(r"BK[0-9]{3,8}", code)
            ]
            for code in targets:
                if self.deadline - monotonic() < 30:
                    warnings.append("接近采集时限，部分热门/冷门概念成分已跳过")
                    break

                def collect_extra(board=code):
                    return sorted(
                        stocks.keys() & self.listing(f"b:{board} f:!50", max_pages=25).keys()
                    )

                members = optional(code + " 成分", collect_extra)
                if members:
                    extra_members[code] = members

        fetched_at = datetime.now(SHANGHAI).isoformat(timespec="seconds")
        quote_times = [s["quote_time"] for s in stocks.values() if s.get("quote_time")]
        market_time = max(quote_times) if quote_times else None
        return dict(
            date=self.day,
            source="，".join(f"{label}取自{src}" for label, src in sources.items()),
            benchmark=benchmark,
            stocks=stocks,
            up=up,
            up_meta=up_meta,
            down=down,
            dt_meta=dt_meta,
            zb=zb,
            yesterday_zt=yesterday_zt,
            ranks=ranks,
            rank_time=rank_time,
            market_time=market_time,
            fetched_at=fetched_at,
            available_at=fetched_at,
            concepts=concepts,
            board_quotes=board_quotes,
            extra_members=extra_members,
            count=count,
            warnings=warnings,
        )

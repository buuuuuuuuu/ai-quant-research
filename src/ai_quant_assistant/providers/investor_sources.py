"""Bounded, opt-in public source checks. Only derived aggregates leave this module."""

import re
from datetime import date, datetime
from statistics import fmean
from typing import Literal

from bs4 import BeautifulSoup
from curl_cffi import requests

from ai_quant_assistant.providers.market_heat import SHANGHAI, FeedError

Source = Literal["fans", "irm", "sse"]
PROFILE = "https://emappdata.eastmoney.com/stockrank/getHisProfileList"
IRM = "https://irm.cninfo.com.cn/newircs"
SSE = "https://sns.sseinfo.com/index.do"
SZ = r"(?:00|30)[0-9]{4}"
SH = r"(?:60|68)[0-9]{4}"
PAGE_SIZE = 20


def validate_code(source: Source, code: str):
    if source == "sse":
        if code:
            raise ValueError("上证 e 互动按公司榜检查，无需代码")
    elif source == "irm":
        if not re.fullmatch(SZ, code):
            raise ValueError("互动易请输入以 00 或 30 开头的六位深市股票代码")
    elif source != "fans" or not re.fullmatch(f"{SZ}|{SH}", code):
        raise ValueError("请输入以 00、30、60 或 68 开头的六位沪深股票代码")


def _request(url, **kwargs):
    try:
        response = requests.request(
            "POST" if kwargs else "GET", url, timeout=7, allow_redirects=False, **kwargs
        )
    except requests.exceptions.Timeout as exc:
        raise FeedError("连接或读取超时，请稍后重试") from exc
    except requests.RequestsError as exc:
        raise FeedError("网络连接失败，请检查服务器出站网络") from exc
    if response.status_code != 200:
        raise FeedError(f"上游 HTTP {response.status_code}，请稍后重试")
    if url == SSE:
        return response.text
    try:
        data = response.json()
    except ValueError as exc:
        raise FeedError("上游未返回 JSON，请检查来源是否限制访问") from exc
    if (
        not isinstance(data, dict)
        or data.get("success") is False
        or data.get("error")
        or re.fullmatch(r"-[0-9]+|[45][0-9]{2}", str(data.get("code")))
    ):
        raise FeedError("上游未返回正常的数据对象")
    return data


def _ratio(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]+)?%", value):
        raise FeedError("粉丝占比缺少有效的百分号或数值")
    pct = float(value[:-1])
    if pct > 100:
        raise FeedError("粉丝占比超出 0 至 100%")
    return pct


def _fans(code):
    symbol = ("SH" if code.startswith("6") else "SZ") + code
    body = dict(
        appId="appId01",
        globalId="786e4c21-70dc-435a-93bb-38",
        marketType="",
        srcSecurityCode=symbol,
        yearType="5",
    )
    rows = _request(PROFILE, json=body)["data"]
    if not isinstance(rows, list):
        raise FeedError("缺少粉丝特征列表")
    if not rows:
        return None
    # The ranking and fan series are separate responses. Never zip them by position.
    new, old = [], []
    for row in rows:
        if row.get("srcSecurityCode", symbol) != symbol:
            raise FeedError("返回的股票代码不匹配")
        a, b = _ratio(row["newUidRate"]), _ratio(row["oldUidRate"])
        if abs(a + b - 100) > 0.05:
            raise FeedError("新晋和铁杆占比合计异常")
        new.append(a)
        old.append(b)
    return dict(count=len(rows), new_mean=round(fmean(new), 2), loyal_mean=round(fmean(old), 2))


def _irm(code, today):
    lookup = _request(IRM + "/index/queryKeyboardInfo", data={"keyWord": code})["data"]
    if not isinstance(lookup, list) or not lookup:
        raise FeedError("未找到对应公司，请检查深市股票代码")
    matches = [
        row
        for row in lookup
        if str(row.get("stockCode") or row.get("code") or row.get("stockcode") or "") == code
    ]
    if len(matches) == 1:
        company = matches[0]
    elif len(lookup) == 1:
        # Some versions return only the organization ID. Verify every question below.
        company = lookup[0]
        if any(str(company[k]) != code for k in ("stockCode", "stockcode", "code") if k in company):
            raise FeedError("公司查询结果与代码不符")
    else:
        raise FeedError("无法唯一匹配互动易公司")
    org = str(company["secid"])
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", org) or company["secid"] is None:
        raise FeedError("公司标识无效")
    result = _request(
        IRM + "/company/question",
        params=dict(
            stockcode=code,
            orgId=org,
            pageSize=PAGE_SIZE,
            pageNum=1,
            keyWord="",
            startDay="",
            endDay="",
        ),
    )
    rows = result["rows"]
    if not isinstance(rows, list) or len(rows) > PAGE_SIZE:
        raise FeedError("互动易返回的分页结构异常")
    if rows and not re.fullmatch(r"[1-9][0-9]*", str(result["totalPage"])):
        raise FeedError("互动易页数与样本不符")
    if not rows:
        if str(result.get("totalPage")) != "0":
            raise FeedError("互动易列表为空，无法核实分页")
        return None
    dates, keys = [], set()
    answered = 0
    for row in rows:
        if str(row["stockCode"]) != code:
            raise FeedError("互动易问题与股票代码不符")
        key = row["indexId"]
        if not key or str(key) in keys or not str(row["mainContent"] or "").strip():
            raise FeedError("问题重复或缺少内容")
        keys.add(str(key))
        if not re.fullmatch(r"[0-9]{13}", str(row["pubDate"])):
            raise FeedError("提问时间格式异常")
        day = datetime.fromtimestamp(int(row["pubDate"]) / 1000, SHANGHAI).date()
        if day > today:
            raise FeedError("提问日期晚于检查日期")
        dates.append(day.isoformat())
        answered += bool(str(row["attachedContent"] or "").strip())
    return dict(count=len(dates), answered=answered, start=min(dates), end=max(dates))


def _leaderboard(section, label):
    if section.strip() in ("暂无数据", "暂无记录"):
        return None
    codes = re.findall(r"(?<![0-9])(?:60|68|90)[0-9]{4}(?![0-9])", section)
    counts = re.findall(label + r"数\s*[：:]\s*([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?=\s|$)", section)
    if (
        not codes
        or len(codes) != len(set(codes))
        or len(counts) != len(codes)
        or len(counts) != section.count(label + "数")
    ):
        raise FeedError("上证公司榜单缺项或重复")
    values = [int(x.replace(",", "")) for x in counts]
    if values != sorted(values, reverse=True):
        raise FeedError("上证榜单顺序异常")
    return dict(companies=len(codes), total=sum(values))


def _sse():
    page = BeautifulSoup(_request(SSE), "html.parser")
    text = re.sub(r"\s+", " ", page.get_text(" ", strip=True))
    parts = re.search(
        r"90天内提问数最多公司(.+?)90天内回复数最多公司(.+?)90天内提问数最多投资者", text
    )
    if not parts:
        raise FeedError("未找到上证 e 互动近 90 天公司榜单")
    questions = _leaderboard(parts[1], "提问")
    replies = _leaderboard(parts[2], "回复")
    if questions is None and replies is None:
        return None
    if not questions or not replies:
        raise FeedError("上证 e 互动公司榜单不完整")
    return dict(questions=questions, replies=replies)


def collect(source: Source, code: str, today: date):
    validate_code(source, code)
    if source == "fans":
        return _fans(code)
    if source == "irm":
        return _irm(code, today)
    return _sse()

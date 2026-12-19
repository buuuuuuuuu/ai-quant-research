"""Bounded, opt-in public source checks. Only derived aggregates leave this module."""

import re
import time
from datetime import date, datetime
from statistics import fmean
from typing import Literal

from bs4 import BeautifulSoup
from curl_cffi import requests

from ai_quant_assistant.providers.cninfo import AnnouncementResponseError, CninfoAnnouncements
from ai_quant_assistant.providers.market_heat import (
    FEED_ERRORS,
    SHANGHAI,
    FeedError,
    TemporaryFeedError,
)

Source = Literal["fans", "irm", "sse"]
PROFILE = "https://emappdata.eastmoney.com/stockrank/getHisProfileList"
IRM = "https://irm.cninfo.com.cn/newircs"
EM_QA = "https://guba.eastmoney.com/qa/qa_search.aspx?company={}&keyword=&qatype=1&questioner="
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


def _request(url, *, html=False, **kwargs):
    try:
        response = requests.request(
            "POST" if kwargs else "GET", url, timeout=7, allow_redirects=False, **kwargs
        )
    except requests.exceptions.Timeout as exc:
        raise TemporaryFeedError("连接或读取超时，请稍后重试") from exc
    except requests.RequestsError as exc:
        raise TemporaryFeedError("网络连接失败，请检查服务器出站网络") from exc
    if 500 <= response.status_code < 600:
        raise TemporaryFeedError(f"上游 HTTP {response.status_code}")
    if response.status_code != 200:
        raise FeedError(f"上游 HTTP {response.status_code}，请稍后重试")
    if html or url == SSE:
        return response.text
    try:
        data = response.json()
    except ValueError as exc:
        raise FeedError("上游未返回 JSON，请检查来源是否限制访问") from exc
    if isinstance(data, dict) and re.fullmatch(r"5[0-9]{2}", str(data.get("code"))):
        raise TemporaryFeedError(f"上游错误码 {data['code']}")
    if (
        not isinstance(data, dict)
        or data.get("success") is False
        or data.get("error")
        or re.fullmatch(r"-[0-9]+|4[0-9]{2}", str(data.get("code")))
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


def _fans(code, today):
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
    new, old, days, stamps = [], [], {}, set()
    for row in rows:
        if row.get("srcSecurityCode", symbol) != symbol:
            raise FeedError("返回的股票代码不匹配")
        a, b = _ratio(row["newUidRate"]), _ratio(row["oldUidRate"])
        if abs(a + b - 100) > 0.05:
            raise FeedError("新晋和铁杆占比合计异常")
        new.append(a)
        old.append(b)
        if "calcTime" in row:
            try:
                stamp = datetime.strptime(row["calcTime"], "%Y-%m-%d %H:%M:%S")
            except (ValueError, TypeError) as exc:
                raise FeedError("粉丝数据时间格式异常") from exc
            day = stamp.date().isoformat()
            if row.get("srcSecurityCode") != symbol or stamp.date() > today or stamp in stamps:
                raise FeedError("粉丝数据代码或日期异常，无法核实逐日占比")
            stamps.add(stamp)
            clock = stamp.time().isoformat()
            if day not in days or clock > days[day]["time"]:
                days[day] = dict(date=day, time=clock, new=a, loyal=b)
    result = dict(count=len(rows), new_mean=round(fmean(new), 2), loyal_mean=round(fmean(old), 2))
    if days:
        if len(stamps) != len(rows):
            raise FeedError("粉丝数据缺少部分日期")
        result["history"] = [days[d] for d in sorted(days)[-366:]]
    return result


def _irm_lookup(code):
    lookup = _request(
        IRM + "/index/queryKeyboardInfo", params={"_t": int(time.time())}, data={"keyWord": code}
    )["data"]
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
    if type(company["secid"]) not in (str, int):
        raise FeedError("公司标识无效")
    return str(company["secid"])


def _irm(code, today):
    via_catalog = False
    try:
        org = _irm_lookup(code)
    except TemporaryFeedError as primary:
        # Only replace the company lookup. Questions must still come from IRM.
        try:
            org = CninfoAnnouncements(timeout_seconds=7).lookup_org_id(code)
        except AnnouncementResponseError as exc:
            reason = {
                "network": "连接失败或超时",
                "symbol": "未找到该代码",
                "schema": "目录格式异常或公司标识不唯一",
            }.get(
                exc.reason, f"HTTP {exc.status}" if exc.status and exc.status != 200 else "响应异常"
            )
            message = f"互动易公司查询失败（{primary}），巨潮备用目录也未成功（{reason}）"
            if exc.reason == "network" or (exc.status and 500 <= exc.status < 600):
                return _irm_reply_fallback(code, today, message)
            raise FeedError(message) from exc
        via_catalog = True
    except FeedError as exc:
        raise FeedError(f"互动易公司查询失败（{exc}）") from exc
    except FEED_ERRORS as exc:
        raise FeedError("互动易公司查询返回的字段异常") from exc

    origin = "巨潮备用目录" if via_catalog else "互动易公司查询"
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", org):
        raise FeedError(f"{origin}返回的公司标识无效")
    try:
        data = _irm_questions(code, org, today)
    except TemporaryFeedError as exc:
        return _irm_reply_fallback(code, today, f"{origin}已匹配，互动易问答查询失败（{exc}）")
    except FeedError as exc:
        raise FeedError(f"{origin}已匹配，互动易问答查询失败（{exc}）") from exc
    except FEED_ERRORS as exc:
        raise FeedError(f"{origin}已匹配，互动易问答字段异常") from exc
    if via_catalog and data is not None:
        data["org_source"] = "cninfo"
    return data


def _irm_questions(code, org, today):
    result = _request(
        IRM + "/company/question",
        params=dict(
            _t=int(time.time()),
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


def _irm_reply_fallback(code, today, reason):
    """A reply-only listing cannot establish question volume or unanswered counts."""
    try:
        page = _request(EM_QA.format(code), html=True)
        result = _parse_irm_replies(page, code, today)
    except FeedError as exc:
        raise FeedError(f"{reason}。东方财富问董秘也未成功（{exc}）") from exc
    except FEED_ERRORS as exc:
        raise FeedError(f"{reason}。东方财富问董秘页面格式异常") from exc
    return dict(result, sample_source="eastmoney_irm", primary_error=reason)


def _parse_irm_replies(page, code, today):
    items = BeautifulSoup(page, "html.parser").select(".qa_list_item")
    if not items or len(items) > PAGE_SIZE:
        raise FeedError("无法核实首页答复列表")
    seen, days = set(), []
    for item in items:
        badge = item.select_one(".avatar_code")
        meta = item.select_one(".qa_social_btn")
        if (
            not badge
            or badge.get_text(strip=True) != code
            or not meta
            or meta.get("data-code") != code
        ):
            raise FeedError("答复与股票代码不符")
        post_id = meta.get("data-postid", "")
        if not re.fullmatch(r"[0-9]{1,20}", post_id) or post_id in seen:
            raise FeedError("答复编号缺失或重复")
        seen.add(post_id)
        for section in (".qa_question", ".qa_answer"):
            link = item.select_one(section + " a[href]")
            if not link or link["href"] != f"/news,{code},{post_id}.html":
                raise FeedError("提问与答复链接不匹配")
        question = item.select_one(".qa_question_text")
        answer = item.select_one(".qa_answer_text p")
        if not question or not answer:
            raise FeedError("问答内容缺失")
        for node in (question, answer):
            for extra in node.select(".link"):
                extra.decompose()
            content = node.get_text(strip=True)
            if not re.split(r"[：:]", content, maxsplit=1)[-1].strip():
                raise FeedError("问答内容为空")
        stamp = item.select_one(".qa_answer_date")
        match = re.fullmatch(
            r"来自深交所互动易\s+(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})",
            stamp.get_text(" ", strip=True) if stamp else "",
        )
        if not match:
            raise FeedError("未核实深交所互动易来源或答复时间")
        day = datetime.fromisoformat(match[1]).date()
        if day > today:
            raise FeedError("答复日期晚于检查日期")
        days.append(day.isoformat())
    return dict(reply_count=len(days), reply_start=min(days), reply_end=max(days))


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
        return _fans(code, today)
    if source == "irm":
        return _irm(code, today)
    return _sse()

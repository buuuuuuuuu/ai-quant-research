import json
from datetime import date, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_platform_operations import _settings as authenticated
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.providers import investor_sources as feeds
from ai_quant_assistant.providers.market_heat import SHANGHAI, FeedError
from ai_quant_assistant.storage import investor_sources as records

BASE = "/api/v1/market-heat/investor-sources/"
CODE = "002594"
TODAY = date(2025, 1, 3)
BOARD = """<h2>90天内提问数最多公司</h2>
<div>600001 甲 提问数：12</div><div>600002 乙 提问数： 9</div>
<a>更多...</a><h2>90天内回复数最多公司</h2>
<div>600003 丙 回复数：25</div>
<h2>90天内提问数最多投资者</h2><div>提问数：999</div>"""


def test_read_only_demo_code_and_confirmation(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(feeds, "_request", lambda *a, **kw: pytest.fail("unexpected network"))
    with TestClient(create_app(settings)) as c:
        assert "/market/heat/sources?demo=true" in c.get("/market/heat?demo=true").text
        assert "检查全部来源" in c.get("/market/heat/sources").text
        assert "检查全部来源" not in c.get("/market/heat/sources?demo=true").text
        assert c.get(BASE + "fans?code=" + CODE).json()["status"] == "unchecked"
        assert c.get(BASE + "irm?code=600000").status_code == 422
        for suffix, payload in [
            ("fans", dict(code=CODE, confirm=False)),
            ("fans", dict(code=CODE, confirm="true")),
            ("fans", dict(code=CODE)),
            ("irm", dict(code="600000", confirm=True)),
            ("irm", dict(code="../001", confirm=True)),
            ("sse", dict(code=CODE, confirm=True)),
            ("sse", dict(confirm=True, url="bad")),
            ("sse?demo=true", dict(confirm=True)),
            ("unknown", dict(confirm=True)),
        ]:
            assert c.post(BASE + suffix, json=payload).status_code in (400, 422)
    assert not (settings.cache_dir / "investor-sources-v1").exists()


def test_auth(tmp_path):
    settings = authenticated(
        tmp_path, web_password="test-password", web_session_secret="test-secret"
    )
    with TestClient(create_app(settings)) as c:
        assert c.get(BASE + "sse").status_code == 401
        assert c.post(BASE + "sse", json={"confirm": True}).status_code == 401


def test_fans_history_and_failure_isolation(tmp_path, monkeypatch):
    rows = [dict(newUidRate="15%", oldUidRate="85%"), dict(newUidRate="20%", oldUidRate="80%")]

    def request(method, url, json, timeout, allow_redirects):
        assert (method, url, timeout, allow_redirects) == ("POST", feeds.PROFILE, 7, False)
        assert json["srcSecurityCode"] == "SZ002594"
        return SimpleNamespace(status_code=200, json=lambda: {"data": rows})

    monkeypatch.setattr(feeds.requests, "request", request)
    settings = _settings(tmp_path)
    with TestClient(create_app(settings)) as c:

        def run():
            return c.post(BASE + "fans", json=dict(confirm=True, code=CODE)).json()

        first = run()
        assert first["status"] == "ready"
        assert first["data"] == dict(count=2, new_mean=17.5, loyal_mean=82.5)
        assert c.get(BASE + "fans?code=" + CODE).json() == first
        for bad in ("0.2", "27%", "101%", None):
            rows[0]["newUidRate"] = bad
            failed = run()
            assert failed["status"] == "failed" and "data" not in failed
            assert failed["last_success"] == dict(checked=first["checked"], data=first["data"])
        rows.clear()
        empty = run()
        assert empty["status"] == "empty" and empty["last_success"] == failed["last_success"]
        assert c.get(BASE + "fans?code=600000").json()["status"] == "unchecked"
        assert c.get(BASE + "irm?code=" + CODE).json()["status"] == "unchecked"
    assert len(list((settings.cache_dir / "investor-sources-v1").rglob("*.json"))) == 1


def test_irm_scope_and_privacy(tmp_path, monkeypatch):
    def question(key, reply):
        return dict(
            stockCode=CODE,
            indexId=key,
            mainContent="private",
            authorName="private",
            attachedContent=reply,
            pubDate=1735749000000,
        )

    rows = [question("1", "private"), question("2", None)]

    def request(url, **kwargs):
        if url.endswith("queryKeyboardInfo"):
            assert kwargs["data"] == dict(keyWord=CODE)
            return {"data": [{"secid": "org", "stockCode": CODE}]}
        assert url == feeds.IRM + "/company/question"
        params = kwargs["params"]
        assert (params["orgId"], params["stockcode"], params["pageNum"], params["pageSize"]) == (
            "org",
            CODE,
            1,
            20,
        )
        return {"rows": rows, "totalPage": int(bool(rows))}

    monkeypatch.setattr(feeds, "_request", request)
    store = records.InvestorSources(tmp_path)
    result = store.check("irm", CODE)
    assert result["data"] == dict(count=2, answered=1, start="2025-01-02", end="2025-01-02")
    assert "private" not in json.dumps(result)
    assert "private" not in next(tmp_path.rglob("*.json")).read_text()
    for bad in (dict(indexId="1"), dict(stockCode="000001"), dict(pubDate=1893456000000)):
        rows[1] = question("2", None) | bad
        with pytest.raises(FeedError):
            feeds.collect("irm", CODE, TODAY)
    rows.clear()
    assert feeds.collect("irm", CODE, TODAY) is None


def test_sse_separate_leaderboards(monkeypatch):
    def check(page):
        monkeypatch.setattr(feeds, "_request", lambda url: page)
        return feeds.collect("sse", "", TODAY)

    assert check(BOARD) == dict(
        questions=dict(companies=2, total=21), replies=dict(companies=1, total=25)
    )
    for broken in (
        "blocked",
        BOARD.replace("600002", "600001"),
        BOARD.replace("：12", "：1"),
        BOARD.replace("回复数：25", ""),
        BOARD.replace("600003", ""),
        BOARD.replace("：12", "：12.5万"),
    ):
        with pytest.raises(FeedError):
            check(broken)
    assert (
        check("90天内提问数最多公司 暂无数据 90天内回复数最多公司 暂无记录 90天内提问数最多投资者")
        is None
    )


def test_transport_and_corrupt_cache(tmp_path, monkeypatch):
    store = records.InvestorSources(tmp_path)

    def timeout(*args, **kwargs):
        raise feeds.requests.exceptions.Timeout("private")

    monkeypatch.setattr(feeds.requests, "request", timeout)
    result = store.check("sse", "")
    assert "超时" in result["message"] and "private" not in result["message"]
    path = next(tmp_path.rglob("*.json"))
    path.write_text('{"source":"sse","code":"","status":"ready"}')
    assert store.read("sse", "")["status"] == "failed"
    monkeypatch.setattr(
        feeds.requests, "request", lambda *args, **kwargs: SimpleNamespace(status_code=403)
    )
    assert "403" in store.check("sse", "")["message"]


def test_midnight_does_not_store(tmp_path, monkeypatch):
    store = records.InvestorSources(tmp_path)
    times = iter(
        [datetime(2025, 1, 1, 23, 59, tzinfo=SHANGHAI), datetime(2025, 1, 2, tzinfo=SHANGHAI)]
    )
    monkeypatch.setattr(records, "datetime", SimpleNamespace(now=lambda tz: next(times)))
    monkeypatch.setattr(feeds, "_request", lambda url: BOARD)
    with pytest.raises(FeedError, match="零点"):
        store.check("sse", "")
    assert store.read("sse", "")["status"] == "unchecked"


def _mock_irm(monkeypatch, lookup, directory, questions=None, mirror=None):
    from test_cninfo_transport import Session

    session = Session([directory] if directory is not None else [])
    monkeypatch.setattr(feeds.requests, "Session", lambda **kwargs: session)
    calls = []

    def request(method, url, **kwargs):
        if method == "GET":
            assert mirror is not None and url == feeds.EM_QA.format(CODE)
            assert kwargs["allow_redirects"] is False
            calls.append(url)
            return mirror
        assert method == "POST" and kwargs["timeout"] == 7
        assert kwargs["allow_redirects"] is False
        params = kwargs["params"]
        assert params["_t"] > 0
        calls.append(url)
        if url == feeds.IRM + "/index/queryKeyboardInfo":
            assert kwargs["data"] == {"keyWord": CODE}
            if isinstance(lookup, Exception):
                raise lookup
            return lookup
        assert url == feeds.IRM + "/company/question" and questions is not None
        assert params["stockcode"] == CODE and params["orgId"] == "gshk123"
        assert "data" not in kwargs and params["pageSize"] == 20
        return questions

    monkeypatch.setattr(feeds.requests, "request", request)
    return calls, session


@pytest.mark.parametrize(
    "failure",
    [
        SimpleNamespace(status_code=500),
        SimpleNamespace(status_code=200, json=lambda: {"code": 503}),
        feeds.requests.exceptions.Timeout("private"),
    ],
)
def test_irm_company_error_uses_one_exact_catalog_match(tmp_path, monkeypatch, failure):
    from test_cninfo_transport import Response

    catalog = Response(
        {"stockList": [{"code": "000001", "orgId": "other"}, {"code": CODE, "orgId": "gshk123"}]}
    )
    rows = [
        dict(
            stockCode=CODE,
            indexId=1,
            mainContent="private",
            attachedContent="reply",
            pubDate=1735749000000,
        )
    ]
    questions = SimpleNamespace(status_code=200, json=lambda: dict(rows=rows, totalPage=1))
    calls, session = _mock_irm(monkeypatch, failure, catalog, questions)
    store = records.InvestorSources(tmp_path)
    result = store.check("irm", CODE)
    assert result["status"] == "ready" and "巨潮备用目录" in result["message"]
    assert result["data"] == dict(
        count=1, answered=1, start="2025-01-02", end="2025-01-02", org_source="cninfo"
    )
    assert len(calls) == 2 and len(session.calls) == 1 and catalog.closed
    assert session.calls[0][:2] == ("GET", "https://www.cninfo.com.cn/new/data/szse_stock.json")
    assert "private" not in json.dumps(store.read("irm", CODE))
    rows[0]["stockCode"] = "000001"
    _mock_irm(
        monkeypatch,
        failure,
        Response({"stockList": [{"code": CODE, "orgId": "gshk123"}]}),
        questions,
    )
    failed = store.check("irm", CODE)
    assert failed["status"] == "failed" and "股票代码不符" in failed["message"]
    assert failed["last_success"]["data"] == result["data"]


@pytest.mark.parametrize("status", [403, 429])
def test_irm_does_not_retry_access_errors(tmp_path, monkeypatch, status):
    calls, session = _mock_irm(monkeypatch, SimpleNamespace(status_code=status), None)
    result = records.InvestorSources(tmp_path).check("irm", CODE)
    assert result["status"] == "failed" and f"HTTP {status}" in result["message"]
    assert len(calls) == 1 and not session.calls


@pytest.mark.parametrize(
    "rows",
    [
        [{"code": "000001", "orgId": "gshk123"}],
        [{"code": CODE, "orgId": "a"}, {"code": CODE, "orgId": "b"}],
        [{"code": CODE, "orgId": "../bad"}],
    ],
)
def test_irm_fallback_rejects_unverified_id(tmp_path, monkeypatch, rows):
    from test_cninfo_transport import Response

    calls, session = _mock_irm(
        monkeypatch, SimpleNamespace(status_code=500), Response({"stockList": rows})
    )
    result = records.InvestorSources(tmp_path).check("irm", CODE)
    assert result["status"] == "failed" and "巨潮备用目录" in result["message"]
    assert len(calls) == len(session.calls) == 1


def test_irm_failure_stages(tmp_path, monkeypatch):
    from test_cninfo_transport import Response

    store = records.InvestorSources(tmp_path)
    failure = SimpleNamespace(status_code=500)
    _mock_irm(monkeypatch, failure, Response(status=503), mirror=failure)
    error = store.check("irm", CODE)["message"]
    assert "公司查询失败" in error and "500" in error and "503" in error
    primary = SimpleNamespace(
        status_code=200, json=lambda: {"data": [dict(secid="gshk123", stockCode=CODE)]}
    )
    calls, session = _mock_irm(monkeypatch, primary, None, failure, failure)
    error = store.check("irm", CODE)["message"]
    assert "问答查询失败" in error and "500" in error
    assert len(calls) == 3 and not session.calls
    _mock_irm(
        monkeypatch,
        failure,
        Response({"stockList": [{"code": CODE, "orgId": "gshk123"}]}),
        failure,
        failure,
    )
    error = store.check("irm", CODE)["message"]
    assert "备用目录已匹配" in error and "问答查询失败" in error


def _reply(post_id, day="2025-01-02"):
    link = f"/news,{CODE},{post_id}.html"
    return f"""<div class="qa_list_item">
    <div class="avatar_code">{CODE}</div>
    <div class="qa_question"><a href="{link}"><div class="qa_question_text">作者：private</div></a></div>
    <div class="qa_answer"><a href="{link}"><div class="qa_answer_text">
    <p>公司：答复正文<span class="link">查看全部</span></p>
    <div class="qa_answer_date"><span>来自深交所互动易</span> {day} 14:05:12</div>
    </div></a></div>
    <div class="qa_social_btn" data-code="{CODE}" data-postid="{post_id}"></div></div>"""


def test_irm_500_returns_only_verified_reply_aggregates(tmp_path, monkeypatch):
    from test_cninfo_transport import Response

    def catalog():
        return Response({"stockList": [{"code": CODE, "orgId": "gshk123"}]})

    failure = SimpleNamespace(status_code=500)
    mirror = SimpleNamespace(
        status_code=200, text=_reply(11) + _reply(12) + _reply(13, "2025-01-01")
    )
    questions = SimpleNamespace(
        status_code=200,
        json=lambda: dict(
            rows=[
                dict(
                    stockCode=CODE,
                    indexId=1,
                    mainContent="private",
                    attachedContent=None,
                    pubDate=1735749000000,
                )
            ],
            totalPage=1,
        ),
    )
    _mock_irm(monkeypatch, failure, catalog(), questions)
    with TestClient(create_app(_settings(tmp_path))) as client:

        def run():
            return client.post(BASE + "irm", json=dict(confirm=True, code=CODE)).json()

        direct = run()
        assert direct["status"] == "ready"
        calls, session = _mock_irm(monkeypatch, failure, catalog(), failure, mirror)
        result = run()
        assert result["status"] == "partial" and "HTTP 500" in result["message"]
        assert result["last_success"]["data"] == direct["data"]
        assert result["data"] == dict(
            sample_source="eastmoney_irm",
            reply_count=3,
            reply_start="2025-01-01",
            reply_end="2025-01-02",
            primary_error=result["message"],
        )
        assert client.get(BASE + "irm?code=" + CODE).json() == result
        assert len(calls) == 3 and len(session.calls) == 1
        assert "private" not in str(result) and "答复正文" not in str(result)
        _mock_irm(monkeypatch, failure, catalog(), failure, failure)
        error = run()
        assert error["status"] == "failed" and "东方财富" in error["message"]
        assert error["last_partial"]["data"] == result["data"]
        assert error["last_success"] == result["last_success"]
        _mock_irm(monkeypatch, failure, catalog(), questions)
        recovered = run()
        assert recovered["status"] == "ready" and "last_partial" not in recovered


@pytest.mark.parametrize(
    "page",
    [
        "<html>无内容</html>",
        _reply(1) + _reply(1),
        _reply(1).replace("来自深交所互动易", "来自其他平台"),
        _reply(1).replace("答复正文", ""),
        _reply(1).replace("private", ""),
        _reply(1).replace('data-code="002594"', 'data-code="000001"'),
        _reply(1).replace("news,002594", "news,000001", 1),
        _reply(1, "2025-01-04"),
        _reply(1, "2025-01-01").replace("14:05:12", "25:00:00"),
        "".join(_reply(i) for i in range(21)),
    ],
)
def test_irm_reply_sample_rejects_unverified_content(page):
    with pytest.raises(ValueError):
        feeds._parse_irm_replies(page, CODE, TODAY)


@pytest.mark.parametrize("status", [403, 429])
def test_irm_question_access_restriction_stops_without_mirror(tmp_path, monkeypatch, status):
    primary = SimpleNamespace(
        status_code=200, json=lambda: {"data": [dict(secid="gshk123", stockCode=CODE)]}
    )
    calls, _ = _mock_irm(monkeypatch, primary, None, SimpleNamespace(status_code=status))
    result = records.InvestorSources(tmp_path).check("irm", CODE)
    assert result["status"] == "failed" and str(status) in result["message"] and len(calls) == 2

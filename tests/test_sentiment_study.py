from dataclasses import replace
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from test_platform_operations import _settings as authenticated
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.research.sentiment_study import Session, Snapshot, study
from ai_quant_assistant.storage.market_heat import HeatStore, _atomic_write

PAGE = "/research/market-sentiment"
API = "/api/v1" + PAGE
DAYS = [
    (date(2025, 1, 3) + timedelta(days=i)).isoformat() for i in range(100) if i % 7 not in (1, 2)
]
SESSIONS = [
    Session(d, i, DAYS[i - 1] if i else None, DAYS[i + 1] if i + 1 < len(DAYS) else None)
    for i, d in enumerate(DAYS)
]


def archive():
    return dict.fromkeys(DAYS, Snapshot(0, 50, 50))


def test_gate_is_per_dimension_and_cutoff_and_preview_does_not_run():
    points = archive()
    points[DAYS[0]] = Snapshot(11, 0, None)
    for dimension in ["attention", "quadrant"]:
        data = study(points, SESSIONS, dimension, 5, DAYS[59])
        assert data["scored"] == 59 and data["status"] == "collecting" and "rows" not in data
    preview = study(points, SESSIONS, "money", None, DAYS[59])
    assert preview["status"] == "ready" and preview["verified"] == 60 and "overall" not in preview
    short = study(points, SESSIONS[:59], "money", 1, DAYS[59])
    assert short["status"] == "calendar_required" and "rows" not in short
    data = study(points, SESSIONS, "money", 5, DAYS[59])
    assert data["counts"] == {"ok": 55, "pending": 5}
    assert data["rows"][0]["day"] == DAYS[59] and data["rows"][0]["end"] is None
    assert data["rows"][-1]["change"] == 0 and data["overall"]["up_rate"] == 0
    assert data["groups"][0]["count"] == 1 and data["groups"][1]["mean"] is None


def test_exact_sessions_compounding_and_group_baseline():
    points = archive()
    points[DAYS[0]] = Snapshot(42, 0, 0)
    points[DAYS[1]] = Snapshot(10, 30, 50)
    points[DAYS[2]] = Snapshot(-10, 70, 49)
    data = study(points, SESSIONS, "money", 1, DAYS[59])
    assert [g["count"] for g in data["groups"]] == [1, 1, 56, 1]
    assert data["overall"] == dict(count=59, mean=0, median=0, up_rate=round(100 / 59, 4))
    assert data["groups"][1]["difference"] == -10
    assert data["rows"][-1]["end"] == "2025-01-06"
    data = study(points, SESSIONS, "quadrant", 5, DAYS[59])
    assert data["rows"][-1]["change"] == -1  # 1.1 * 0.9 * 1 * 1 * 1
    assert [r["group"] for r in reversed(data["rows"][-4:])] == [
        "冰点",
        "恐慌 / 分歧",
        "温和上行",
        "亢奋",
    ]
    assert data["groups"][0]["difference"] == pytest.approx(-1 + 11 / 55)


@pytest.mark.parametrize("mode", ["snapshot", "rate", "link", "session", "calendar"])
def test_no_bridging_gaps(mode):
    points, sessions = archive(), SESSIONS.copy()
    if mode == "snapshot":
        del points[DAYS[2]]
    elif mode == "rate":
        points[DAYS[2]] = Snapshot(None, 51, 52)
    elif mode == "link":
        sessions[2] = replace(sessions[2], previous=None)
    elif mode == "session":
        sessions[2] = replace(sessions[2], number=90)
    else:
        del sessions[2]
    data = study(points, sessions, "money", 5, DAYS[65])
    row = data["rows"][-1]
    assert row["change"] is None and row["gap"]
    assert row["status"] == ("missing_change" if mode in ("rate", "snapshot") else "calendar_gap")
    assert sum(data["counts"].values()) == data["snapshots"]


def test_missing_every_outcome_keeps_empty_statistics():
    points = dict.fromkeys(DAYS, Snapshot(None, 0, 0))
    data = study(points, SESSIONS, "attention", 20, DAYS[60])
    assert data["overall"] == dict(count=0, mean=None, median=None, up_rate=None)
    assert all(g["difference"] is None for g in data["groups"])
    stale = study(archive(), SESSIONS[:60], "money", 1, DAYS[61])
    assert stale["counts"] == dict(ok=59, calendar_gap=1, calendar_missing=2)


def test_study_http_demo_and_validation(tmp_path):
    settings = _settings(tmp_path)
    with TestClient(create_app(settings)) as c:
        for path in ["/research", "/market/heat"]:
            assert PAGE in c.get(path).text
        assert "sentiment-study.js?v=" in c.get(PAGE).text
        assert c.get(API).json()["status"] == "collecting"
        for query in ("horizon=2", "dimension=vote", "as_of=bad"):
            assert c.get(API + "?" + query).status_code == 422
        demo = c.get(API + "?demo=true&dimension=quadrant&horizon=5").json()
        assert demo["demo"] and demo["overall"]["count"] == demo["verified"] - 5
        assert demo["counts"]["missing_score"] == 20
        assert c.get(API + "?horizon=1").json()["snapshots"] == 0
        assert not HeatStore(settings.cache_dir).root.exists()


def test_archived_parquet_with_local_calendar_and_corrupt_metadata(tmp_path):
    settings = _settings(tmp_path)
    store = HeatStore(settings.cache_dir)
    app = create_app(settings)
    db = app.state.database
    db.initialize()
    with db.connect() as conn:
        conn.executemany(
            "INSERT INTO trading_calendar VALUES ('SSE', ?, true, ?, ?, ?, 'test', 'batch')",
            [(s.day, s.previous, s.following, s.number) for s in SESSIONS],
        )
    for day in DAYS[:64]:
        stamp = day + "T15:30:00+08:00"
        meta = dict(date=day, observed=stamp)
        _atomic_write(store.root, store.path(day), [{"x": 1}], b"heat", dict(**meta, benchmark=1))
        _atomic_write(
            store.sentiment.root,
            store.sentiment.path(day),
            [{"day": day, "score": 0}],
            b"sentiment",
            meta,
        )
        _atomic_write(
            store.attention.root,
            store.attention.path(day),
            [{"x": 1}],
            b"attention",
            dict(date=day, sources=[dict(count=5, observed=stamp)], score=50),
        )
    store.path(DAYS[2]).write_bytes(b"bad")
    store.sentiment.path(DAYS[4]).write_bytes(store.sentiment.path(DAYS[3]).read_bytes())
    store.attention.path(DAYS[5]).unlink()
    with TestClient(app) as c:
        data = c.get(API + "?horizon=1&dimension=quadrant&as_of=" + DAYS[62]).json()
        assert data["verified"] == 61
        assert data["counts"] == dict(ok=59, missing_score=2, missing_change=1, pending=1)
        assert data["overall"]["mean"] == 1
        assert data["rows"][-1]["group"] == "恐慌 / 分歧"
        assert data["rows"][-2]["gap"] == DAYS[2]
        assert store.path(DAYS[2]).read_bytes() == b"bad"


def test_study_requires_login(tmp_path):
    settings = authenticated(
        tmp_path, web_password="test-password", web_session_secret="test-secret"
    )
    with TestClient(create_app(settings)) as c:
        assert c.get(PAGE, follow_redirects=False).status_code == 303
        assert c.get(API + "?demo=true&horizon=1").status_code == 401

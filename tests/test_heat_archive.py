
import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.providers.market_heat import HeatFeed
from ai_quant_assistant.research.heat_quality import (
    FIELD_DICTIONARY,
    SCHEDULE_TEMPLATES,
    compute_quality,
)
from ai_quant_assistant.storage.heat_archive import HeatArchiveStore


def _archive_snapshot(day="2026-12-10", *, partial=False):
    return dict(
        date=day,
        source="东方财富",
        benchmark=0.8,
        stocks={
            "600001": dict(
                name="甲股",
                industry="电子",
                price=12.5,
                change=10.0,
                amount=5000000.0,
                float_cap=100000000.0,
                turnover=5.0,
                trade_status="trading",
                is_st=False,
            ),
            "600002": dict(
                name="ST乙股",
                industry="机械",
                price=4.2,
                change=-5.0,
                amount=1200000.0,
                float_cap=50000000.0,
                turnover=2.4,
                trade_status="trading",
                is_st=True,
            ),
        },
        up={"600001": 2},
        up_meta={
            "600001": dict(
                lbc=2,
                fbt="09:32:00",
                lbt="09:40:00",
                zbc=1,
                open_count=1,
                seal_amount=3200000.0,
                seal_unit="元",
                amount=5000000.0,
                price=12.5,
                change=10.0,
                industry="电子",
                reason=None,
                reason_source=None,
            )
        },
        down={"600002": 1},
        dt_meta={
            "600002": dict(
                fbt="14:10:00",
                lbt="14:55:00",
                open_count=0,
                seal_amount=800000.0,
                seal_unit="元",
                amount=1200000.0,
                price=4.2,
                change=-5.0,
                industry="机械",
                days_down=2,
            )
        },
        zb=None if partial else {"600003": dict(fbt="10:15:00", zbc=2, open_count=2)},
        yesterday_zt={"600001": dict(change=10.0, lbc=1, fbt="09:35:00")},
        warnings=["炸板池超时"] if partial else [],
    )


def test_quality_fixed_sample_and_unknown_calendar():
    expected = [f"2026-12-{d:02d}" for d in range(1, 11)]
    # Repeat a day in expected to verify deduplication (retry must not double-count).
    records = {d: {"status": "complete"} for d in expected[:7]}
    records[expected[7]] = {"status": "partial", "missing_fields": ["炸板池"]}
    records[expected[8]] = {"status": "partial", "missing_fields": ["昨日涨停池"]}
    # expected[9] omitted -> missing

    res = compute_quality(expected + [expected[0]], records)
    assert res["calendar_known"] is True
    assert res["expected_count"] == 10
    assert res["complete_count"] == 7
    assert res["partial_count"] == 2
    assert res["missing_count"] == 1
    assert res["completeness_rate"] == 70.0

    unknown = compute_quality(None, records)
    assert unknown["calendar_known"] is False
    assert unknown["completeness_rate"] is None
    assert unknown["expected_count"] is None


def test_templates_disabled_and_field_map_complete():
    assert all(t["enabled"] is False for t in SCHEDULE_TEMPLATES)
    fields = {f["field"] for f in FIELD_DICTIONARY}
    assert any("封单金额" in f for f in fields)
    assert any("涨停原因" in f for f in fields)


def test_archive_versioning_atomic_write_and_restore_drill(tmp_path, monkeypatch):
    store = HeatArchiveStore(tmp_path)
    meta1 = store.save_close(_archive_snapshot("2026-12-10", partial=True))
    assert meta1["version"] == "v1" and meta1["status"] == "partial"

    # Re-saving a partial day creates v2 while preserving v1.
    meta2 = store.save_close(_archive_snapshot("2026-12-10", partial=False))
    assert meta2["version"] == "v2" and meta2["status"] == "complete"
    assert len(store.versions("2026-12-10", "close")) == 2

    # Complete version must NOT be overwritten on re-run without allow_revision.
    meta3 = store.save_close(_archive_snapshot("2026-12-10", partial=True))
    assert meta3["version"] == "v2" and meta3["status"] == "complete"
    assert len(store.versions("2026-12-10", "close")) == 2

    # Separate backfill channel does not touch close channel.
    bf = store.save_snapshot(_archive_snapshot("2026-12-10", partial=False), channel="backfill")
    assert bf["channel"] == "backfill" and bf["version"] == "v1"
    assert store.read_meta("2026-12-10", "close")["version"] == "v2"

    # Verify seal_amount vs amount separation and explicit unit.
    rows = {r["code"]: r for r in store.read_rows("2026-12-10", channel="close")}
    assert rows["600001"]["seal_amount"] == 3200000.0
    assert rows["600001"]["seal_unit"] == "元"
    assert rows["600001"]["amount"] == 5000000.0
    assert rows["600001"]["reason"] is None
    assert rows["600002"]["is_st"] is True and rows["600002"]["days_down"] == 2

    # Simulate write interruption: old complete version stays readable, no .tmp remains.
    old_bytes = store.latest_path("2026-12-10", "close").read_bytes()

    def boom(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(pq, "write_table", boom)
    with pytest.raises(OSError):
        store.save_snapshot(_archive_snapshot("2026-12-11"), channel="close")
    monkeypatch.undo()
    assert store.latest_path("2026-12-10", "close").read_bytes() == old_bytes
    assert not list(tmp_path.rglob("*.tmp"))

    # Restore drill into isolated folder verifies row counts & SHA-256.
    drill = store.restore_drill(tmp_path / "isolated-restore")
    assert drill["status"] == "verified"
    assert drill["verified_files"] == drill["checked_files"] == 3
    assert drill["mismatches"] == []


def test_quality_api_demo_readonly_and_auth(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(HeatFeed, "request", lambda *a, **kw: pytest.fail("read triggered network"))
    with TestClient(create_app(settings)) as client:
        page = client.get("/market/heat/quality?demo=true")
        assert page.status_code == 200 and "数据质量与归档" in page.text
        demo_data = client.get("/api/v1/market-heat/quality?days=10&demo=true").json()
        assert demo_data["calendar_known"] is True
        assert demo_data["expected_count"] == 10
        assert demo_data["partial_count"] == 1 and demo_data["missing_count"] == 1
        assert demo_data["completeness_rate"] == 80.0
        # Real data with no calendar -> honest None rate (not fake 0%).
        real_data = client.get("/api/v1/market-heat/quality?days=10").json()
        assert real_data["calendar_known"] is False
        assert real_data["completeness_rate"] is None
        # Restore drill requires confirm=true and blocks demo.
        assert (
            client.post(
                "/api/v1/market-heat/quality/restore-drill", json={"confirm": False}
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/market-heat/quality/restore-drill?demo=true", json={"confirm": True}
            ).status_code
            == 422
        )
        drill = client.post(
            "/api/v1/market-heat/quality/restore-drill", json={"confirm": True}
        ).json()
        assert drill["status"] == "verified"

    from test_platform_operations import _settings as auth_settings

    sec = auth_settings(tmp_path / "auth", web_password="pw", web_session_secret="sec")
    with TestClient(create_app(sec)) as c:
        assert c.get("/market/heat/quality", follow_redirects=False).status_code == 303
        assert c.get("/api/v1/market-heat/quality").status_code == 401
        assert (
            c.post("/api/v1/market-heat/quality/restore-drill", json={"confirm": True}).status_code
            == 401
        )

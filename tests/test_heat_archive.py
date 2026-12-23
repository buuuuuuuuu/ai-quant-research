import json
from datetime import datetime
from pathlib import Path

import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.providers.market_heat import SHANGHAI, HeatFeed
from ai_quant_assistant.research.heat_quality import (
    FIELD_DICTIONARY,
    SCHEDULE_TEMPLATES,
    compute_quality,
    filter_due_days,
)
from ai_quant_assistant.storage.heat_archive import HeatArchiveStore
from ai_quant_assistant.storage.heat_schedule import HeatScheduleStore
from ai_quant_assistant.storage.market_heat import HeatStore


def _archive_snapshot(day="2026-12-10", *, partial=False, conflict=False, fetched_at=None):
    stocks = {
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
            quote_time=f"{day}T15:00:05+08:00",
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
            quote_time=f"{day}T15:00:03+08:00",
        ),
    }
    zb = None if partial else {"600003": dict(fbt="10:15:00", zbc=2, open_count=2)}
    if conflict and zb is not None:
        zb["600001"] = dict(fbt="09:45:00", zbc=1, open_count=1)
    return dict(
        date=day,
        source="东方财富",
        benchmark=0.8,
        stocks=stocks,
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
        zb=zb,
        yesterday_zt={"600001": dict(change=10.0, lbc=1, fbt="09:35:00")},
        fetched_at=fetched_at,
        warnings=["炸板池超时"] if partial else [],
    )


def test_quality_fixed_sample_and_unknown_calendar():
    expected = [f"2026-12-{d:02d}" for d in range(1, 11)]
    records = {d: {"status": "complete", "required_missing": []} for d in expected[:7]}
    records[expected[7]] = {
        "status": "partial",
        "missing_fields": ["炸板池"],
        "required_missing": ["炸板池"],
    }
    records[expected[8]] = {
        "status": "partial",
        "missing_fields": ["昨日涨停池"],
        "required_missing": ["昨日涨停池"],
    }

    # Verify due-time filter excludes today before 15:30 and future days.
    before_close = datetime(2026, 12, 10, 14, 0, tzinfo=SHANGHAI)
    assert (
        filter_due_days(expected + ["2026-12-11"], now=before_close, due_hhmm="15:30")
        == expected[:9]
    )

    res = compute_quality(
        expected + [expected[0]],
        records,
        source_enabled={"live_opinion": False},
    )
    assert res["calendar_known"] is True
    assert res["expected_count"] == 10
    assert res["complete_count"] == 7
    assert res["partial_count"] == 2
    assert res["missing_count"] == 1
    assert res["completeness_rate"] == 70.0
    by_src = {s["code"]: s for s in res["by_source"]}
    assert by_src["zb_pool"]["completeness_rate"] == 80.0
    assert by_src["stocks"]["completeness_rate"] == 90.0
    assert by_src["live_opinion"]["enabled"] is False
    assert by_src["live_opinion"]["completeness_rate"] is None

    unknown = compute_quality(None, records)
    assert unknown["calendar_known"] is False
    assert unknown["completeness_rate"] is None
    assert unknown["expected_count"] is None


def test_templates_disabled_and_field_map_complete():
    assert all(t["enabled"] is False for t in SCHEDULE_TEMPLATES)
    fields = {f["field"] for f in FIELD_DICTIONARY}
    assert any("封单金额" in f for f in fields)
    assert any("涨停原因" in f for f in fields)


def test_archive_timestamps_conflicts_versioning_and_backup(tmp_path, monkeypatch):
    store = HeatArchiveStore(tmp_path)

    # Empty archive restore drill and backup must NOT return verified.
    empty_drill = store.restore_drill(tmp_path / "empty-drill")
    assert empty_drill["status"] == "empty"
    assert empty_drill["checked_files"] == 0
    assert store.backup_archive(tmp_path / "backups")["status"] == "empty"

    # P0-2: available_at must NOT be hardcoded to 15:00 when fetched at 16:42!
    late_fetch = "2026-12-10T16:42:15+08:00"
    meta1 = store.save_close(_archive_snapshot("2026-12-10", partial=True, fetched_at=late_fetch))
    assert meta1["version"] == "v1" and meta1["status"] == "partial"
    assert meta1["market_time"] == "2026-12-10T15:00:05+08:00"
    assert meta1["fetched_at"] == late_fetch
    assert meta1["available_at"] == late_fetch
    assert meta1["published_at"] is not None

    # Earlier available_at passed explicitly must NOT masquerade before fetched_at.
    bad_snap = _archive_snapshot("2026-12-10", partial=True, fetched_at=late_fetch)
    bad_snap["available_at"] = "2026-12-10T15:00:00+08:00"
    meta_clamped = store.save_snapshot(bad_snap, channel="backfill", fetched_at=late_fetch)
    assert meta_clamped["available_at"] == late_fetch

    # Cross-pool conflict must be preserved, NOT silently overwritten!
    c_meta = store.save_close(_archive_snapshot("2026-12-10", conflict=True))
    assert c_meta["version"] == "v2"
    assert c_meta["status"] == "partial"
    assert c_meta["conflict_count"] == 1
    assert c_meta["conflicts"][0]["code"] == "600001"
    assert set(c_meta["conflicts"][0]["pools"]) == {"up", "zb"}
    c_rows = {r["code"]: r for r in store.read_rows("2026-12-10", channel="close")}
    assert c_rows["600001"]["limit_status"] == "conflict"
    assert json.loads(c_rows["600001"]["conflict_flags"]) == ["up_and_zb"]
    assert c_rows["600001"]["pool_memberships"] == "up,zb"

    # Clean complete retry produces v3 and blocks overwrite.
    meta3 = store.save_close(_archive_snapshot("2026-12-10", partial=False, conflict=False))
    assert meta3["version"] == "v3" and meta3["status"] == "complete"
    meta4 = store.save_close(_archive_snapshot("2026-12-10", partial=True))
    assert meta4["version"] == "v3" and meta4["status"] == "complete"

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

    # Real backup + restore drill verify cleanly.
    bkp = store.backup_archive(tmp_path / "backups")
    assert bkp["status"] == "verified"
    assert (Path(bkp["backup_path"]) / "manifest.json").is_file()
    drill = store.restore_drill(tmp_path / "isolated-restore")
    assert drill["status"] == "verified"
    assert drill["verified_files"] == drill["checked_files"] >= 4

    # Corrupt file detection must fail restore drill (not report verified).
    corrupt = store.root / "close" / "2026-12-19" / "v1.parquet"
    corrupt.parent.mkdir(parents=True, exist_ok=True)
    corrupt.write_bytes(b"not-a-parquet")
    assert store.restore_drill()["status"] == "failed"


def test_heat_store_archive_failure_not_swallowed_and_repair(tmp_path, monkeypatch):
    heat = HeatStore(tmp_path)
    snap = _archive_snapshot("2026-12-10", partial=False)
    snap.update(count=2, concepts={}, ranks={})

    def fail_save(*a, **kw):
        raise OSError("archive disk full")

    monkeypatch.setattr(heat.archive, "save_close", fail_save)
    result = heat.save(snap)
    assert result["status"] == "failed"
    assert "archive disk full" in result["error"]
    assert heat.last_archive_result["status"] == "failed"
    assert len(heat.archive.read_failures("2026-12-10")) == 1

    # Main snapshot already exists, yet repair_archive can still fix the missing archive!
    monkeypatch.undo()
    repaired = heat.repair_archive(
        "2026-12-10", snapshot_override=snap, allow_network_missing=False
    )
    assert repaired["status"] == "complete"
    assert repaired["repaired"] is True
    assert heat.archive.read_meta("2026-12-10", "close")["version"] == "v1"


def test_heat_schedule_engine_defaults_retry_and_recovery(tmp_path):
    sched = HeatScheduleStore(tmp_path)
    tasks = sched.list_tasks()
    assert len(tasks) == 5 and all(t["enabled"] is False for t in tasks)

    # Disabled tasks never run on tick.
    now = datetime(2026, 12, 10, 16, 10, tzinfo=SHANGHAI)
    assert sched.due_tasks(now=now, is_trading_day=True) == []

    sched.update_task("archive_close", enabled=True, run_time="15:30", max_retries=1)
    # Non-trading day or unknown calendar must skip trading_days task!
    assert sched.due_tasks(now=now, is_trading_day=False) == []
    assert sched.due_tasks(now=now, is_trading_day=None) == []

    # Simulate process restart leaving task in `running` state.
    sched.record_run("archive_close", day="2026-12-10", status="running", message="started")
    restarted = HeatScheduleStore(tmp_path)
    t_after = next(t for t in restarted.list_tasks() if t["code"] == "archive_close")
    assert t_after["last_status"] == "interrupted"

    # Bounded retry executes handler and marks done.
    res = restarted.tick(
        now=now,
        is_trading_day=True,
        handlers={"archive_close": lambda d: {"status": "done", "message": f"{d} ok"}},
    )
    assert len(res) == 1 and res[0]["last_status"] == "done"
    # Second tick on same day does NOT re-run completed task.
    assert restarted.due_tasks(now=now, is_trading_day=True) == []

    # Verify real handler registry covers all 5 template codes.
    from ai_quant_assistant.storage.heat_schedule import build_schedule_handlers
    from ai_quant_assistant.storage.market_heat import HeatStore

    handlers = build_schedule_handlers(HeatStore(tmp_path))
    assert set(handlers.keys()) == {
        "archive_close",
        "archive_retry_missing",
        "after_hours_supplement",
        "live_opinion",
        "archive_verify_backup",
    }
    assert handlers["archive_verify_backup"]("2026-12-10")["status"] == "skipped"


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
        assert len(demo_data["by_source"]) == 6

        real_data = client.get("/api/v1/market-heat/quality?days=10").json()
        assert real_data["calendar_known"] is False
        assert real_data["completeness_rate"] is None

        # Restore drill & backup on empty archive must NOT return verified!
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
        assert drill["status"] == "empty"
        backup = client.post("/api/v1/market-heat/quality/backup", json={"confirm": True}).json()
        assert backup["status"] == "empty"

        # Schedule list defaults disabled; update requires confirm=true.
        s_list = client.get("/api/v1/market-heat/quality/schedules").json()["tasks"]
        assert all(t["enabled"] is False for t in s_list)
        assert (
            client.post(
                "/api/v1/market-heat/quality/schedules/archive_close",
                json={"confirm": False, "enabled": True},
            ).status_code
            == 422
        )
        upd = client.post(
            "/api/v1/market-heat/quality/schedules/archive_close",
            json={"confirm": True, "enabled": True, "time": "15:35"},
        ).json()["task"]
        assert upd["enabled"] is True and upd["time"] == "15:35"

    from test_platform_operations import _settings as auth_settings

    sec = auth_settings(tmp_path / "auth", web_password="pw", web_session_secret="sec")
    with TestClient(create_app(sec)) as c:
        assert c.get("/market/heat/quality", follow_redirects=False).status_code == 303
        assert c.get("/api/v1/market-heat/quality").status_code == 401
        assert (
            c.post("/api/v1/market-heat/quality/restore-drill", json={"confirm": True}).status_code
            == 401
        )
        assert (
            c.post("/api/v1/market-heat/quality/backup", json={"confirm": True}).status_code == 401
        )
        assert (
            c.post("/api/v1/market-heat/quality/retry-missing", json={"confirm": True}).status_code
            == 401
        )

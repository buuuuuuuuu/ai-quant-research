import json
import threading
import time
from datetime import datetime
from pathlib import Path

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
from ai_quant_assistant.storage.heat_schedule import HeatScheduleStore, build_schedule_handlers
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
        "600003": dict(
            name="丙股",
            industry="化工",
            price=8.8,
            change=2.1,
            amount=3100000.0,
            float_cap=80000000.0,
            turnover=3.8,
            trade_status="trading",
            is_st=False,
            quote_time=f"{day}T15:00:02+08:00",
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


def test_quality_fixed_sample_enabled_at_and_natural_days():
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
    records["2026-12-09"]["live_opinion_status"] = "ready"

    # Due-time & enabled_at filtering.
    before_close = datetime(2026, 12, 10, 14, 0, tzinfo=SHANGHAI)
    assert (
        filter_due_days(expected + ["2026-12-11"], now=before_close, due_hhmm="15:30")
        == expected[:9]
    )
    assert filter_due_days(
        expected,
        now=datetime(2026, 12, 10, 23, 0, tzinfo=SHANGHAI),
        due_hhmm="22:00",
        enabled_at="2026-12-09T10:00:00+08:00",
    ) == ["2026-12-09", "2026-12-10"]
    # Enabled AFTER due_time on 2026-12-09 -> 2026-12-09 is excluded from denominator!
    assert filter_due_days(
        expected,
        now=datetime(2026, 12, 10, 23, 0, tzinfo=SHANGHAI),
        due_hhmm="22:00",
        enabled_at="2026-12-09T23:00:00+08:00",
    ) == ["2026-12-10"]

    res = compute_quality(
        expected + [expected[0]],
        records,
        source_meta={
            "live_opinion": {
                "enabled": True,
                "enabled_at": "2026-12-09T10:00:00+08:00",
                "due_time": "22:00",
                "calendar": "natural_days",
            }
        },
        natural_days=["2026-12-08", "2026-12-09", "2026-12-10"],
        now=datetime(2026, 12, 10, 23, 0, tzinfo=SHANGHAI),
    )
    assert res["calendar_known"] is True
    assert res["expected_count"] == 10
    assert res["complete_count"] == 7
    assert res["partial_count"] == 2
    assert res["missing_count"] == 1
    assert res["completeness_rate"] == 70.0
    by_src = {s["code"]: s for s in res["by_source"]}
    assert by_src["zb_pool"]["completeness_rate"] == 80.0
    assert by_src["live_opinion"]["due_days"] == 2
    assert by_src["live_opinion"]["complete_days"] == 1
    assert by_src["live_opinion"]["completeness_rate"] == 50.0

    unknown = compute_quality(None, records)
    assert unknown["calendar_known"] is False
    assert unknown["completeness_rate"] is None


def test_templates_disabled_and_field_map_complete():
    assert all(t["enabled"] is False for t in SCHEDULE_TEMPLATES)
    fields = {f["field"] for f in FIELD_DICTIONARY}
    assert any("封单金额" in f for f in fields)
    assert any("涨停原因" in f for f in fields)


def test_archive_row_completeness_and_persisted_backup_tamper(tmp_path, monkeypatch):
    store = HeatArchiveStore(tmp_path)

    # Empty archive restore drill and backup must NOT return verified.
    assert store.restore_drill(tmp_path / "empty-drill")["status"] == "empty"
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

    # P0-4: Row with missing price MUST NOT be marked complete!
    no_price = _archive_snapshot("2026-12-12", partial=False)
    no_price["stocks"]["600001"]["price"] = None
    np_meta = store.save_close(no_price)
    assert np_meta["status"] == "partial"
    assert any("收盘价" in m for m in np_meta["required_missing"])

    # P0-4: Row with unknown trade_status (not in stocks) MUST NOT be marked complete!
    unk_stat = _archive_snapshot("2026-12-13", partial=False)
    del unk_stat["stocks"]["600003"]
    us_meta = store.save_close(unk_stat)
    assert us_meta["status"] == "partial"
    assert any("交易状态未知" in m for m in us_meta["required_missing"])

    # Cross-pool conflict preserved, NOT silently overwritten!
    c_meta = store.save_close(_archive_snapshot("2026-12-10", conflict=True))
    assert c_meta["version"] == "v2" and c_meta["status"] == "partial"
    assert c_meta["conflict_count"] == 1
    c_rows = {r["code"]: r for r in store.read_rows("2026-12-10", channel="close")}
    assert c_rows["600001"]["limit_status"] == "conflict"
    assert json.loads(c_rows["600001"]["conflict_flags"]) == ["up_and_zb"]

    # Clean complete retry produces v3 and blocks overwrite.
    meta3 = store.save_close(_archive_snapshot("2026-12-10", partial=False, conflict=False))
    assert meta3["version"] == "v3" and meta3["status"] == "complete"
    assert store.save_close(_archive_snapshot("2026-12-10", partial=True))["version"] == "v3"

    # P1-3: Without any persisted backup, restore_drill reports empty/no_backup (NOT verified!).
    assert store.restore_drill(tmp_path / "no-bkp")["source_kind"] == "no_backup"

    # Real backup + restore strictly from persisted backup verifies cleanly.
    bkp = store.backup_archive()
    assert bkp["status"] == "verified"
    bkp_dir = Path(bkp["backup_path"])
    assert (bkp_dir / "manifest.json").is_file()
    drill = store.restore_drill(tmp_path / "isolated-restore", backup_id=bkp["backup_id"])
    assert drill["status"] == "verified" and drill["source_kind"] == "persisted_backup"

    # Tamper one byte inside persisted incremental backup object -> restore MUST fail!
    obj_file = next((bkp_dir.parent / "objects").iterdir())
    raw = bytearray(obj_file.read_bytes())
    raw[-1] ^= 0xFF
    obj_file.write_bytes(bytes(raw))
    tampered = store.restore_from_backup(bkp["backup_id"], target_dir=tmp_path / "tampered-restore")
    assert tampered["status"] == "failed" and tampered["mismatches"]


def test_repair_archive_without_override_merges_without_downgrade(tmp_path, monkeypatch):
    """P0-4: repair_archive WITHOUT snapshot_override preserves richer archive fields!"""
    heat = HeatStore(tmp_path)
    full_snap = _archive_snapshot("2026-12-10", partial=False)
    full_snap.update(count=3, concepts={}, ranks={})

    # Write main heat/sentiment snapshots (legacy v1 has NO seal_amount/open_count/days_down!).
    # Simulate archive writing v1 with rich up_meta (seal_amount=3.2e6) but missing zb.
    partial_snap = _archive_snapshot("2026-12-10", partial=True)
    partial_snap.update(count=3, concepts={}, ranks={})

    orig_save_close = heat.archive.save_close
    monkeypatch.setattr(
        heat.archive, "save_close", lambda s, **kw: orig_save_close(partial_snap, **kw)
    )
    heat.save(full_snap)
    monkeypatch.undo()

    v1_meta = heat.archive.read_meta("2026-12-10", "close")
    assert v1_meta["status"] == "partial" and "炸板池" in v1_meta["required_missing"]

    # Call repair_archive WITHOUT snapshot_override!
    repaired = heat.repair_archive("2026-12-10", allow_network_missing=False)
    assert repaired["repaired"] is True
    v2_meta = heat.archive.read_meta("2026-12-10", "close")
    assert v2_meta["version"] == "v2"
    rows = {r["code"]: r for r in heat.archive.read_rows("2026-12-10", channel="close")}
    # Rich v1 fields MUST NOT be wiped out by sparser legacy snapshot!
    assert rows["600001"]["seal_amount"] == 3200000.0
    assert rows["600001"]["seal_unit"] == "元"
    assert rows["600002"]["days_down"] == 2
    # Missing zb pool WAS merged from local sentiment snapshot!
    assert rows["600003"]["limit_status"] == "broken"


def test_heat_store_archive_failure_not_swallowed(tmp_path, monkeypatch):
    heat = HeatStore(tmp_path)
    snap = _archive_snapshot("2026-12-10", partial=False)
    snap.update(count=3, concepts={}, ranks={})

    def fail_save(*a, **kw):
        raise OSError("archive disk full")

    monkeypatch.setattr(heat.archive, "save_close", fail_save)
    result = heat.save(snap)
    assert result["status"] == "failed" and "archive disk full" in result["error"]
    assert len(heat.archive.read_failures("2026-12-10")) == 1


def test_scheduler_concurrency_timeout_recovery_and_channel_switches(tmp_path):
    """P0-5 & P1-7: dual instances run once, live task not interrupted, dead PID recovers, timeout fails."""
    sched_a = HeatScheduleStore(tmp_path)
    assert all(t["enabled"] is False for t in sched_a.list_tasks())
    sched_a.update_task(
        "archive_close", enabled=True, run_time="15:30", max_retries=1, timeout_seconds=5
    )
    now = datetime(2026, 12, 10, 16, 10, tzinfo=SHANGHAI)

    # Dual-instance concurrent tick() -> task executes STRICTLY ONCE!
    started = threading.Event()
    release = threading.Event()
    run_count = 0
    count_lock = threading.Lock()

    def slow_handler(day):
        nonlocal run_count
        with count_lock:
            run_count += 1
        started.set()
        release.wait(timeout=2.0)
        return {"status": "done", "message": f"{day} ok"}

    t1 = threading.Thread(
        target=lambda: sched_a.tick(
            now=now, is_trading_day=True, handlers={"archive_close": slow_handler}
        )
    )
    t1.start()
    assert started.wait(timeout=2.0)

    # While A is actively running, creating a NEW instance B & calling tick() MUST NOT interrupt A or duplicate run!
    sched_b = HeatScheduleStore(tmp_path)
    b_res = sched_b.tick(now=now, is_trading_day=True, handlers={"archive_close": slow_handler})
    assert b_res == []
    cur_state = next(t for t in sched_b.list_tasks() if t["code"] == "archive_close")
    assert cur_state["last_status"] == "running"

    release.set()
    t1.join(timeout=3.0)
    assert run_count == 1
    assert (
        next(t for t in sched_b.list_tasks() if t["code"] == "archive_close")["last_status"]
        == "done"
    )

    # Simulate crashed process (free lock + dead PID + expired lease) -> recover_stale marks interrupted!
    sched_b.record_run(
        "after_hours_supplement",
        day="2026-12-10",
        status="running",
        pid=999999,
        lease_until=time.time() - 60,
    )
    recovered = sched_b.recover_stale()
    assert "after_hours_supplement" in recovered
    after = next(t for t in sched_b.list_tasks() if t["code"] == "after_hours_supplement")
    assert after["last_status"] == "interrupted"

    # Timeout test.
    sched_b.update_task(
        "archive_verify_backup", enabled=True, run_time="15:00", timeout_seconds=1, max_retries=0
    )
    timeout_res = sched_b.tick(
        now=now,
        is_trading_day=True,
        handlers={"archive_verify_backup": lambda d: (time.sleep(1.5), {"status": "done"})[1]},
    )
    assert timeout_res[0]["last_status"] == "running"
    assert "仍在运行" in (timeout_res[0]["last_error"] or "")
    for _ in range(40):
        st = next(t for t in sched_b.list_tasks() if t["code"] == "archive_verify_backup")
        if st["last_status"] != "running":
            break
        time.sleep(0.05)
    assert st["last_status"] == "failed"
    assert "超时" in timeout_res[0]["last_error"]

    # P1-7: live_opinion handler respects per-channel enable switches!
    class DummyLive:
        def __init__(self):
            self.calls = []

        def collect(self, day, selected, report):
            self.calls.append(list(selected))
            return {c: "ready" for c in selected}

    hs = HeatStore(tmp_path)
    dummy = DummyLive()
    handlers = build_schedule_handlers(hs, live_opinion=dummy)
    # Default: all channels False -> skipped!
    assert handlers["live_opinion"]("2026-12-10")["status"] == "skipped"
    assert dummy.calls == []
    # Enable only `snowball` -> collects ONLY `snowball`!
    hs.schedules.update_task("live_opinion", enabled=True, channels={"snowball": True})
    assert handlers["live_opinion"]("2026-12-10")["status"] == "done"
    assert dummy.calls == [["snowball"]]


def test_quality_api_demo_readonly_and_auth(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(HeatFeed, "request", lambda *a, **kw: pytest.fail("read triggered network"))
    with TestClient(create_app(settings)) as client:
        page = client.get("/market/heat/quality?demo=true")
        assert page.status_code == 200 and "数据质量与归档" in page.text
        demo_data = client.get("/api/v1/market-heat/quality?days=10&demo=true").json()
        assert demo_data["calendar_known"] is True
        assert demo_data["expected_count"] == 10
        assert demo_data["completeness_rate"] == 80.0
        assert len(demo_data["by_source"]) == 6

        real_data = client.get("/api/v1/market-heat/quality?days=10").json()
        assert real_data["calendar_known"] is False and real_data["completeness_rate"] is None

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
        assert (
            client.post("/api/v1/market-heat/quality/restore-drill", json={"confirm": True}).json()[
                "status"
            ]
            == "empty"
        )
        assert (
            client.post("/api/v1/market-heat/quality/backup", json={"confirm": True}).json()[
                "status"
            ]
            == "empty"
        )

        s_list = client.get("/api/v1/market-heat/quality/schedules").json()["tasks"]
        assert all(t["enabled"] is False for t in s_list)
        upd = client.post(
            "/api/v1/market-heat/quality/schedules/live_opinion",
            json={"confirm": True, "enabled": True, "channels": {"vote": True}},
        ).json()["task"]
        assert (
            upd["enabled"] is True
            and upd["channels"]["vote"] is True
            and upd["channels"]["forum"] is False
        )
        assert upd["enabled_at"] is not None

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


def test_quality_reads_real_live_opinion_records(tmp_path):
    """P1-1: quality_report reads real market-opinion-live-v1/YYYY-MM-DD.parquet records."""
    from ai_quant_assistant.storage.live_opinion import LiveOpinionStore
    from ai_quant_assistant.storage.market_heat import HeatStore, _atomic_write

    settings = _settings(tmp_path)
    store = HeatStore(settings.cache_dir)
    live = LiveOpinionStore(store)
    today = datetime.now(SHANGHAI).date().isoformat()
    # Enable live_opinion with only `vote` channel, backdating enabled_at so today is due.
    store.schedules.update_task(
        "live_opinion",
        enabled=True,
        run_time="00:00",
        channels={"vote": True, "forum": False, "snowball": False},
        now=datetime(2026, 1, 1, 0, 0, tzinfo=SHANGHAI),
    )
    _atomic_write(
        live.root,
        live.path(today),
        [{"day": today}],
        b"live",
        dict(day=today, sources={"vote": {"status": "ready", "count": 42}}),
    )
    with TestClient(create_app(settings)) as client:
        q = client.get("/api/v1/market-heat/quality?days=7").json()
        op = next(s for s in q["by_source"] if s["code"] == "live_opinion")
        assert op["enabled"] is True
        assert op["due_days"] >= 1
        assert op["complete_days"] == 1
        assert op["partial_days"] == 0


def test_schedule_timeout_prevents_concurrent_duplicate_worker(tmp_path):
    """P0-3: When a task exceeds timeout, immediate second tick MUST NOT start a second worker."""
    import threading
    import time

    sched = HeatScheduleStore(tmp_path)
    sched.update_task(
        "archive_close", enabled=True, run_time="00:00", timeout_seconds=1, max_retries=3
    )

    release = threading.Event()
    started = threading.Event()
    guard = threading.Lock()
    active = 0
    max_active = 0
    calls = 0

    def slow_handler(_day):
        nonlocal active, max_active, calls
        with guard:
            active += 1
            calls += 1
            max_active = max(max_active, active)
        started.set()
        release.wait(timeout=5.0)
        with guard:
            active -= 1
        return {"status": "done"}

    now = datetime(2026, 12, 10, 16, 0, tzinfo=SHANGHAI)
    # First tick times out after 1s while slow_handler is still running.
    res1 = sched.tick(now=now, is_trading_day=True, handlers={"archive_close": slow_handler})
    assert started.is_set()
    assert res1 and res1[0]["last_status"] == "running"
    assert "仍在运行" in (res1[0]["last_error"] or "")

    # Immediate second tick (even from a brand new instance!) MUST NOT launch a second worker!
    sched2 = HeatScheduleStore(tmp_path)
    res2 = sched2.tick(now=now, is_trading_day=True, handlers={"archive_close": slow_handler})
    assert res2 == []
    assert calls == 1
    assert max_active == 1

    # Release first worker -> lock releases and task transitions cleanly to failed.
    release.set()
    for _ in range(40):
        st = next(t for t in sched2.list_tasks() if t["code"] == "archive_close")
        if st["last_status"] != "running":
            break
        time.sleep(0.05)
    st = next(t for t in sched2.list_tasks() if t["code"] == "archive_close")
    assert st["last_status"] == "failed"
    assert st["attempts_today"] == 1
    assert not any(entry.get("status") == "done" for entry in st["logs"])
    assert max_active == 1


def test_calendar_null_aux_fields_unverified(tmp_path):
    """P0-4: 12-11 & 12-15 with NULL previous_open_date and session_no MUST NOT be verified."""
    from datetime import date

    from ai_quant_assistant.api.heat_research_routes import load_open_days_verified
    from ai_quant_assistant.storage.database import LocalDatabase
    from ai_quant_assistant.storage.layout import DataLayout

    settings = _settings(tmp_path)
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    with db.connect() as conn:
        conn.executemany(
            """INSERT INTO trading_calendar
               (exchange, trade_date, is_open, previous_open_date, session_no, source, source_batch_id)
               VALUES ('SSE', ?, true, NULL, NULL, 'akshare', 'b1')""",
            [(date(2026, 12, 11),), (date(2026, 12, 15),)],
        )
    days, ok = load_open_days_verified(db, "2026-12-11", "2026-12-15")
    assert days == ["2026-12-11", "2026-12-15"]
    assert ok is False


def test_archive_missing_trade_status_and_source_partial(tmp_path):
    """P1-1: Missing trade_status MUST become 'unknown' (not 'trading'), and stocks source is partial."""
    from ai_quant_assistant.research.heat_quality import compute_quality

    store = HeatArchiveStore(tmp_path)
    snap = _archive_snapshot("2026-12-10", partial=False)
    first_code = next(iter(snap["stocks"]))
    del snap["stocks"][first_code]["trade_status"]
    meta = store.save_close(snap)
    assert meta["status"] == "partial"
    assert any("交易状态未知" in f for f in meta["required_missing"])
    rows = store.read_rows("2026-12-10", channel="close", columns=["code", "trade_status"])
    r1 = next(r for r in rows if r["code"] == first_code)
    assert r1["trade_status"] == "unknown"

    q = compute_quality(
        ["2026-12-10"],
        {"2026-12-10": meta},
        now=datetime(2026, 12, 10, 16, 0, tzinfo=SHANGHAI),
    )
    stocks_src = next(s for s in q["by_source"] if s["code"] == "stocks")
    assert stocks_src["partial_days"] == 1
    assert stocks_src["complete_days"] == 0


def test_incremental_backup_reuses_unchanged_objects(tmp_path):
    """P1-5: Second backup copies ONLY newly added file and reuses unchanged historical objects."""
    store = HeatArchiveStore(tmp_path)
    store.save_close(_archive_snapshot("2026-12-10", partial=False))
    b1 = store.backup_archive()
    assert b1["status"] == "verified"
    assert b1["backup_mode"] == "incremental"
    assert b1["copied_files"] == 1 and b1["reused_files"] == 0

    store.save_close(_archive_snapshot("2026-12-11", partial=False))
    b2 = store.backup_archive()
    assert b2["status"] == "verified"
    assert b2["base_backup_id"] == b1["backup_id"]
    assert b2["copied_files"] == 1 and b2["reused_files"] == 1

    # Restoring from b2 reconstructs BOTH files cleanly.
    drill = store.restore_from_backup(b2["backup_id"], target_dir=tmp_path / "restore-b2")
    assert drill["status"] == "verified" and drill["verified_files"] == 2


def test_schedule_windows_lock_and_refuses_lockless(tmp_path, monkeypatch):
    """P1-5: Uses msvcrt.locking on Windows and refuses lockless execution when neither exists."""
    import builtins
    import types

    sched = HeatScheduleStore(tmp_path)
    real_import = builtins.__import__
    calls = []

    fake_msvcrt = types.SimpleNamespace(
        LK_NBLCK=1,
        LK_UNLCK=2,
        locking=lambda fd, mode, nbytes: calls.append((mode, nbytes)),
    )

    def import_windows(name, *args, **kwargs):
        if name == "fcntl":
            raise ImportError("no fcntl on windows")
        if name == "msvcrt":
            return fake_msvcrt
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_windows)
    fd = sched._acquire_exec_fd("archive_close")
    assert fd is not None
    assert calls == [(1, 1)]
    sched._release_exec_fd(fd)
    assert calls == [(1, 1), (2, 1)]

    def import_neither(name, *args, **kwargs):
        if name in ("fcntl", "msvcrt"):
            raise ImportError(f"no {name}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_neither)
    with pytest.raises(RuntimeError, match="拒绝无锁运行"):
        sched._acquire_exec_fd("archive_close")


def test_archive_structured_codes_and_legacy_v1_reconciliation(tmp_path):
    """MARKET-HEAT-10A P0-2 & P0-4: structured missing_codes reconcile accurately with legacy-v1 snapshots."""
    from ai_quant_assistant.storage.database import LocalDatabase
    from ai_quant_assistant.storage.layout import DataLayout

    # 1) New archive records emit structured missing_codes/required_missing_codes/optional_missing_codes
    arch = HeatArchiveStore(tmp_path / "arch")
    snap = _archive_snapshot("2026-12-22", partial=True)
    snap["stocks"]["600003"]["price"] = None
    meta = arch.save_close(snap)
    assert "zb_pool" in meta["missing_codes"]
    assert "close_price" in meta["missing_codes"]
    assert "reason_text" in meta["optional_missing_codes"]
    assert "reason_text" not in meta["required_missing_codes"]
    assert meta["status"] == "partial"

    # 2) Legacy-v1 snapshot (market-heat-v1 + market-sentiment-v1 with up_meta/zb/down_codes, no raw yzt pool)
    settings = _settings(tmp_path)
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO trading_calendar (exchange, trade_date, is_open, previous_open_date, session_no, source, source_batch_id)
               VALUES ('SSE', DATE '2026-12-22', TRUE, DATE '2026-12-21', 1, 'akshare:test', 'b-0'),
                      ('SSE', DATE '2026-12-23', TRUE, DATE '2026-12-22', 2, 'akshare:test', 'b-0')"""
        )

    hs = HeatStore(settings.cache_dir)
    import pyarrow as pa
    import pyarrow.parquet as pq

    for d in ("2026-12-22", "2026-12-23"):
        hs.root.mkdir(parents=True, exist_ok=True)
        row = dict(
            key="600001",
            kind="stock",
            name="甲股",
            score=60.0,
            weight=100,
            amount=1e7,
            change=1.5,
            excess=0.5,
            up=1,
            count=1,
            day=d,
            payload=json.dumps({"key": "600001", "kind": "stock", "name": "甲股", "change": 1.5}),
        )
        tbl = pa.Table.from_pylist([row]).replace_schema_metadata(
            {b"heat": json.dumps({"date": d, "source": "test", "observed": f"{d}T16:00:00+08:00", "warnings": []}).encode()}
        )
        pq.write_table(tbl, hs.path(d))
        hs.sentiment.save(
            dict(
                date=d,
                source="test",
                benchmark=0.0,
                stocks={"600001": dict(name="甲股", change=1.5, amount=1e7, turnover=2.0)},
                up={"600001": 1},
                up_meta={"600001": dict(lbc=1, fbt="09:35:00", lbt="09:35:00", zbc=0)},
                zb={},
                down={},
                yesterday_zt_change=1.85,
            )
        )

    with TestClient(create_app(settings)) as client:
        q = client.get("/api/v1/market-heat/quality?days=7").json()
        by_src = {s["code"]: s for s in q["by_source"]}
        assert by_src["zt_pool"]["completeness_rate"] == 100.0
        assert by_src["zb_pool"]["completeness_rate"] == 100.0
        # Legacy-v1 lacks raw yesterday_zt pool, dt detail fields, and per-stock close/trade_status!
        assert by_src["yesterday_zt"]["missing_days"] >= 2
        assert by_src["yesterday_zt"]["completeness_rate"] == 0.0
        assert by_src["dt_pool"]["partial_days"] >= 2
        assert by_src["dt_pool"]["completeness_rate"] == 0.0
        assert by_src["stocks"]["partial_days"] >= 2
        assert by_src["stocks"]["completeness_rate"] == 0.0

        # P0-4: Historical date switch tags quality summary explicitly as latest_ops
        hist_sum = client.get("/api/v1/market-heat/summary?day=2026-12-22").json()
        qs = hist_sum["quality"]
        assert qs["as_of_mode"] == "latest_ops"
        assert qs["selected_day"] == "2026-12-22"
        assert qs["selected_day_status"] == "partial"
        if qs["latest_date"] and qs["latest_date"] != "2026-12-22":
            assert qs["cutoff_differs_from_selected"] is True


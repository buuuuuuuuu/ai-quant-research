from __future__ import annotations

from datetime import date, datetime

import pandas as pd
import pytest

from ai_quant_assistant.domain.models import (
    DailySignalRule,
    DailySignalStrategySpec,
    FactorComponent,
)
from ai_quant_assistant.research.daily_signal import DailySignalStrategyService
from ai_quant_assistant.storage.database import LocalDatabase
from ai_quant_assistant.storage.layout import DataLayout


@pytest.fixture
def pit_database(tmp_path) -> LocalDatabase:
    layout = DataLayout.from_root(tmp_path / "data")
    database = LocalDatabase(layout.root / "catalog.duckdb", layout)
    database.initialize()
    with database.connect() as conn:
        # Three securities: normal, late listing, and delisted mid-period.
        conn.execute(
            """
            INSERT INTO security_master
                (security_id, symbol, exchange, name, list_date, delist_date, status, source, source_batch_id)
            VALUES
                ('SSE.600001', '600001', 'SSE', 'Alpha', DATE '2020-01-01', NULL, 'active', 'test', 'b0'),
                ('SZSE.000002', '000002', 'SZSE', 'Beta', DATE '2024-05-01', NULL, 'active', 'test', 'b0'),
                ('SZSE.000003', '000003', 'SZSE', 'Gamma', DATE '2020-01-01', DATE '2024-06-15', 'delisted', 'test', 'b0')
            """
        )
        # Multiple periods, restatement on same report_period_end, and boundary published_at == cutoff.
        reports = [
            ("r1", "SSE.600001", date(2023, 12, 31), "annual", datetime(2024, 3, 20, 18, 0), datetime(2024, 3, 20, 19, 0)),
            ("r2", "SSE.600001", date(2023, 12, 31), "annual", datetime(2024, 4, 10, 15, 0), datetime(2024, 4, 10, 16, 0)),
            ("r3", "SSE.600001", date(2024, 3, 31), "q1", datetime(2024, 4, 28, 8, 0), datetime(2024, 4, 28, 9, 0)),
            ("r4", "SZSE.000002", date(2023, 12, 31), "annual", datetime(2024, 3, 15, 10, 0), datetime(2024, 3, 15, 11, 0)),
            ("r5", "SZSE.000003", date(2023, 12, 31), "annual", datetime(2024, 3, 25, 10, 0), datetime(2024, 3, 25, 11, 0)),
        ]
        for rid, sid, period_end, rtype, pub_at, obs_at in reports:
            conn.execute(
                """
                INSERT INTO financial_report
                    (report_id, security_id, report_period_end, report_type, published_at,
                     availability_source, source, source_batch_id, raw_sha256, quality_status, observed_at)
                VALUES (?, ?, ?, ?, ?, 'matched_announcement', 'test', 'batch-1', 'sha', 'published', ?)
                """,
                [rid, sid, period_end, rtype, pub_at, obs_at],
            )
        metrics = [
            ("r1", "SSE.600001", date(2023, 12, 31), datetime(2024, 3, 20, 18, 0), "roe", 10.5),
            ("r2", "SSE.600001", date(2023, 12, 31), datetime(2024, 4, 10, 15, 0), "roe", 12.0),
            ("r3", "SSE.600001", date(2024, 3, 31), datetime(2024, 4, 28, 8, 0), "roe", 15.2),
            ("r4", "SZSE.000002", date(2023, 12, 31), datetime(2024, 3, 15, 10, 0), "roe", 9.0),
            ("r5", "SZSE.000003", date(2023, 12, 31), datetime(2024, 3, 25, 10, 0), "roe", 8.0),
            ("r1", "SSE.600001", date(2023, 12, 31), datetime(2024, 3, 20, 18, 0), "net_profit_yoy", 5.0),
        ]
        for rid, sid, period_end, pub_at, code, val in metrics:
            conn.execute(
                """
                INSERT INTO financial_metric
                    (report_id, security_id, report_period_end, published_at, metric_code,
                     metric_value, unit, source_batch_id, quality_status)
                VALUES (?, ?, ?, ?, ?, ?, '%', 'batch-1', 'published')
                """,
                [rid, sid, period_end, pub_at, code, val],
            )
    return database


def test_factor_panel_matches_read_factor_snapshot_exactly(pit_database: LocalDatabase) -> None:
    symbols = ("600001", "000002", "000003")
    factors = ("roe", "net_profit_yoy")
    panel = pit_database.read_factor_panel(symbols, factors, "2024-07-02 00:00:00")

    cutoffs = [
        "2024-03-19 15:00:00",  # before 600001 r1, 000002 not yet listed
        "2024-03-21 15:00:00",  # 600001 r1 visible
        "2024-04-10 15:00:00",  # exact boundary: r2 published_at == cutoff must NOT be visible
        "2024-04-10 15:00:01",  # r2 restatement now visible
        "2024-04-28 15:00:00",  # r3 Q1 visible, 000002 still not listed
        "2024-05-01 15:00:00",  # 000002 listed today -> visible
        "2024-06-15 15:00:00",  # 000003 delist_date == today -> still visible
        "2024-06-16 15:00:00",  # 000003 delisted yesterday -> excluded
    ]
    for factor in factors:
        for as_of in cutoffs:
            expected = pit_database.read_factor_snapshot(symbols, factor, as_of)
            actual = panel.snapshot(factor, as_of)
            pd.testing.assert_frame_equal(
                actual.reset_index(drop=True),
                expected.reset_index(drop=True),
                check_dtype=False,
            )


def test_research_engines_preload_financial_factors_once_not_per_rebalance(
    tmp_path, monkeypatch
) -> None:
    from test_factor_backtest import _database

    from ai_quant_assistant.domain.models import FactorBacktestSpec, FactorLabSpec
    from ai_quant_assistant.research.factor_backtest import FactorBacktestService
    from ai_quant_assistant.research.factor_lab import FactorLabService

    database = _database(tmp_path)

    direct_snapshot_calls = 0
    original_snapshot = database.read_factor_snapshot

    def counting_snapshot(*args, **kwargs):
        nonlocal direct_snapshot_calls
        direct_snapshot_calls += 1
        return original_snapshot(*args, **kwargs)

    panel_calls = 0
    original_panel = database.read_factor_panel

    def counting_panel(*args, **kwargs):
        nonlocal panel_calls
        panel_calls += 1
        return original_panel(*args, **kwargs)

    monkeypatch.setattr(database, "read_factor_snapshot", counting_snapshot)
    monkeypatch.setattr(database, "read_factor_panel", counting_panel)

    # 1. Daily signal backtest (daily candidate refresh with financial factor).
    daily_service = DailySignalStrategyService(database=database, artifact_dir=tmp_path / "artifacts")
    daily_spec = DailySignalStrategySpec(
        symbols=("600519", "000001"),
        start_date=date(2024, 1, 10),
        end_date=date(2024, 3, 29),
        candidate_factors=(FactorComponent(code="roe", direction="desc", weight=1.0),),
        candidate_count=2,
        candidate_refresh="daily",
        max_positions=2,
        buy_rules=(DailySignalRule(kind="close_vs_ma", operator="above", window=5),),
        sell_rules=(DailySignalRule(kind="close_vs_ma", operator="below", window=5),),
    )
    daily_result = daily_service.run(daily_spec)
    assert daily_result["status"] == "succeeded"
    assert panel_calls == 1
    assert direct_snapshot_calls == 0

    # 2. Factor backtest (multi-month rebalance).
    panel_calls = 0
    backtest_service = FactorBacktestService(database=database, artifact_dir=tmp_path / "artifacts")
    backtest_spec = FactorBacktestSpec(
        symbols=("600519", "000001"),
        start_date=date(2024, 1, 2),
        end_date=date(2024, 3, 29),
        factor="roe",
        top_n=1,
        rebalance="monthly",
    )
    backtest_result = backtest_service.run(backtest_spec)
    assert backtest_result["status"] == "succeeded"
    assert panel_calls == 1
    assert direct_snapshot_calls == 0

    # 3. Factor lab (grid of multiple combinations shares ONE panel preload).
    panel_calls = 0
    lab_service = FactorLabService(database=database, artifact_dir=tmp_path / "artifacts")
    lab_spec = FactorLabSpec(
        symbols=("600519", "000001", "300750"),
        start_date=date(2024, 1, 2),
        end_date=date(2024, 3, 8),
        factors=(
            FactorComponent(code="roe", direction="desc", weight=1.0),
            FactorComponent(code="debt_asset_ratio", direction="asc", weight=1.0),
        ),
        top_n_values=(1, 2),
        rebalance_values=("monthly",),
        commission_bps_values=(3.0,),
        quantiles=3,
    )
    lab_result = lab_service.run(lab_spec)
    assert lab_result["status"] == "succeeded"
    assert panel_calls == 1
    assert direct_snapshot_calls == 0

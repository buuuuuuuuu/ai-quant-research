"""Regression cases for the v2 execution and report contracts."""

import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from test_daily_signal import _spec as daily_spec
from test_factor_backtest import _service
from test_factor_backtest import _spec as factor_spec
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.api.run_repository import DailySignalRunRepository
from ai_quant_assistant.domain.models import DailySignalRule
from ai_quant_assistant.reports.excel import write_detail
from ai_quant_assistant.research.daily_signal import DailySignalStrategyService
from ai_quant_assistant.research.performance import performance_frames


def test_zero_volatility_is_measured_and_sharpe_undefined():
    nav = pd.DataFrame(
        {
            "date": pd.bdate_range("2024-01-01", periods=64),
            "portfolio_nav": 1.0,
            "benchmark_nav": 1.0,
        }
    )
    rolling = performance_frames(nav)["rolling_risk"]
    assert rolling.rolling_sharpe.isna().all()
    assert rolling.rolling_volatility.iloc[:-1].isna().all()
    assert rolling.rolling_volatility.iloc[-1] == 0


def test_empty_portfolio_and_six_digit_symbols_in_both_apis(tmp_path):
    factor, db = _service(tmp_path)
    client = TestClient(create_app(_settings(tmp_path)))
    spec = factor_spec(symbols=("000001",), initial_capital=1000, end_date=date(2024, 1, 10))
    run = factor.run(spec)
    url = f"/api/v1/backtest-runs/{run['run_id']}"
    positions = Path(run["artifacts"]["positions_csv"])
    assert "symbol" in positions.read_text()
    assert client.get(url).json()["positions"] == []
    positions.write_text("\n")  # Historical format without a header.
    response = client.get(url)
    assert response.status_code == 200
    assert response.json()["positions"] == []
    assert response.json()["selections"][0]["symbol"] == "000001"
    daily = DailySignalStrategyService(database=db, artifact_dir=tmp_path / "artifacts")
    result = daily.run(daily_spec(symbols=("000001",), candidate_factors=()))
    detail = client.get(f"/api/v1/daily-signal-runs/{result['run_id']}").json()
    assert detail["signals"][0]["symbol"] == detail["orders"][0]["symbol"] == "000001"


def test_signal_scale_does_not_change_lots_and_or_evidence_is_strict_json(tmp_path):
    _, db = _service(tmp_path)
    service = DailySignalStrategyService(database=db, artifact_dir=tmp_path / "artifacts")
    opts = dict(
        symbols=("600519",),
        candidate_factors=(),
        buy_rule_mode="any",
        buy_rules=(
            DailySignalRule("close_vs_ma", "above", window=2),
            DailySignalRule("rsi_threshold", "below", window=14, threshold=30),
        ),
    )
    first = service.run(daily_spec(**opts))
    with db.connect() as con:
        con.execute("""UPDATE daily_bar SET open=open*2, high=high*2, low=low*2, close=close*2
                        WHERE adjustment='qfq' AND security_id='SSE.600519'""")
    second = service.run(daily_spec(**opts))
    orders = [pd.read_csv(run["artifacts"]["orders_csv"]).iloc[0] for run in (first, second)]
    assert orders[0].signal_price * 2 == orders[1].signal_price
    for order in orders:
        assert order.sizing_close == pytest.approx(100.6)
        assert order.shares == order.planned_shares == 900
        assert order.notional == pytest.approx(90810)
    evidence = pd.read_csv(first["artifacts"]["signals_csv"]).iloc[0].rule_evidence
    rules = json.loads(evidence, parse_constant=pytest.fail)
    assert rules[0]["matched"] and rules[1]["values"]["rsi_14"] is None
    small = service.run(daily_spec(**opts, initial_capital=5000))
    assert (
        pd.read_csv(small["artifacts"]["signals_csv"]).iloc[0].status
        == "insufficient_cash_or_round_lot"
    )
    assert small["metrics"]["order_attempt_count"] == 0


def test_earlier_prices_do_not_seed_rsi_outside_warmup(tmp_path):
    _, db = _service(tmp_path)
    service = DailySignalStrategyService(database=db, artifact_dir=tmp_path / "artifacts")
    spec = daily_spec(
        symbols=("600519",),
        candidate_factors=(),
        start_date=date(2024, 2, 20),
        end_date=date(2024, 2, 23),
        buy_rules=(DailySignalRule("rsi_threshold", "above", window=14, threshold=80),),
    )
    run = service.run(spec)
    start = run["reproducibility"]["technical_warmup_start"]
    assert start == "2024-01-30"
    with db.connect() as con:
        con.execute(
            """UPDATE daily_bar SET close=300, high=300 WHERE trade_date < ?
                       AND adjustment='qfq' AND security_id='SSE.600519'""",
            [start],
        )
    again = service.run(spec)
    for key in ("indicator_series_csv", "signals_csv", "orders_csv"):
        assert (
            Path(run["artifacts"][key]).read_bytes() == Path(again["artifacts"][key]).read_bytes()
        )
    inputs = run["reproducibility"]["market_inputs_by_symbol"]
    assert inputs == again["reproducibility"]["market_inputs_by_symbol"]
    assert inputs["600519"]["start"] == start
    assert inputs["600519"]["raw_source_batch_ids"] == ["fixture-batch"]


def test_legacy_nan_read_without_modifying_archive(tmp_path):
    path = tmp_path / "signals.csv"
    pd.DataFrame(
        [
            {
                "symbol": "000001",
                "signal_date": "2024-01-01",
                "rule_evidence": '[{"values":{"rsi_14":NaN}}]',
            }
        ]
    ).to_csv(path, index=False)
    original = path.read_bytes()
    repo = DailySignalRunRepository(tmp_path)
    for rows in (
        repo._records(path),
        repo._symbol_records(path, "000001"),
        repo._day_rows(path, "000001", "2024-01-01", ("signal_date",))[0],
    ):
        assert (
            json.loads(rows[0]["rule_evidence"], parse_constant=pytest.fail)[0]["values"]["rsi_14"]
            is None
        )
    assert original == path.read_bytes()


def test_large_indicator_export_is_labeled_and_bounded(tmp_path):
    table = pd.DataFrame({"value": range(500 * 2100)})
    path = tmp_path / "result.xlsx"
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        write_detail(writer, table, "价格指标", "indicator_series.csv")
    book = load_workbook(path, read_only=True)
    assert book.sheetnames[0] == "导出说明"
    assert [cell.value for cell in book["导出说明"][2]] == [
        "价格指标",
        1_050_000,
        5_000,
        "indicator_series.csv",
    ]
    assert book["价格指标"].max_row == 5001
    assert len(table) == 1_050_000
    book.close()

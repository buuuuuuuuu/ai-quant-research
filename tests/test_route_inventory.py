from __future__ import annotations

from pathlib import Path

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.config import Settings

EXPECTED_CORE_ROUTES: set[tuple[str, tuple[str, ...]]] = {
    ("/", ("GET",)),
    ("/api", ("GET",)),
    ("/api/v1/backtest-runs", ("GET",)),
    ("/api/v1/backtest-runs/{run_id}", ("GET",)),
    ("/api/v1/backtest-runs/{run_id}/downloads/{filename}", ("GET",)),
    ("/api/v1/backtests", ("GET",)),
    ("/api/v1/backtests", ("POST",)),
    ("/api/v1/backtests/{task_id}", ("GET",)),
    ("/api/v1/copilot/conversations", ("GET",)),
    ("/api/v1/copilot/conversations", ("POST",)),
    ("/api/v1/copilot/conversations/{conversation_id}", ("GET",)),
    ("/api/v1/copilot/conversations/{conversation_id}/messages", ("POST",)),
    ("/api/v1/copilot/plans/{plan_id}", ("GET",)),
    ("/api/v1/copilot/plans/{plan_id}/confirm", ("POST",)),
    ("/api/v1/copilot/plans/{plan_id}/execute", ("POST",)),
    ("/api/v1/copilot/plans/{plan_id}/preflight", ("POST",)),
    ("/api/v1/copilot/tools", ("GET",)),
    ("/api/v1/daily-signal-runs/{run_id}", ("GET",)),
    ("/api/v1/daily-signal-runs/{run_id}/downloads/{filename}", ("GET",)),
    ("/api/v1/daily-signal-runs/{run_id}/executed-orders", ("GET",)),
    ("/api/v1/daily-signal-runs/{run_id}/price-signals", ("GET",)),
    ("/api/v1/daily-signal-runs/{run_id}/price-signals/day", ("GET",)),
    ("/api/v1/daily-signal-strategies", ("GET",)),
    ("/api/v1/daily-signal-strategies", ("POST",)),
    ("/api/v1/daily-signal-strategies/{task_id}", ("GET",)),
    ("/api/v1/daily-signal-strategies/{task_id}/cancel", ("POST",)),
    ("/api/v1/data/announcements/{announcement_id}", ("GET",)),
    ("/api/v1/data/benchmarks", ("GET",)),
    ("/api/v1/data/benchmarks/{symbol}/prices", ("GET",)),
    ("/api/v1/data/datasets", ("GET",)),
    ("/api/v1/data/financial-reports/{report_id}", ("GET",)),
    ("/api/v1/data/lineage/{dataset}/{record_id}", ("GET",)),
    ("/api/v1/data/overview", ("GET",)),
    ("/api/v1/data/securities", ("GET",)),
    ("/api/v1/data/securities/{symbol}", ("GET",)),
    ("/api/v1/data/securities/{symbol}/announcements", ("GET",)),
    ("/api/v1/data/securities/{symbol}/financial-metrics", ("GET",)),
    ("/api/v1/data/securities/{symbol}/financial-reports", ("GET",)),
    ("/api/v1/data/securities/{symbol}/prices", ("GET",)),
    ("/api/v1/document-events", ("GET",)),
    ("/api/v1/document-events/{event_id}", ("GET",)),
    ("/api/v1/document-events/{event_id}/event-study", ("POST",)),
    ("/api/v1/document-events/{event_id}/review", ("POST",)),
    ("/api/v1/documents/announcements/{announcement_id}", ("GET",)),
    ("/api/v1/documents/announcements/{announcement_id}/ingest", ("POST",)),
    ("/api/v1/documents/compare", ("POST",)),
    ("/api/v1/documents/questions", ("POST",)),
    ("/api/v1/documents/questions/{question_id}", ("GET",)),
    ("/api/v1/documents/securities/{symbol}", ("GET",)),
    ("/api/v1/documents/{document_id}", ("GET",)),
    ("/api/v1/documents/{document_id}/events", ("GET",)),
    ("/api/v1/documents/{document_id}/events/extract", ("POST",)),
    ("/api/v1/documents/{document_id}/file", ("GET",)),
    ("/api/v1/documents/{document_id}/pages/{page_number}", ("GET",)),
    ("/api/v1/documents/{document_id}/search", ("GET",)),
    ("/api/v1/factor-lab", ("GET",)),
    ("/api/v1/factor-lab", ("POST",)),
    ("/api/v1/factor-lab-runs", ("GET",)),
    ("/api/v1/factor-lab-runs/{run_id}", ("GET",)),
    ("/api/v1/factor-lab-runs/{run_id}/downloads/{filename}", ("GET",)),
    ("/api/v1/factor-lab/{task_id}", ("GET",)),
    ("/api/v1/ops/alerts", ("GET",)),
    ("/api/v1/ops/alerts/check", ("POST",)),
    ("/api/v1/ops/alerts/{alert_id}/acknowledge", ("POST",)),
    ("/api/v1/ops/audit", ("GET",)),
    ("/api/v1/ops/backup", ("POST",)),
    ("/api/v1/ops/backups", ("GET",)),
    ("/api/v1/ops/backups/prune", ("POST",)),
    ("/api/v1/ops/backups/{backup_id}/restore", ("POST",)),
    ("/api/v1/ops/backups/{backup_id}/verify", ("GET",)),
    ("/api/v1/ops/quality", ("GET",)),
    ("/api/v1/ops/status", ("GET",)),
    ("/api/v1/ops/sync", ("POST",)),
    ("/api/v1/ops/tasks", ("GET",)),
    ("/api/v1/ops/tasks/{task_id}", ("GET",)),
    ("/api/v1/research/batch-interim-report-event-study", ("POST",)),
    ("/api/v1/research/interim-report-event-study", ("POST",)),
    ("/api/v1/screens/fields", ("GET",)),
    ("/api/v1/screens/preflight", ("POST",)),
    ("/api/v1/screens/runs", ("GET",)),
    ("/api/v1/screens/runs", ("POST",)),
    ("/api/v1/screens/runs/{run_id}", ("GET",)),
    ("/api/v1/screens/runs/{run_id}/results.csv", ("GET",)),
    ("/api/v1/screens/runs/{run_id}/watchlists", ("POST",)),
    ("/api/v1/stock-pools", ("GET",)),
    ("/api/v1/stock-pools", ("POST",)),
    ("/api/v1/stock-pools/securities/refresh", ("POST",)),
    ("/api/v1/stock-pools/securities/search", ("GET",)),
    ("/api/v1/stock-pools/{pool_id}", ("DELETE",)),
    ("/api/v1/stock-pools/{pool_id}", ("GET",)),
    ("/api/v1/stock-pools/{pool_id}", ("PATCH",)),
    ("/api/v1/stock-pools/{pool_id}/duplicate", ("POST",)),
    ("/api/v1/stock-pools/{pool_id}/members", ("POST",)),
    ("/api/v1/stock-pools/{pool_id}/members/remove", ("POST",)),
    ("/api/v1/stock-pools/{pool_id}/members/{security_id}", ("DELETE",)),
    ("/api/v1/stock-pools/{pool_id}/members/{security_id}", ("PATCH",)),
    ("/api/v1/stock-pools/{pool_id}/revisions", ("GET",)),
    ("/api/v1/stock-pools/{pool_id}/set-default", ("POST",)),
    ("/api/v1/stock-pools/{pool_id}/sync-missing", ("POST",)),
    ("/api/v1/universe/build", ("GET",)),
    ("/api/v1/universe/overview", ("GET",)),
    ("/api/v1/watchlists", ("GET",)),
    ("/backtests/screen", ("GET",)),
    ("/data", ("GET",)),
    ("/data/pools", ("GET",)),
    ("/health", ("GET",)),
    ("/login", ("GET",)),
    ("/login", ("POST",)),
    ("/logout", ("POST",)),
    ("/reports/backtests/{run_id}", ("GET",)),
    ("/reports/daily-signals/{run_id}", ("GET",)),
    ("/reports/factor-lab/{run_id}", ("GET",)),
    ("/research", ("GET",)),
    ("/research/copilot", ("GET",)),
    ("/system", ("GET",)),
}

EXPECTED_APP_STATE_ATTRS = (
    "database",
    "task_dispatcher",
    "national_team",
    "backtest_tasks",
    "backtest_runs",
    "factor_lab_tasks",
    "factor_lab_runs",
    "daily_signal_tasks",
    "daily_signal_runs",
    "operation_tasks",
    "task_repository",
    "backup_service",
    "sync_service",
    "audit_repository",
    "alert_repository",
    "platform_monitor",
    "universe_repository",
    "copilot_repository",
    "copilot_service",
    "copilot_tasks",
    "data_explorer",
    "screener",
    "document_service",
    "document_tasks",
    "document_event_service",
    "document_event_tasks",
    "stock_pools",
    "index_fund_tasks",
    "managed_stock_tasks",
    "research_data_tasks",
    "stock_pool_sync_tasks",
    "security_master_tasks",
)


def _collect_routes(routes) -> set[tuple[str, tuple[str, ...]]]:
    collected: set[tuple[str, tuple[str, ...]]] = set()
    for route in routes:
        if hasattr(route, "original_router") and hasattr(route.original_router, "routes"):
            collected.update(_collect_routes(route.original_router.routes))
        elif hasattr(route, "routes") and route.routes:
            collected.update(_collect_routes(route.routes))
        elif hasattr(route, "path") and hasattr(route, "methods") and route.methods:
            methods = tuple(sorted(route.methods - {"HEAD", "OPTIONS"}))
            if methods:
                collected.add((route.path, methods))
    return collected


def test_modularized_app_preserves_all_routes_and_state(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            artifact_dir=tmp_path / "artifacts",
            cache_dir=tmp_path / "cache",
            duckdb_path=tmp_path / "data" / "catalog.duckdb",
        )
    )
    actual_routes = _collect_routes(app.routes)
    missing = EXPECTED_CORE_ROUTES - actual_routes
    assert not missing, f"missing routes after modularization: {sorted(missing)}"
    for attr in EXPECTED_APP_STATE_ATTRS:
        assert hasattr(app.state, attr), f"missing app.state.{attr}"

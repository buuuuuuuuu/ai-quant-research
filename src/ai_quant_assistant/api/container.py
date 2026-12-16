from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.responses import FileResponse, Response
from fastapi.templating import Jinja2Templates

from ai_quant_assistant.ai.copilot import CopilotService, CopilotTaskManager
from ai_quant_assistant.ai.planner import create_planner
from ai_quant_assistant.ai.preflight import CoveragePreflight
from ai_quant_assistant.ai.repository import CopilotRepository
from ai_quant_assistant.api.auth import WebAuthenticator
from ai_quant_assistant.api.backtest_tasks import BacktestTaskManager
from ai_quant_assistant.api.managed_stock_tasks import ManagedStockTaskManager
from ai_quant_assistant.api.national_team_routes import NationalTeamTaskManager
from ai_quant_assistant.api.operations_tasks import OperationsTaskManager
from ai_quant_assistant.api.run_repository import (
    BacktestRunRepository,
    DailySignalRunRepository,
    FactorLabRunRepository,
)
from ai_quant_assistant.api.schemas import DailySignalStrategyRequest
from ai_quant_assistant.api.security_master_tasks import SecurityMasterTaskManager
from ai_quant_assistant.api.stock_pool_tasks import StockPoolSyncTaskManager
from ai_quant_assistant.api.task_dispatcher import UnifiedTaskDispatcher
from ai_quant_assistant.config import Settings
from ai_quant_assistant.documents import (
    DocumentEventService,
    DocumentEventTaskManager,
    DocumentIntelligenceService,
    DocumentTaskManager,
)
from ai_quant_assistant.providers.base import MarketDataProvider
from ai_quant_assistant.reports.chart_assets import upgrade_saved_report
from ai_quant_assistant.research.daily_signal import DailySignalStrategyService
from ai_quant_assistant.research.dashboard_brief import ResearchDashboardBrief
from ai_quant_assistant.research.factor_backtest import FactorBacktestService
from ai_quant_assistant.research.factor_lab import FactorLabService
from ai_quant_assistant.research.screener import PointInTimeScreener
from ai_quant_assistant.research.stock_workbench import StockResearchWorkbench
from ai_quant_assistant.storage.data_explorer import DataExplorer
from ai_quant_assistant.storage.database import LocalDatabase
from ai_quant_assistant.storage.index_fund_sync import IndexFundSync
from ai_quant_assistant.storage.layout import DataLayout
from ai_quant_assistant.storage.managed_stocks import ManagedStockService
from ai_quant_assistant.storage.monitoring import (
    OperationAlertRepository,
    OperationAuditRepository,
    PlatformMonitor,
)
from ai_quant_assistant.storage.national_team import NationalTeamService
from ai_quant_assistant.storage.operations import (
    DatabaseBackupService,
    ExclusiveOperationLock,
    IncrementalSyncService,
    OperationsDashboard,
)
from ai_quant_assistant.storage.research_data_plans import ResearchDataPlans
from ai_quant_assistant.storage.security_master_refresh import SecurityMasterRefreshService
from ai_quant_assistant.storage.stock_pools import StockPoolService
from ai_quant_assistant.storage.task_repository import OperationTaskRepository
from ai_quant_assistant.storage.universe import UniverseRepository

ProviderFactory = Callable[[str, Settings], MarketDataProvider]


def compute_asset_version(web_root: Path) -> str:
    return hashlib.sha256(
        b"".join(
            path.name.encode() + b"\0" + path.read_bytes() + b"\0"
            for path in sorted((web_root / "static").iterdir())
            if path.suffix in {".css", ".js"}
        )
    ).hexdigest()[:16]


def report_response(path: Path, filename: str | None = None) -> Response:
    upgraded = upgrade_saved_report(path)
    if upgraded is None:
        return FileResponse(path, media_type="text/html", filename=filename)
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'} if filename else {}
    return Response(upgraded, media_type="text/html", headers=headers)


@dataclass
class AppContainer:
    settings: Settings
    provider_factory: ProviderFactory
    database: LocalDatabase
    authenticator: WebAuthenticator
    task_repository: OperationTaskRepository
    operation_lock: ExclusiveOperationLock
    audit_repository: OperationAuditRepository
    alert_repository: OperationAlertRepository
    platform_monitor: PlatformMonitor
    backup_service: DatabaseBackupService
    sync_service: IncrementalSyncService
    stock_pools: StockPoolService
    research_dashboard: ResearchDashboardBrief
    stock_workbench: StockResearchWorkbench
    managed_stock_tasks: ManagedStockTaskManager
    research_data_tasks: ManagedStockTaskManager
    national_team_service: NationalTeamService
    national_team_tasks: NationalTeamTaskManager
    index_fund_tasks: ManagedStockTaskManager
    security_master_tasks: SecurityMasterTaskManager
    stock_pool_sync_tasks: StockPoolSyncTaskManager
    operation_manager: OperationsTaskManager
    dashboard: OperationsDashboard
    backtest_runs: BacktestRunRepository
    backtest_tasks: BacktestTaskManager
    factor_lab_runs: FactorLabRunRepository
    factor_lab_tasks: BacktestTaskManager
    daily_signal_runs: DailySignalRunRepository
    daily_signal_tasks: BacktestTaskManager
    copilot_repository: CopilotRepository
    data_explorer: DataExplorer
    screener: PointInTimeScreener
    document_service: DocumentIntelligenceService
    document_tasks: DocumentTaskManager
    document_event_service: DocumentEventService
    document_event_tasks: DocumentEventTaskManager
    copilot_service: CopilotService
    copilot_tasks: CopilotTaskManager
    universe_repository: UniverseRepository
    task_dispatcher: UnifiedTaskDispatcher
    web_root: Path
    templates: Jinja2Templates
    asset_version: str

    def provider(self, source: str) -> MarketDataProvider:
        return self.provider_factory(source, self.settings)

    def resolve_stock_selection(self, request: Any) -> tuple[list[str], dict[str, Any]]:
        requested = getattr(request, "symbols", None)
        pool_id = getattr(request, "stock_pool_id", None)
        revision = getattr(request, "stock_pool_revision", None)
        adjustment = getattr(request, "scope_adjustment", None)
        if requested is not None:
            symbols = list(dict.fromkeys(str(item).strip() for item in requested))
            if adjustment is not None:
                if not isinstance(request, DailySignalStrategyRequest):
                    raise ValueError("范围调整仅适用于日线信号策略")
                excluded = adjustment.get("excluded")
                if not isinstance(excluded, list) or not excluded or len(excluded) > 500:
                    raise ValueError("请明确列出本次排除的股票及原因")
                codes = [item.get("symbol") for item in excluded if isinstance(item, dict)]
                if (
                    len(codes) != len(excluded)
                    or any(not isinstance(code, str) for code in codes)
                    or len(set(codes)) != len(codes)
                    or any(
                        not isinstance(item.get("reason"), str)
                        or not item["reason"].strip()
                        or len(item["reason"]) > 200
                        for item in excluded
                    )
                ):
                    raise ValueError("排除记录的股票或原因不完整")
                origin_id = adjustment.get("pool_id")
                origin_revision = adjustment.get("pool_revision")
                if origin_id is not None:
                    if not isinstance(origin_revision, int) or origin_revision < 1:
                        raise ValueError("原股票池 revision 未记录")
                    original = self.stock_pools.resolve(origin_id, revision=origin_revision)[
                        "resolved_symbols"
                    ]
                else:
                    original = adjustment.get("source_symbols")
                    if not isinstance(original, list) or len(original) > 500:
                        raise ValueError("原明确股票范围未记录")
                if (
                    any(
                        not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code)
                        for code in original
                    )
                    or len(set(original)) != len(original)
                ):
                    raise ValueError("原股票范围无效")
                if set(codes) - set(original) or symbols != [
                    code for code in original if code not in codes
                ]:
                    raise ValueError("调整后的冻结范围与原范围及排除股票不一致")
            canonical = json.dumps(symbols, ensure_ascii=False, separators=(",", ":"))
            return symbols, {
                "pool_id": None,
                "pool_revision": None,
                "resolved_symbols": symbols,
                "symbols_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
                "resolved_at": datetime.now(UTC).isoformat(),
                "source_type": "explicit",
                "as_of": None,
                "history_verified": False,
                "warning": (
                    "显式或手工股票列表不代表历史时点真实成分，历史研究可能存在幸存者偏差。"
                ),
            }
        context = self.stock_pools.resolve(pool_id, revision=revision)
        return list(context["resolved_symbols"]), context

    def start(self) -> None:
        self.task_dispatcher.start()

    def shutdown(self) -> None:
        self.task_dispatcher.shutdown()
        self.managed_stock_tasks.shutdown()
        self.research_data_tasks.shutdown()
        self.index_fund_tasks.shutdown()
        self.national_team_tasks.shutdown()
        self.backtest_tasks.shutdown()
        self.factor_lab_tasks.shutdown()
        self.daily_signal_tasks.shutdown()
        self.copilot_tasks.shutdown()
        self.operation_manager.shutdown()
        self.document_tasks.shutdown()
        self.document_event_tasks.shutdown()
        self.stock_pool_sync_tasks.shutdown()
        self.security_master_tasks.shutdown()

    def bind_state(self, app: FastAPI) -> None:
        app.state.database = self.database
        app.state.task_dispatcher = self.task_dispatcher
        app.state.national_team = self.national_team_service
        app.state.backtest_tasks = self.backtest_tasks
        app.state.backtest_runs = self.backtest_runs
        app.state.factor_lab_tasks = self.factor_lab_tasks
        app.state.factor_lab_runs = self.factor_lab_runs
        app.state.daily_signal_tasks = self.daily_signal_tasks
        app.state.daily_signal_runs = self.daily_signal_runs
        app.state.operation_tasks = self.operation_manager
        app.state.task_repository = self.task_repository
        app.state.backup_service = self.backup_service
        app.state.sync_service = self.sync_service
        app.state.audit_repository = self.audit_repository
        app.state.alert_repository = self.alert_repository
        app.state.platform_monitor = self.platform_monitor
        app.state.universe_repository = self.universe_repository
        app.state.copilot_repository = self.copilot_repository
        app.state.copilot_service = self.copilot_service
        app.state.copilot_tasks = self.copilot_tasks
        app.state.data_explorer = self.data_explorer
        app.state.screener = self.screener
        app.state.document_service = self.document_service
        app.state.document_tasks = self.document_tasks
        app.state.document_event_service = self.document_event_service
        app.state.document_event_tasks = self.document_event_tasks
        app.state.stock_pools = self.stock_pools
        app.state.index_fund_tasks = self.index_fund_tasks
        app.state.managed_stock_tasks = self.managed_stock_tasks
        app.state.research_data_tasks = self.research_data_tasks
        app.state.stock_pool_sync_tasks = self.stock_pool_sync_tasks
        app.state.security_master_tasks = self.security_master_tasks


def build_container(
    settings: Settings,
    *,
    provider_factory: ProviderFactory,
) -> AppContainer:
    database = LocalDatabase(
        path=settings.duckdb_path,
        layout=DataLayout.from_root(settings.data_dir),
    )
    authenticator = WebAuthenticator(settings)
    task_repository = OperationTaskRepository(database)
    if database.path.is_file():
        task_repository.recover_interrupted()
    operation_lock = ExclusiveOperationLock(settings.data_dir / ".operations.lock")
    audit_repository = OperationAuditRepository(database)
    alert_repository = OperationAlertRepository(database)
    monitor = PlatformMonitor(database, settings, alert_repository, audit_repository)
    backup_service = DatabaseBackupService(
        database=database,
        backup_dir=settings.resolved_backup_dir,
        tasks=task_repository,
        operation_lock=operation_lock,
        audit=audit_repository,
        retention_days=settings.backup_retention_days,
        minimum_count=settings.backup_minimum_count,
    )
    sync_service = IncrementalSyncService(
        database=database,
        settings=settings,
        provider=provider_factory("akshare", settings),
        tasks=task_repository,
        operation_lock=operation_lock,
        audit=audit_repository,
    )
    stock_pools = StockPoolService(database)
    research_dashboard = ResearchDashboardBrief(database)
    stock_workbench = StockResearchWorkbench(database)
    managed_stock_tasks = ManagedStockTaskManager(
        ManagedStockService(database, settings),
        datasets=("managed_stock", "managed_stock_gap_verification"),
        worker_name="managed-stock",
    )
    research_data_tasks = ManagedStockTaskManager(
        ResearchDataPlans(database, settings),
        datasets=(ResearchDataPlans.dataset,),
        worker_name="research-data",
    )
    national_team_service = NationalTeamService(database)
    national_team_tasks = NationalTeamTaskManager(
        national_team_service,
        datasets=(national_team_service.dataset,),
        worker_name="national-team",
    )
    index_fund_tasks = ManagedStockTaskManager(
        IndexFundSync(database),
        datasets=(IndexFundSync.dataset,),
        worker_name="index-fund",
    )
    security_master_tasks = SecurityMasterTaskManager(
        SecurityMasterRefreshService.from_settings(
            database, settings, task_repository, operation_lock
        )
    )
    stock_pool_sync_tasks = StockPoolSyncTaskManager(
        pools=stock_pools,
        repository=task_repository,
        sync_service=sync_service,
        audit=audit_repository,
    )
    operation_manager = OperationsTaskManager(
        repository=task_repository,
        sync_service=sync_service,
        backup_service=backup_service,
    )
    dashboard = OperationsDashboard(
        database,
        task_repository,
        backup_service,
        alert_repository,
        audit_repository,
        monitor,
    )
    backtest_runs = BacktestRunRepository(settings.artifact_dir)
    backtest_tasks = BacktestTaskManager(
        FactorBacktestService(database=database, artifact_dir=settings.artifact_dir),
        task_repository,
        operation_lock,
    )
    factor_lab_runs = FactorLabRunRepository(settings.artifact_dir)
    factor_lab_tasks = BacktestTaskManager(
        FactorLabService(database=database, artifact_dir=settings.artifact_dir),
        task_repository,
        operation_lock,
        max_workers=1,
        task_type="factor_lab",
    )
    daily_signal_runs = DailySignalRunRepository(settings.artifact_dir)
    daily_signal_tasks = BacktestTaskManager(
        DailySignalStrategyService(database=database, artifact_dir=settings.artifact_dir),
        task_repository,
        operation_lock,
        max_workers=1,
        task_type="daily_signal",
    )
    copilot_repository = CopilotRepository(database)
    data_explorer = DataExplorer(database)
    screener = PointInTimeScreener(database)
    document_service = DocumentIntelligenceService(database, settings)
    document_tasks = DocumentTaskManager(document_service, task_repository)
    document_event_service = DocumentEventService(database)
    document_event_tasks = DocumentEventTaskManager(document_event_service, task_repository)
    copilot_service = CopilotService(
        repository=copilot_repository,
        planner=create_planner(settings),
        preflight=CoveragePreflight(database),
        stock_pools=stock_pools,
    )
    copilot_tasks = CopilotTaskManager(
        plans=copilot_repository,
        tasks=task_repository,
        factor_backtests=FactorBacktestService(
            database=database, artifact_dir=settings.artifact_dir
        ),
        factor_lab=FactorLabService(database=database, artifact_dir=settings.artifact_dir),
        universe=UniverseRepository(database),
        stock_pools=stock_pools,
        operation_lock=operation_lock,
        research_dashboard=research_dashboard,
    )
    universe_repository = UniverseRepository(database)

    unified_dispatcher = UnifiedTaskDispatcher(database)
    unified_dispatcher.register_dataset_manager(managed_stock_tasks)
    unified_dispatcher.register_dataset_manager(research_data_tasks)
    unified_dispatcher.register_dataset_manager(index_fund_tasks)
    unified_dispatcher.register_dataset_manager(national_team_tasks)
    unified_dispatcher.register_daily_signal_manager(daily_signal_tasks)
    unified_dispatcher.register_tick(
        "national-team",
        national_team_service.tick,
        interval_seconds=30.0,
    )

    web_root = Path(__file__).resolve().parents[1] / "web"
    templates = Jinja2Templates(directory=web_root / "templates")
    asset_version = compute_asset_version(web_root)

    return AppContainer(
        settings=settings,
        provider_factory=provider_factory,
        database=database,
        authenticator=authenticator,
        task_repository=task_repository,
        operation_lock=operation_lock,
        audit_repository=audit_repository,
        alert_repository=alert_repository,
        platform_monitor=monitor,
        backup_service=backup_service,
        sync_service=sync_service,
        stock_pools=stock_pools,
        research_dashboard=research_dashboard,
        stock_workbench=stock_workbench,
        managed_stock_tasks=managed_stock_tasks,
        research_data_tasks=research_data_tasks,
        national_team_service=national_team_service,
        national_team_tasks=national_team_tasks,
        index_fund_tasks=index_fund_tasks,
        security_master_tasks=security_master_tasks,
        stock_pool_sync_tasks=stock_pool_sync_tasks,
        operation_manager=operation_manager,
        dashboard=dashboard,
        backtest_runs=backtest_runs,
        backtest_tasks=backtest_tasks,
        factor_lab_runs=factor_lab_runs,
        factor_lab_tasks=factor_lab_tasks,
        daily_signal_runs=daily_signal_runs,
        daily_signal_tasks=daily_signal_tasks,
        copilot_repository=copilot_repository,
        data_explorer=data_explorer,
        screener=screener,
        document_service=document_service,
        document_tasks=document_tasks,
        document_event_service=document_event_service,
        document_event_tasks=document_event_tasks,
        copilot_service=copilot_service,
        copilot_tasks=copilot_tasks,
        universe_repository=universe_repository,
        task_dispatcher=unified_dispatcher,
        web_root=web_root,
        templates=templates,
        asset_version=asset_version,
    )

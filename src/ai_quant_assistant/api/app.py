from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from ai_quant_assistant import __version__
from ai_quant_assistant.api.auth import SESSION_COOKIE
from ai_quant_assistant.api.auth_pages_routes import auth_pages_router
from ai_quant_assistant.api.container import build_container
from ai_quant_assistant.api.copilot_routes import copilot_router
from ai_quant_assistant.api.data_explorer_routes import data_explorer_router
from ai_quant_assistant.api.document_routes import document_router
from ai_quant_assistant.api.gold_routes import gold_router
from ai_quant_assistant.api.index_fund_routes import index_fund_router
from ai_quant_assistant.api.managed_stock_routes import managed_stock_router
from ai_quant_assistant.api.market_heat_routes import heat_router
from ai_quant_assistant.api.national_team_routes import national_team_router
from ai_quant_assistant.api.ops_routes import ops_router
from ai_quant_assistant.api.research_dashboard_routes import research_dashboard_router
from ai_quant_assistant.api.research_data_routes import research_data_router
from ai_quant_assistant.api.research_run_routes import research_run_router
from ai_quant_assistant.api.run_center_routes import run_center_router
from ai_quant_assistant.api.screener_routes import screener_router
from ai_quant_assistant.api.stock_pool_routes import stock_pool_router
from ai_quant_assistant.api.stock_research_routes import stock_research_router
from ai_quant_assistant.api.terminal import terminal_router
from ai_quant_assistant.config import Settings
from ai_quant_assistant.providers.akshare_provider import AkShareProvider
from ai_quant_assistant.providers.base import MarketDataProvider
from ai_quant_assistant.providers.fixture_provider import FixtureProvider
from ai_quant_assistant.providers.local_provider import LocalFirstProvider
from ai_quant_assistant.storage.database import LocalDatabase
from ai_quant_assistant.storage.layout import DataLayout


def _provider(source: str, settings: Settings) -> MarketDataProvider:
    if source == "fixture":
        return FixtureProvider()
    if source in {"akshare", "local"}:
        fallback = AkShareProvider(
            cache_dir=settings.cache_dir,
            retries=settings.akshare_retries,
            timeout_seconds=settings.akshare_timeout_seconds,
        )
        if source == "local":
            return LocalFirstProvider(
                database=LocalDatabase(
                    path=settings.duckdb_path,
                    layout=DataLayout.from_root(settings.data_dir),
                ),
                fallback=fallback,
            )
        return fallback
    raise ValueError(f"unsupported source: {source}")


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved_settings = settings or Settings.from_env()
    resolved_settings.ensure_directories()
    logging.basicConfig(level=resolved_settings.log_level)

    container = build_container(resolved_settings, provider_factory=_provider)
    authenticator = container.authenticator
    actor = resolved_settings.web_username

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        container.start()
        yield
        container.shutdown()

    app = FastAPI(
        title="AI 量化研究助手 API",
        version=__version__,
        description="A 股本地数据、事件研究与 Point-in-Time 财务因子回测。",
        lifespan=lifespan,
    )
    container.bind_state(app)

    @app.middleware("http")
    async def require_authenticated_session(request: Request, call_next):
        path = request.url.path
        if (
            not authenticator.enabled
            or path == "/health"
            or path == "/login"
            or path.startswith("/assets/")
            or authenticator.valid_session(request.cookies.get(SESSION_COOKIE))
        ):
            return await call_next(request)
        if path.startswith("/api") or path == "/openapi.json":
            return JSONResponse({"detail": "authentication required"}, status_code=401)
        next_url = path + ("?" + request.url.query if request.url.query else "")
        return RedirectResponse(f"/login?next={quote(next_url, safe='/')}", status_code=303)

    app.include_router(
        research_data_router(
            container.research_data_tasks,
            actor,
            container.copilot_repository,
            gap_verification_manager=container.managed_stock_tasks,
        )
    )
    app.include_router(managed_stock_router(container.managed_stock_tasks, actor))
    app.include_router(
        terminal_router(
            container.database,
            resolved_settings.cache_dir,
            container.backtest_runs,
            container.daily_signal_runs,
        )
    )
    app.include_router(
        heat_router(
            resolved_settings.cache_dir,
            container.templates,
            container.asset_version,
            actor,
        )
    )
    app.include_router(
        gold_router(
            resolved_settings.cache_dir,
            container.templates,
            container.asset_version,
            actor,
        )
    )
    app.include_router(
        national_team_router(
            container.national_team_service,
            container.national_team_tasks,
            container.templates,
            container.asset_version,
            actor,
        )
    )
    app.include_router(
        index_fund_router(
            container.database,
            container.templates,
            container.asset_version,
            actor,
            container.index_fund_tasks,
        )
    )
    app.include_router(
        stock_research_router(
            container.stock_workbench,
            container.templates,
            container.asset_version,
            actor,
        )
    )
    app.include_router(
        research_dashboard_router(
            container.research_dashboard,
            container.templates,
            container.asset_version,
            actor,
        )
    )
    app.include_router(
        run_center_router(
            container.database,
            container.templates,
            container.asset_version,
            actor,
            resolved_settings.artifact_dir,
        )
    )
    for extracted in (
        auth_pages_router(container),
        data_explorer_router(container),
        document_router(container),
        copilot_router(container),
        screener_router(container),
        stock_pool_router(container),
        ops_router(container),
        research_run_router(container),
    ):
        # Preserve top-level APIRoute entries on app.routes for introspection compatibility.
        app.router.routes.extend(extracted.routes)

    app.mount("/assets", StaticFiles(directory=container.web_root / "static"), name="assets")
    return app

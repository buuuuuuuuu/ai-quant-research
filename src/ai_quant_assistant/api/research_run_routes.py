from __future__ import annotations

import logging
from dataclasses import replace
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, Response

from ai_quant_assistant.ai.tool_registry import require_allowed_tool
from ai_quant_assistant.api.container import AppContainer, report_response
from ai_quant_assistant.api.schemas import (
    BatchInterimReportEventStudyRequest,
    BatchResearchRunResponse,
    DailySignalStrategyRequest,
    FactorBacktestRequest,
    FactorLabRequest,
    InterimReportEventStudyRequest,
    ResearchRunResponse,
)
from ai_quant_assistant.errors import QuantResearchError
from ai_quant_assistant.research.batch_service import BatchInterimReportResearchService
from ai_quant_assistant.research.service import InterimReportResearchService


def research_run_router(container: AppContainer) -> APIRouter:
    router = APIRouter()
    database = container.database
    settings = container.settings
    actor = settings.web_username
    audit_repository = container.audit_repository
    task_manager = container.backtest_tasks
    run_repository = container.backtest_runs
    factor_lab_manager = container.factor_lab_tasks
    factor_lab_repository = container.factor_lab_runs
    daily_signal_manager = container.daily_signal_tasks
    daily_signal_repository = container.daily_signal_runs
    research_data_tasks = container.research_data_tasks

    def _with_daily_signal_names(payload: dict[str, Any]) -> dict[str, Any]:
        saved = payload.get("display_metadata") or {}
        if isinstance(saved.get("symbol_names"), dict):
            return payload
        symbols = [str(value) for value in payload.get("spec", {}).get("symbols", [])]
        if not symbols or len(symbols) > 500 or not database.path.is_file():
            payload["display_metadata"] = {
                "symbol_names": {},
                "name_source": "historical_unrecorded",
            }
            return payload
        with database.connect(read_only=True) as connection:
            rows = connection.execute(
                "SELECT symbol, name FROM security_master WHERE symbol IN ("
                + ",".join("?" for _ in symbols)
                + ")",
                symbols,
            ).fetchall()
        payload["display_metadata"] = {
            "symbol_names": {str(symbol): str(name) for symbol, name in rows if name},
            "name_source": "current_catalog_not_historical",
        }
        return payload

    @router.post("/api/v1/backtests", status_code=202)
    def create_backtest(request: FactorBacktestRequest) -> dict[str, Any]:
        try:
            symbols, context = container.resolve_stock_selection(request)
            task = task_manager.submit(
                request.to_spec(resolved_symbols=symbols, stock_pool=context)
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="stock pool not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        audit_repository.record(
            "backtest_requested",
            actor=actor,
            object_type="operation_task",
            object_id=task["task_id"],
            details={"factor": request.factor, "symbol_count": len(symbols)},
        )
        return task

    @router.get("/api/v1/backtests")
    def list_backtest_tasks() -> list[dict[str, Any]]:
        return task_manager.list()

    @router.get("/api/v1/backtests/{task_id}")
    def get_backtest_task(task_id: str) -> dict[str, Any]:
        try:
            return task_manager.get(task_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="backtest task not found") from exc

    @router.get("/api/v1/backtest-runs")
    def list_backtest_runs() -> list[dict[str, Any]]:
        return run_repository.list()

    @router.get("/api/v1/backtest-runs/{run_id}")
    def get_backtest_run(run_id: str) -> dict[str, Any]:
        try:
            return run_repository.detail(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="backtest run not found") from exc

    @router.get("/api/v1/backtest-runs/{run_id}/downloads/{filename}")
    def download_backtest_file(run_id: str, filename: str) -> Response:
        try:
            path, media_type = run_repository.file(run_id, filename)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="backtest artifact not found") from exc
        if filename == "report.html":
            return report_response(path, f"{run_id}-{filename}")
        return FileResponse(path, media_type=media_type, filename=f"{run_id}-{filename}")

    @router.get("/reports/backtests/{run_id}", include_in_schema=False)
    def backtest_report(run_id: str) -> Response:
        try:
            path, _ = run_repository.file(run_id, "report.html")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="backtest report not found") from exc
        return report_response(path)

    @router.post("/api/v1/factor-lab", status_code=202)
    def create_factor_lab(request: FactorLabRequest) -> dict[str, Any]:
        try:
            symbols, context = container.resolve_stock_selection(request)
            task = factor_lab_manager.submit(
                request.to_spec(resolved_symbols=symbols, stock_pool=context)
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="stock pool not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        audit_repository.record(
            "factor_lab_requested",
            actor=actor,
            object_type="operation_task",
            object_id=task["task_id"],
            details={"factor_count": len(request.factors), "symbol_count": len(symbols)},
        )
        return task

    @router.get("/api/v1/factor-lab")
    def list_factor_lab_tasks() -> list[dict[str, Any]]:
        return factor_lab_manager.list()

    @router.get("/api/v1/factor-lab/{task_id}")
    def get_factor_lab_task(task_id: str) -> dict[str, Any]:
        try:
            return factor_lab_manager.get(task_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="factor lab task not found") from exc

    @router.get("/api/v1/factor-lab-runs")
    def list_factor_lab_runs() -> list[dict[str, Any]]:
        return factor_lab_repository.list()

    @router.get("/api/v1/factor-lab-runs/{run_id}")
    def get_factor_lab_run(run_id: str) -> dict[str, Any]:
        try:
            return factor_lab_repository.detail(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="factor lab run not found") from exc

    @router.get("/api/v1/factor-lab-runs/{run_id}/downloads/{filename}")
    def download_factor_lab_file(run_id: str, filename: str) -> FileResponse:
        try:
            path, media_type = factor_lab_repository.file(run_id, filename)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="factor lab artifact not found") from exc
        return FileResponse(path, media_type=media_type, filename=f"{run_id}-{filename}")

    @router.get("/reports/factor-lab/{run_id}", include_in_schema=False)
    def factor_lab_report(run_id: str) -> FileResponse:
        try:
            path, _ = factor_lab_repository.file(run_id, "report.html")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="factor lab report not found") from exc
        return FileResponse(path, media_type="text/html")

    @router.post("/api/v1/daily-signal-strategies", status_code=202)
    def create_daily_signal_strategy(request: DailySignalStrategyRequest) -> dict[str, Any]:
        try:
            symbols, context = container.resolve_stock_selection(request)
            spec = request.to_spec(resolved_symbols=symbols, stock_pool=context)
            try:
                report = research_data_tasks.service.readiness.run(
                    "daily_signal", request.model_dump(mode="json")
                )
                snapshot = {
                    "checked_at": report.get("checked_at"),
                    "technical_warmup_start": report.get("technical_warmup_start"),
                    "ready": report.get("ready"),
                    "complete": report.get("complete"),
                    "blocker_count": len(report.get("blockers") or []),
                    "affected_symbols": report.get("affected_symbols"),
                    "benchmark": next(
                        (
                            item
                            for item in report.get("checks", [])
                            if item.get("dataset") == "benchmark_daily_bar"
                        ),
                        None,
                    ),
                    "gap_checks": [
                        {
                            "symbol": item.get("symbol"),
                            "adjustment": item.get("adjustment"),
                            "counts": item.get("gap_summary"),
                        }
                        for item in report.get("checks", [])
                        if item.get("dataset") == "daily_bar" and item.get("gap_summary")
                    ],
                }
            except (RuntimeError, ValueError, TypeError, KeyError) as exc:
                if request.scope_adjustment is not None:
                    raise ValueError(
                        "调整后的股票范围必须重新通过本地数据预检；当前无法完成检查"
                    ) from exc
                snapshot = None
            if request.scope_adjustment is not None and (
                snapshot is None or snapshot["ready"] is not True or snapshot["blocker_count"]
            ):
                raise ValueError("调整后的股票范围仍有数据预检阻断；请先处理问题并重新检查")
            task = daily_signal_manager.submit(replace(spec, preflight_snapshot=snapshot))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="stock pool not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        audit_repository.record(
            "daily_signal_strategy_requested",
            actor=actor,
            object_type="operation_task",
            object_id=task["task_id"],
            details={
                "candidate_factor_count": len(request.candidate_factors),
                "symbol_count": len(symbols),
            },
        )
        return task

    @router.get("/api/v1/daily-signal-strategies")
    def list_daily_signal_tasks() -> list[dict[str, Any]]:
        return daily_signal_manager.list()

    @router.get("/api/v1/daily-signal-strategies/{task_id}")
    def get_daily_signal_task(task_id: str) -> dict[str, Any]:
        try:
            return daily_signal_manager.get(task_id)
        except KeyError as exc:
            raise HTTPException(404, "daily signal task not found") from exc

    @router.post("/api/v1/daily-signal-strategies/{task_id}/cancel")
    def cancel_daily_signal_task(task_id: str) -> dict[str, Any]:
        try:
            task = daily_signal_manager.cancel(task_id)
        except KeyError as exc:
            raise HTTPException(404, "daily signal task not found") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        audit_repository.record(
            "daily_signal_strategy_cancelled",
            actor=actor,
            object_type="operation_task",
            object_id=task_id,
            details={"status": "cancelled"},
        )
        return task

    @router.get("/api/v1/daily-signal-runs/{run_id}")
    def get_daily_signal_run(run_id: str) -> dict[str, Any]:
        try:
            payload = daily_signal_repository.detail(run_id)
            return _with_daily_signal_names(payload)
        except KeyError as exc:
            raise HTTPException(404, "daily signal run not found") from exc

    @router.get("/api/v1/daily-signal-runs/{run_id}/executed-orders")
    def get_daily_signal_executed_orders(
        run_id: str,
        page: Annotated[int, Query(ge=1, le=100_000)] = 1,
        page_size: Annotated[int, Query(ge=1, le=100)] = 50,
        symbols: Annotated[str, Query(max_length=1400)] = "",
        side: Annotated[str, Query(pattern=r"^(|buy|sell)$")] = "",
        date_from: date | None = None,
        date_to: date | None = None,
        min_notional: float | None = None,
        max_notional: float | None = None,
        sort: Annotated[
            str, Query(pattern=r"^(execution_date|symbol|side|shares|notional|cost)$")
        ] = "execution_date",
        direction: Annotated[str, Query(pattern=r"^(asc|desc)$")] = "desc",
    ) -> dict[str, Any]:
        try:
            return daily_signal_repository.executed_orders(
                run_id,
                page=page,
                page_size=page_size,
                symbols=tuple(value for value in symbols.split(",") if value),
                side=side,
                date_from=date_from.isoformat() if date_from else "",
                date_to=date_to.isoformat() if date_to else "",
                min_notional=min_notional,
                max_notional=max_notional,
                sort=sort,
                direction=direction,
            )
        except KeyError as exc:
            raise HTTPException(404, "daily signal run not found") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get("/api/v1/daily-signal-runs/{run_id}/price-signals")
    def get_daily_signal_price_signals(
        run_id: str,
        symbol: Annotated[str, Query(pattern=r"^[0-9]{6}$")],
        limit: Annotated[int, Query(ge=100, le=2_000)] = 1_200,
        window: Annotated[str, Query(pattern=r"^(all|year)$")] = "all",
    ) -> dict[str, Any]:
        try:
            return daily_signal_repository.price_signals(
                run_id, symbol, limit=limit, window=window
            )
        except KeyError as exc:
            raise HTTPException(404, "price and signal artifact not found") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get("/api/v1/daily-signal-runs/{run_id}/price-signals/day")
    def get_daily_signal_price_signal_day(
        run_id: str,
        symbol: Annotated[str, Query(pattern=r"^[0-9]{6}$")],
        date_value: Annotated[date, Query(alias="date")],
    ) -> dict[str, Any]:
        try:
            return daily_signal_repository.price_signal_day(run_id, symbol, date_value)
        except KeyError as exc:
            raise HTTPException(404, "price and signal artifact not found") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.get("/api/v1/daily-signal-runs/{run_id}/downloads/{filename}")
    def download_daily_signal_file(run_id: str, filename: str) -> Response:
        try:
            path, media_type = daily_signal_repository.file(run_id, filename)
        except KeyError as exc:
            raise HTTPException(404, "daily signal artifact not found") from exc
        if filename == "report.html":
            return report_response(path, f"{run_id}-{filename}")
        return FileResponse(path, media_type=media_type, filename=f"{run_id}-{filename}")

    @router.get("/reports/daily-signals/{run_id}", include_in_schema=False)
    def daily_signal_report(run_id: str) -> Response:
        try:
            path, _ = daily_signal_repository.file(run_id, "report.html")
        except KeyError as exc:
            raise HTTPException(404, "daily signal report not found") from exc
        return report_response(path)

    @router.post(
        "/api/v1/research/interim-report-event-study",
        response_model=ResearchRunResponse,
    )
    def run_interim_report_event_study(
        request: InterimReportEventStudyRequest,
    ) -> dict[str, Any]:
        require_allowed_tool("run_interim_report_event_study")
        provider = container.provider(request.source)
        service = InterimReportResearchService(
            provider=provider,
            artifact_dir=settings.artifact_dir,
            duckdb_path=settings.duckdb_path,
            database=database,
        )
        try:
            return service.run(request.to_spec()).api_payload()
        except QuantResearchError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            logging.exception("research run failed")
            raise HTTPException(status_code=502, detail=f"research run failed: {exc}") from exc

    @router.post(
        "/api/v1/research/batch-interim-report-event-study",
        response_model=BatchResearchRunResponse,
    )
    def run_batch_interim_report_event_study(
        request: BatchInterimReportEventStudyRequest,
    ) -> dict[str, Any]:
        require_allowed_tool("run_batch_interim_report_event_study")
        local_database = database if request.source == "local" and database.path.is_file() else None
        service = BatchInterimReportResearchService(
            provider=container.provider(request.source),
            artifact_dir=settings.artifact_dir,
            database=local_database,
        )
        try:
            symbols, context = container.resolve_stock_selection(request)
            return service.run(
                request.to_spec(resolved_symbols=symbols, stock_pool=context)
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="stock pool not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except QuantResearchError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            logging.exception("batch research run failed")
            raise HTTPException(
                status_code=502, detail=f"batch research run failed: {exc}"
            ) from exc

    return router

from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from ai_quant_assistant.api.container import AppContainer
from ai_quant_assistant.api.schemas import PointInTimeScreenRequest, SaveWatchlistRequest


def screener_router(container: AppContainer) -> APIRouter:
    router = APIRouter()
    universe_repository = container.universe_repository
    screener = container.screener
    research_data_tasks = container.research_data_tasks
    audit_repository = container.audit_repository
    actor = container.settings.web_username

    @router.get("/api/v1/universe/overview")
    def universe_overview(as_of: str | None = None) -> dict[str, Any]:
        try:
            return universe_repository.overview(as_of or datetime.now().isoformat())
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/v1/universe/build")
    def build_universe(
        as_of: str,
        mode: str = "all_available",
        benchmark_symbol: str = "csi000300",
        symbols: str = "",
        limit: int | None = None,
        classification_system: str = "provider",
        require_verified_industry: bool = False,
    ) -> dict[str, Any]:
        try:
            parsed = tuple(
                item.strip() for item in symbols.replace(",", " ").split() if item.strip()
            )
            return universe_repository.build(
                as_of=as_of,
                mode=mode,
                symbols=parsed,
                benchmark_symbol=benchmark_symbol,
                limit=limit,
                classification_system=classification_system,
                require_history=require_verified_industry,
            )
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/v1/screens/fields")
    def screen_fields() -> dict[str, Any]:
        return screener.fields()

    @router.post("/api/v1/screens/preflight")
    def screen_preflight(request: PointInTimeScreenRequest) -> dict[str, Any]:
        try:
            symbols, context = container.resolve_stock_selection(request)
            result = screener.preflight(
                request.to_spec(resolved_symbols=symbols, stock_pool=context)
            )
            result["research_data"] = research_data_tasks.service.readiness.run(
                "screen", request.model_dump(mode="json")
            )
            return result
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="stock pool not found") from exc
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/v1/screens/runs", status_code=201)
    def create_screen_run(request: PointInTimeScreenRequest) -> dict[str, Any]:
        try:
            symbols, context = container.resolve_stock_selection(request)
            run = screener.run(request.to_spec(resolved_symbols=symbols, stock_pool=context))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="stock pool not found") from exc
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        audit_repository.record(
            "point_in_time_screen_succeeded",
            actor=actor,
            object_type="screen_run",
            object_id=run["run_id"],
            details={
                "as_of": request.as_of.isoformat(),
                "candidate_count": run["candidate_count"],
                "selected_count": run["selected_count"],
            },
        )
        return run

    @router.get("/api/v1/screens/runs")
    def list_screen_runs(limit: int = 20) -> list[dict[str, Any]]:
        return screener.list_runs(limit=limit)

    @router.get("/api/v1/screens/runs/{run_id}")
    def get_screen_run(run_id: str) -> dict[str, Any]:
        try:
            return screener.get_run(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="screen run not found") from exc

    @router.get("/api/v1/screens/runs/{run_id}/results.csv")
    def download_screen_results(run_id: str, selected_only: bool = False) -> Response:
        try:
            run = screener.get_run(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="screen run not found") from exc
        conditions = [item["field"] for item in run["spec"]["conditions"]]
        stream = io.StringIO()
        columns = [
            "symbol",
            "name",
            "industry",
            "selected",
            "rank",
            *conditions,
            "report_period_end",
            "report_published_at",
            "trade_date",
            "evaluations",
        ]
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for item in run["items"]:
            if selected_only and not item["selected"]:
                continue
            financial = item["evidence"].get("financial", {})
            market = item["evidence"].get("market", {})
            row = {
                "symbol": item["symbol"],
                "name": item["name"],
                "industry": item["industry"],
                "selected": item["selected"],
                "rank": item["rank"],
                "report_period_end": financial.get("report_period_end"),
                "report_published_at": financial.get("published_at"),
                "trade_date": market.get("trade_date"),
                "evaluations": "; ".join(
                    f"{evaluation['label']}:{evaluation['status']}"
                    for evaluation in item["evaluations"]
                ),
            }
            row.update({field: item["values"].get(field) for field in conditions})
            writer.writerow(
                {
                    key: f"'{value}"
                    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r"))
                    else value
                    for key, value in row.items()
                }
            )
        return Response(
            "\ufeff" + stream.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{run_id}-screen-results.csv"'},
        )

    @router.post("/api/v1/screens/runs/{run_id}/watchlists", status_code=201)
    def save_screen_watchlist(run_id: str, request: SaveWatchlistRequest) -> dict[str, Any]:
        try:
            watchlist = screener.save_watchlist(run_id, request.name)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="screen run not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        audit_repository.record(
            "screen_watchlist_saved",
            actor=actor,
            object_type="saved_watchlist",
            object_id=watchlist["watchlist_id"],
            details={"screen_run_id": run_id, "symbol_count": len(watchlist["symbols"])},
        )
        return watchlist

    @router.get("/api/v1/watchlists")
    def list_saved_watchlists(limit: int = 50) -> list[dict[str, Any]]:
        return screener.list_watchlists(limit=limit)

    return router

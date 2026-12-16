from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from ai_quant_assistant.api.container import AppContainer


def _explorer_response(payload: dict[str, Any], output: str, filename: str) -> Any:
    if output != "csv":
        return payload
    rows = payload.get("items", [])
    stream = io.StringIO()
    columns = list(rows[0]) if rows else []
    writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
    if columns:
        writer.writeheader()
        safe_rows = []
        for row in rows:
            safe_rows.append(
                {
                    key: f"'{value}"
                    if isinstance(value, str)
                    and value.startswith(("=", "+", "-", "@", "\t", "\r"))
                    else value
                    for key, value in row.items()
                }
            )
        writer.writerows(safe_rows)
    safe_filename = "".join(char for char in filename if char.isalnum() or char in "-_")
    return Response(
        "\ufeff" + stream.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{safe_filename}.csv"'},
    )


def data_explorer_router(container: AppContainer) -> APIRouter:
    router = APIRouter()
    database = container.database
    data_explorer = container.data_explorer

    @router.get("/api/v1/data/overview")
    def data_overview() -> dict[str, Any]:
        return database.research_overview()

    @router.get("/api/v1/data/datasets")
    def data_datasets() -> dict[str, Any]:
        return data_explorer.datasets()

    @router.get("/api/v1/data/securities")
    def data_securities(
        query: str = "",
        dataset: str = "all",
        page: int = 1,
        page_size: int = 50,
        managed_only: bool = False,
    ) -> dict[str, Any]:
        try:
            return data_explorer.securities(
                query=query,
                dataset=dataset,
                page=page,
                page_size=page_size,
                managed_only=managed_only,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/v1/data/securities/{symbol}")
    def data_security(symbol: str) -> dict[str, Any]:
        try:
            return data_explorer.security(symbol)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="security not found") from exc

    @router.get("/api/v1/data/securities/{symbol}/prices")
    def data_security_prices(
        symbol: str,
        start_date: str | None = None,
        end_date: str | None = None,
        adjustment: str = "qfq",
        page: int = 1,
        page_size: int = 50,
        order: str = "desc",
        output: str = "json",
    ) -> Any:
        try:
            payload = data_explorer.prices(
                symbol,
                start_date=start_date,
                end_date=end_date,
                adjustment=adjustment,
                page=page,
                page_size=page_size,
                order=order,
            )
            return _explorer_response(payload, output, f"{symbol}-{adjustment}-prices")
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/v1/data/securities/{symbol}/announcements")
    def data_security_announcements(
        symbol: str,
        start_date: str | None = None,
        end_date: str | None = None,
        report_type: str | None = None,
        page: int = 1,
        page_size: int = 50,
        output: str = "json",
    ) -> Any:
        try:
            payload = data_explorer.announcements(
                symbol,
                start_date=start_date,
                end_date=end_date,
                report_type=report_type,
                page=page,
                page_size=page_size,
            )
            return _explorer_response(payload, output, f"{symbol}-announcements")
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/v1/data/announcements/{announcement_id}")
    def data_announcement_detail(announcement_id: str) -> dict[str, Any]:
        try:
            return data_explorer.announcement_detail(announcement_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="announcement not found") from exc

    @router.get("/api/v1/data/securities/{symbol}/financial-reports")
    def data_security_financial_reports(
        symbol: str,
        start_date: str | None = None,
        end_date: str | None = None,
        report_type: str | None = None,
        page: int = 1,
        page_size: int = 50,
        output: str = "json",
    ) -> Any:
        try:
            payload = data_explorer.financial_reports(
                symbol,
                start_date=start_date,
                end_date=end_date,
                report_type=report_type,
                page=page,
                page_size=page_size,
            )
            return _explorer_response(payload, output, f"{symbol}-financial-reports")
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/v1/data/securities/{symbol}/financial-metrics")
    def data_security_financial_metrics(
        symbol: str,
        report_id: str | None = None,
        metric_code: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        page: int = 1,
        page_size: int = 50,
        output: str = "json",
    ) -> Any:
        payload = data_explorer.financial_metrics(
            symbol,
            report_id=report_id,
            metric_code=metric_code,
            start_date=start_date,
            end_date=end_date,
            page=page,
            page_size=page_size,
        )
        return _explorer_response(payload, output, f"{symbol}-financial-metrics")

    @router.get("/api/v1/data/financial-reports/{report_id}")
    def data_financial_report_detail(report_id: str) -> dict[str, Any]:
        try:
            return data_explorer.financial_report_detail(report_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="financial report not found") from exc

    @router.get("/api/v1/data/benchmarks")
    def data_benchmarks(page: int = 1, page_size: int = 50) -> dict[str, Any]:
        return data_explorer.benchmarks(page=page, page_size=page_size)

    @router.get("/api/v1/data/benchmarks/{symbol}/prices")
    def data_benchmark_prices(
        symbol: str,
        start_date: str | None = None,
        end_date: str | None = None,
        page: int = 1,
        page_size: int = 50,
        order: str = "desc",
        output: str = "json",
    ) -> Any:
        try:
            payload = data_explorer.benchmark_prices(
                symbol,
                start_date=start_date,
                end_date=end_date,
                page=page,
                page_size=page_size,
                order=order,
            )
            return _explorer_response(payload, output, f"{symbol}-benchmark-prices")
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/v1/data/lineage/{dataset}/{record_id}")
    def data_lineage(dataset: str, record_id: str) -> dict[str, Any]:
        try:
            return data_explorer.lineage(dataset, record_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="data record not found") from exc

    return router

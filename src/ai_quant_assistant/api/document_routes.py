from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from ai_quant_assistant.api.container import AppContainer
from ai_quant_assistant.api.schemas import (
    DocumentCompareRequest,
    DocumentEventReviewRequest,
    DocumentEventStudyRequest,
    DocumentQuestionRequest,
)
from ai_quant_assistant.errors import QuantResearchError


def document_router(container: AppContainer) -> APIRouter:
    router = APIRouter()
    document_service = container.document_service
    document_tasks = container.document_tasks
    document_event_service = container.document_event_service
    document_event_tasks = container.document_event_tasks
    audit_repository = container.audit_repository
    actor = container.settings.web_username

    @router.post("/api/v1/documents/announcements/{announcement_id}/ingest", status_code=202)
    def ingest_announcement_document(announcement_id: str) -> dict[str, Any]:
        try:
            document_service.list_announcement_documents(announcement_id)
            task = document_tasks.submit(announcement_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="announcement not found") from exc
        audit_repository.record(
            "announcement_document_ingest_requested",
            actor=actor,
            object_type="announcement",
            object_id=announcement_id,
            details={"task_id": task["task_id"]},
        )
        return task

    @router.get("/api/v1/documents/announcements/{announcement_id}")
    def list_announcement_documents(announcement_id: str) -> dict[str, Any]:
        try:
            return document_service.list_announcement_documents(announcement_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="announcement not found") from exc

    @router.get("/api/v1/documents/securities/{symbol}")
    def list_security_documents(symbol: str, limit: int = 100) -> list[dict[str, Any]]:
        if len(symbol) != 6 or not symbol.isdigit():
            raise HTTPException(status_code=422, detail="symbol must be a six-digit code")
        return document_service.list_security_documents(symbol, limit=limit)

    @router.get("/api/v1/documents/{document_id}")
    def get_document(document_id: str) -> dict[str, Any]:
        try:
            return document_service.get_document(document_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="document not found") from exc

    @router.get("/api/v1/documents/{document_id}/pages/{page_number}")
    def get_document_page(document_id: str, page_number: int) -> dict[str, Any]:
        try:
            return document_service.page(document_id, page_number)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="document page not found") from exc

    @router.get("/api/v1/documents/{document_id}/search")
    def search_document(document_id: str, q: str, limit: int = 20) -> dict[str, Any]:
        try:
            return document_service.search([document_id], q, limit=limit)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="document not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/v1/documents/{document_id}/file", response_class=FileResponse)
    def download_document(document_id: str) -> FileResponse:
        try:
            path = document_service.safe_path(document_id)
        except (KeyError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail="document file not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return FileResponse(
            path,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'inline; filename="{document_id}.pdf"',
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox",
            },
        )

    @router.post("/api/v1/documents/questions", status_code=201)
    def ask_documents(request: DocumentQuestionRequest) -> dict[str, Any]:
        try:
            answer = document_service.ask(request.document_ids, request.question)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="document not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        audit_repository.record(
            "document_question_answered",
            actor=actor,
            object_type="document_question",
            object_id=answer["question_id"],
            outcome="warning" if answer["status"] != "answered" else "success",
            details={"document_ids": request.document_ids, "status": answer["status"]},
        )
        return answer

    @router.get("/api/v1/documents/questions/{question_id}")
    def get_document_question(question_id: str) -> dict[str, Any]:
        try:
            return document_service.get_question(question_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="document question not found") from exc

    @router.post("/api/v1/documents/compare", status_code=201)
    def compare_documents(request: DocumentCompareRequest) -> dict[str, Any]:
        try:
            return document_service.compare(request.document_ids, request.focus)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="document not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/v1/documents/{document_id}/events/extract", status_code=202)
    def extract_document_events(document_id: str) -> dict[str, Any]:
        try:
            document_event_service.list_document_events(document_id)
            task = document_event_tasks.submit(document_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="document not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        audit_repository.record(
            "document_event_extraction_requested",
            actor=actor,
            object_type="announcement_document",
            object_id=document_id,
            details={"task_id": task["task_id"]},
        )
        return task

    @router.get("/api/v1/documents/{document_id}/events")
    def list_document_events(document_id: str) -> dict[str, Any]:
        try:
            return document_event_service.list_document_events(document_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="document not found") from exc

    @router.get("/api/v1/document-events")
    def list_point_in_time_document_events(
        as_of: Annotated[datetime | None, Query()] = None,
        symbol: Annotated[str | None, Query(pattern=r"^\d{6}$")] = None,
        event_type: Annotated[str | None, Query(max_length=40)] = None,
        status: Annotated[
            str, Query(pattern="^(accepted|rejected|needs_review|insufficient)$")
        ] = "accepted",
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ) -> dict[str, Any]:
        as_of = as_of or datetime.now(UTC)
        if as_of.tzinfo is None:
            raise HTTPException(status_code=422, detail="as_of must include an explicit timezone")
        allowed_types = {
            "performance_forecast",
            "dividend",
            "share_repurchase",
            "major_contract",
            "shareholder_change",
        }
        if event_type is not None and event_type not in allowed_types:
            raise HTTPException(status_code=422, detail="unsupported document event type")
        return document_event_service.list_events(
            as_of=as_of,
            symbol=symbol,
            event_type=event_type,
            status=status,
            limit=limit,
        )

    @router.get("/api/v1/document-events/{event_id}")
    def get_document_event(event_id: str) -> dict[str, Any]:
        try:
            return document_event_service.get_event(event_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="document event not found") from exc

    @router.post("/api/v1/document-events/{event_id}/review")
    def review_document_event(event_id: str, request: DocumentEventReviewRequest) -> dict[str, Any]:
        try:
            event = document_event_service.review(
                event_id,
                status=request.status,
                actor=actor,
                note=request.note,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="document event not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        audit_repository.record(
            "document_event_reviewed",
            actor=actor,
            object_type="document_event",
            object_id=event_id,
            details={"status": request.status, "note": request.note},
        )
        return event

    @router.post("/api/v1/document-events/{event_id}/event-study", status_code=201)
    def run_document_event_study(
        event_id: str, request: DocumentEventStudyRequest
    ) -> dict[str, Any]:
        try:
            result = document_event_service.run_event_study(
                event_id,
                provider=container.provider(request.source),
                as_of=request.as_of,
                benchmark_symbol=request.benchmark_symbol,
                windows=tuple(request.windows),
                adjustment=request.adjustment,
                round_trip_cost_bps=request.round_trip_cost_bps,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="document event not found") from exc
        except (QuantResearchError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        audit_repository.record(
            "document_event_study_completed",
            actor=actor,
            object_type="document_event_research_run",
            object_id=result["run_id"],
            details={"event_id": event_id, "as_of": request.as_of.isoformat()},
        )
        return result

    return router

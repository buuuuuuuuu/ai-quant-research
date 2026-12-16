from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from ai_quant_assistant.ai.tool_registry import copilot_tool_catalog
from ai_quant_assistant.api.container import AppContainer
from ai_quant_assistant.api.schemas import (
    CopilotConfirmRequest,
    CopilotConversationRequest,
    CopilotMessageRequest,
)


def copilot_router(container: AppContainer) -> APIRouter:
    router = APIRouter()
    copilot_service = container.copilot_service
    copilot_repository = container.copilot_repository
    copilot_tasks = container.copilot_tasks
    task_repository = container.task_repository
    audit_repository = container.audit_repository
    actor = container.settings.web_username

    @router.get("/api/v1/copilot/tools")
    def copilot_tools() -> list[dict[str, object]]:
        return copilot_tool_catalog()

    @router.post("/api/v1/copilot/conversations", status_code=201)
    def create_copilot_conversation(request: CopilotConversationRequest) -> dict[str, Any]:
        conversation = copilot_service.create_conversation(request.title)
        audit_repository.record(
            "copilot_conversation_created",
            actor=actor,
            object_type="copilot_conversation",
            object_id=conversation["conversation_id"],
        )
        return conversation

    @router.get("/api/v1/copilot/conversations")
    def list_copilot_conversations() -> list[dict[str, Any]]:
        return copilot_repository.list_conversations()

    @router.get("/api/v1/copilot/conversations/{conversation_id}")
    def get_copilot_conversation(conversation_id: str) -> dict[str, Any]:
        try:
            return copilot_service.conversation(conversation_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="copilot conversation not found") from exc

    @router.post("/api/v1/copilot/conversations/{conversation_id}/messages", status_code=201)
    def create_copilot_message(
        conversation_id: str, request: CopilotMessageRequest
    ) -> dict[str, Any]:
        try:
            plan = copilot_service.propose(conversation_id, request.content)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="copilot conversation not found") from exc
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        audit_repository.record(
            "copilot_plan_created",
            actor=actor,
            object_type="research_plan",
            object_id=plan["plan_id"],
            outcome="warning" if plan["status"] == "blocked" else "success",
            details={"tool_name": plan["tool_name"], "status": plan["status"]},
        )
        return plan

    @router.get("/api/v1/copilot/plans/{plan_id}")
    def get_copilot_plan(plan_id: str) -> dict[str, Any]:
        try:
            plan = copilot_repository.get_plan(plan_id)
            if plan.get("task_id"):
                try:
                    plan["task"] = task_repository.get(plan["task_id"])
                except KeyError:
                    plan["task"] = None
            return plan
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="research plan not found") from exc

    @router.post("/api/v1/copilot/plans/{plan_id}/preflight")
    def refresh_copilot_preflight(plan_id: str) -> dict[str, Any]:
        try:
            return copilot_service.refresh_preflight(plan_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="research plan not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/api/v1/copilot/plans/{plan_id}/confirm")
    def confirm_copilot_plan(plan_id: str, request: CopilotConfirmRequest) -> dict[str, Any]:
        try:
            plan = copilot_service.confirm(
                plan_id,
                revision=request.revision,
                actor=actor,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="research plan not found") from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        audit_repository.record(
            "copilot_plan_confirmed",
            actor=actor,
            object_type="research_plan",
            object_id=plan_id,
            details={"revision": request.revision},
        )
        return plan

    @router.post("/api/v1/copilot/plans/{plan_id}/execute", status_code=202)
    def execute_copilot_plan(plan_id: str) -> dict[str, Any]:
        try:
            task = copilot_tasks.submit(plan_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="research plan not found") from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        audit_repository.record(
            "copilot_plan_execution_requested",
            actor=actor,
            object_type="research_plan",
            object_id=plan_id,
            details={"task_id": task["task_id"]},
        )
        return task

    return router

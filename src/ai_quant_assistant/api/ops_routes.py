from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from ai_quant_assistant.api.container import AppContainer
from ai_quant_assistant.api.schemas import (
    BackupPruneRequest,
    BackupRestoreRequest,
    IncrementalSyncRequest,
)


def ops_router(container: AppContainer) -> APIRouter:
    router = APIRouter()
    dashboard = container.dashboard
    task_repository = container.task_repository
    operation_manager = container.operation_manager
    backup_service = container.backup_service
    alert_repository = container.alert_repository
    audit_repository = container.audit_repository
    monitor = container.platform_monitor
    actor = container.settings.web_username

    @router.get("/api/v1/ops/status")
    def operations_status() -> dict[str, Any]:
        return dashboard.status()

    @router.get("/api/v1/ops/tasks")
    def list_operations_tasks() -> list[dict[str, Any]]:
        return task_repository.list()

    @router.get("/api/v1/ops/tasks/{task_id}")
    def get_operations_task(task_id: str) -> dict[str, Any]:
        try:
            return task_repository.get(task_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="operation task not found") from exc

    @router.post("/api/v1/ops/sync", status_code=202)
    def create_incremental_sync(request: IncrementalSyncRequest) -> dict[str, Any]:
        task = operation_manager.submit_sync(as_of=request.as_of)
        audit_repository.record(
            "sync_requested",
            actor=actor,
            object_type="operation_task",
            object_id=task["task_id"],
        )
        return task

    @router.post("/api/v1/ops/backup", status_code=202)
    def create_database_backup() -> dict[str, Any]:
        task = operation_manager.submit_backup()
        audit_repository.record(
            "backup_requested",
            actor=actor,
            object_type="operation_task",
            object_id=task["task_id"],
        )
        return task

    @router.get("/api/v1/ops/backups")
    def list_database_backups() -> list[dict[str, Any]]:
        return backup_service.list()

    @router.get("/api/v1/ops/backups/{backup_id}/verify")
    def verify_database_backup(backup_id: str) -> dict[str, Any]:
        try:
            return backup_service.verify(backup_id, actor=actor)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="database backup not found") from exc
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/api/v1/ops/backups/{backup_id}/restore")
    def restore_database_backup(backup_id: str, request: BackupRestoreRequest) -> dict[str, Any]:
        try:
            return backup_service.restore(
                backup_id,
                confirm_backup_id=request.confirm_backup_id,
                actor=actor,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="database backup not found") from exc
        except (FileNotFoundError, RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/api/v1/ops/backups/prune")
    def prune_database_backups(request: BackupPruneRequest) -> dict[str, Any]:
        return backup_service.prune(dry_run=not request.apply, actor=actor)

    @router.get("/api/v1/ops/alerts")
    def list_operation_alerts(active_only: bool = True) -> list[dict[str, Any]]:
        return alert_repository.list(active_only=active_only)

    @router.post("/api/v1/ops/alerts/check")
    def check_operation_alerts() -> dict[str, Any]:
        return monitor.check()

    @router.post("/api/v1/ops/alerts/{alert_id}/acknowledge")
    def acknowledge_operation_alert(alert_id: str) -> dict[str, Any]:
        try:
            alert = alert_repository.acknowledge(alert_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="active platform alert not found") from exc
        audit_repository.record(
            "alert_acknowledged",
            actor=actor,
            object_type="operation_alert",
            object_id=alert_id,
        )
        return alert

    @router.get("/api/v1/ops/audit")
    def list_operation_audit(limit: int = 50) -> list[dict[str, Any]]:
        return audit_repository.list(limit=limit)

    @router.get("/api/v1/ops/quality")
    def data_quality_status() -> dict[str, Any]:
        return monitor.quality()

    return router

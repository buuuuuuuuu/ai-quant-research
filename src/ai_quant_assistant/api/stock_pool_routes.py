from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query

from ai_quant_assistant.api.container import AppContainer
from ai_quant_assistant.api.schemas import (
    SecurityMasterRefreshRequest,
    StockPoolCreateRequest,
    StockPoolDuplicateRequest,
    StockPoolMembersAddRequest,
    StockPoolMembersRemoveRequest,
    StockPoolMemberUpdateRequest,
    StockPoolRevisionRequest,
    StockPoolSyncRequest,
    StockPoolUpdateRequest,
)
from ai_quant_assistant.storage.stock_pools import StockPoolConflictError


def stock_pool_router(container: AppContainer) -> APIRouter:
    router = APIRouter()
    stock_pools = container.stock_pools
    stock_pool_sync_tasks = container.stock_pool_sync_tasks
    security_master_tasks = container.security_master_tasks
    actor = container.settings.web_username

    @router.get("/api/v1/stock-pools")
    def list_stock_pools(
        include_archived: bool = False,
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ) -> list[dict[str, Any]]:
        return stock_pools.list(include_archived=include_archived, limit=limit)

    @router.post("/api/v1/stock-pools", status_code=201)
    def create_stock_pool(request: StockPoolCreateRequest) -> dict[str, Any]:
        try:
            return stock_pools.create(
                request.name,
                description=request.description,
                source_type=request.source_type,
                symbols=request.symbols,
                actor=actor,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/v1/stock-pools/securities/search")
    def search_stock_pool_securities(
        query: Annotated[str, Query(min_length=1, max_length=120)],
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
    ) -> list[dict[str, Any]]:
        return stock_pools.search_securities(query, limit=limit)

    @router.post("/api/v1/stock-pools/securities/refresh", status_code=202)
    def refresh_security_master(request: SecurityMasterRefreshRequest) -> dict[str, Any]:
        return security_master_tasks.submit(actor=actor)

    @router.get("/api/v1/stock-pools/{pool_id}")
    def get_stock_pool(
        pool_id: str, revision: Annotated[int | None, Query(ge=1)] = None
    ) -> dict[str, Any]:
        try:
            return stock_pools.get(pool_id, revision=revision)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="stock pool not found") from exc

    @router.patch("/api/v1/stock-pools/{pool_id}")
    def update_stock_pool(pool_id: str, request: StockPoolUpdateRequest) -> dict[str, Any]:
        try:
            return stock_pools.update(
                pool_id,
                expected_revision=request.expected_revision,
                name=request.name,
                description=request.description,
                actor=actor,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="stock pool not found") from exc
        except StockPoolConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.delete("/api/v1/stock-pools/{pool_id}")
    def archive_stock_pool(
        pool_id: str, expected_revision: Annotated[int, Query(ge=1)]
    ) -> dict[str, Any]:
        try:
            return stock_pools.archive(
                pool_id,
                expected_revision=expected_revision,
                actor=actor,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="stock pool not found") from exc
        except StockPoolConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/v1/stock-pools/{pool_id}/members")
    def add_stock_pool_members(
        pool_id: str, request: StockPoolMembersAddRequest
    ) -> dict[str, Any]:
        try:
            return stock_pools.add_members(
                pool_id,
                request.symbols,
                expected_revision=request.expected_revision,
                actor=actor,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="stock pool not found") from exc
        except StockPoolConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.patch("/api/v1/stock-pools/{pool_id}/members/{security_id}")
    def update_stock_pool_member(
        pool_id: str, security_id: str, request: StockPoolMemberUpdateRequest
    ) -> dict[str, Any]:
        try:
            return stock_pools.update_member(
                pool_id,
                security_id,
                expected_revision=request.expected_revision,
                note=request.note,
                display_order=request.display_order,
                actor=actor,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="stock pool member not found") from exc
        except StockPoolConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/v1/stock-pools/{pool_id}/members/remove")
    def remove_stock_pool_members(
        pool_id: str, request: StockPoolMembersRemoveRequest
    ) -> dict[str, Any]:
        try:
            return stock_pools.remove_members(
                pool_id,
                request.security_ids,
                expected_revision=request.expected_revision,
                actor=actor,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="stock pool member not found") from exc
        except StockPoolConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.delete("/api/v1/stock-pools/{pool_id}/members/{security_id}")
    def remove_stock_pool_member(
        pool_id: str,
        security_id: str,
        expected_revision: Annotated[int, Query(ge=1)],
    ) -> dict[str, Any]:
        try:
            return stock_pools.remove_member(
                pool_id,
                security_id,
                expected_revision=expected_revision,
                actor=actor,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="stock pool member not found") from exc
        except StockPoolConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/v1/stock-pools/{pool_id}/revisions")
    def list_stock_pool_revisions(
        pool_id: str, limit: Annotated[int, Query(ge=1, le=100)] = 100
    ) -> list[dict[str, Any]]:
        try:
            return stock_pools.revisions(pool_id, limit=limit)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="stock pool not found") from exc

    @router.post("/api/v1/stock-pools/{pool_id}/set-default")
    def set_default_stock_pool(
        pool_id: str, request: StockPoolRevisionRequest
    ) -> dict[str, Any]:
        try:
            return stock_pools.set_default(
                pool_id,
                expected_revision=request.expected_revision,
                actor=actor,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="stock pool not found") from exc
        except StockPoolConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/v1/stock-pools/{pool_id}/duplicate", status_code=201)
    def duplicate_stock_pool(
        pool_id: str, request: StockPoolDuplicateRequest
    ) -> dict[str, Any]:
        try:
            return stock_pools.duplicate(
                pool_id,
                expected_revision=request.expected_revision,
                name=request.name,
                actor=actor,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="stock pool not found") from exc
        except StockPoolConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/v1/stock-pools/{pool_id}/sync-missing", status_code=202)
    def synchronize_stock_pool(
        pool_id: str, request: StockPoolSyncRequest
    ) -> dict[str, Any]:
        try:
            return stock_pool_sync_tasks.submit(
                pool_id,
                expected_revision=request.expected_revision,
                as_of=request.as_of,
                actor=actor,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="stock pool not found") from exc
        except StockPoolConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    return router

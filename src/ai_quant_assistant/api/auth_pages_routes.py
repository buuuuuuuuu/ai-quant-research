from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from ai_quant_assistant import __version__
from ai_quant_assistant.api.auth import SESSION_COOKIE, safe_next_path
from ai_quant_assistant.api.container import AppContainer
from ai_quant_assistant.providers.normalization import FINANCIAL_METRICS


def _client_host(request: Request) -> str:
    forwarded = request.headers.get("x-real-ip") or request.headers.get("x-forwarded-for")
    direct = request.client.host if request.client else "unknown"
    if forwarded and direct in {"127.0.0.1", "::1"}:
        candidate = forwarded.split(",", maxsplit=1)[0].strip()
        if candidate:
            return candidate
    return direct


def auth_pages_router(container: AppContainer) -> APIRouter:
    router = APIRouter()
    authenticator = container.authenticator
    audit_repository = container.audit_repository
    templates = container.templates
    asset_version = container.asset_version
    settings = container.settings
    screener = container.screener

    @router.get("/login", include_in_schema=False)
    def login_page(request: Request):
        if not authenticator.enabled:
            return RedirectResponse("/", status_code=303)
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={
                "version": __version__,
                "asset_version": asset_version,
                "next_path": safe_next_path(request.query_params.get("next")),
                "error": None,
            },
        )

    @router.post("/login", include_in_schema=False)
    async def login(request: Request):
        if not authenticator.enabled:
            return RedirectResponse("/", status_code=303)
        body = await request.body()
        if len(body) > 4096:
            raise HTTPException(status_code=413, detail="login request is too large")
        values = parse_qs(body.decode("utf-8", errors="replace"))
        username = values.get("username", [""])[0]
        password = values.get("password", [""])[0]
        next_path = safe_next_path(values.get("next", ["/"])[0])
        remote_host = _client_host(request)
        if not authenticator.allow_attempt(remote_host):
            audit_repository.record(
                "login_rate_limited",
                actor=username or "anonymous",
                outcome="warning",
                remote_host=remote_host,
            )
            return templates.TemplateResponse(
                request=request,
                name="login.html",
                context={
                    "version": __version__,
                    "asset_version": asset_version,
                    "next_path": next_path,
                    "error": "登录失败次数过多，请 5 分钟后重试。",
                },
                status_code=429,
            )
        if not authenticator.verify_credentials(username, password):
            audit_repository.record(
                "login_failed",
                actor=username or "anonymous",
                outcome="failure",
                remote_host=remote_host,
            )
            return templates.TemplateResponse(
                request=request,
                name="login.html",
                context={
                    "version": __version__,
                    "asset_version": asset_version,
                    "next_path": next_path,
                    "error": "用户名或密码不正确。",
                },
                status_code=401,
            )
        authenticator.clear_attempts(remote_host)
        audit_repository.record("login_succeeded", actor=username, remote_host=remote_host)
        response = RedirectResponse(next_path, status_code=303)
        response.set_cookie(
            SESSION_COOKIE,
            authenticator.create_session(),
            max_age=settings.web_session_ttl_seconds,
            httponly=True,
            secure=settings.web_session_secure,
            samesite="lax",
        )
        return response

    @router.post("/logout", include_in_schema=False)
    def logout(request: Request):
        audit_repository.record(
            "logout",
            actor=settings.web_username,
            remote_host=_client_host(request) if request.client else None,
        )
        response = RedirectResponse("/login" if authenticator.enabled else "/", status_code=303)
        response.delete_cookie(SESSION_COOKIE)
        return response

    @router.get("/", include_in_schema=False)
    @router.get("/data", include_in_schema=False)
    @router.get("/data/pools", include_in_schema=False)
    @router.get("/research", include_in_schema=False)
    @router.get("/research/copilot", include_in_schema=False)
    @router.get("/system", include_in_schema=False)
    @router.get("/backtests/screen", include_in_schema=False)
    def workbench(request: Request):
        page_id, page_title = {
            "/": ("overview", "总览"),
            "/data": ("data", "数据与股票池"),
            "/data/pools": ("pools", "股票池管理"),
            "/research": ("research", "研究中心"),
            "/research/copilot": ("copilot", "AI 研究助手"),
            "/system": ("system", "系统管理"),
            "/backtests/new": ("backtest", "财务因子回测"),
            "/backtests/factors": ("lab", "因子实验"),
            "/backtests/screen": ("screen", "条件选股"),
        }[request.url.path]
        factors = [
            {"code": code, "label": definition["label"], "unit": definition["unit"]}
            for code, definition in FINANCIAL_METRICS.items()
        ]
        return templates.TemplateResponse(
            request=request,
            name="workbench.html",
            context={
                "version": __version__,
                "page_id": page_id,
                "page_title": page_title,
                "factors": factors,
                "asset_version": asset_version,
                "screen_fields": screener.fields()["fields"],
                "auth_enabled": authenticator.enabled,
                "username": settings.web_username,
            },
        )

    @router.get("/api")
    def api_root() -> dict[str, Any]:
        return {
            "name": "AI 量化研究助手",
            "version": __version__,
            "docs": "/docs",
            "workbench": "/",
            "backtests": "/api/v1/backtests",
            "factor_lab": "/api/v1/factor-lab",
            "daily_signal_strategies": "/api/v1/daily-signal-strategies",
            "universe": "/api/v1/universe/overview",
            "screens": "/api/v1/screens/runs",
            "copilot": "/api/v1/copilot/conversations",
            "data_explorer": "/api/v1/data/datasets",
            "documents": "/api/v1/documents/announcements/{announcement_id}",
        }

    @router.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    return router

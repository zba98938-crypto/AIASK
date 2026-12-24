from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from ..api_envelope import ensure_envelope
from ..server_http_utils import cors_origins as _cors_origins
from ..sessions.utils import redact_audit_text, sanitize_public_response


def _public_http_exception_payload(exc: HTTPException) -> dict[str, Any]:
    detail = exc.detail
    if isinstance(detail, str):
        public_detail: Any = redact_audit_text(detail)
    else:
        public_detail = sanitize_public_response(detail, max_depth=8, max_items=200, max_text=4000)
    return {"detail": public_detail, "secrets_redacted": True}


def _public_validation_exception_payload(exc: RequestValidationError) -> dict[str, Any]:
    return {
        "detail": sanitize_public_response(exc.errors(), max_depth=8, max_items=200, max_text=4000),
        "secrets_redacted": True,
    }


def configure_transport(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    async def http_exception_handler(_: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=_public_http_exception_payload(exc),
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def request_validation_exception_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content=_public_validation_exception_payload(exc))

    # Legacy payload builders are intentionally kept domain-specific.  Adapt
    # their JSON responses at the transport boundary so every neutral API has
    # the same success/error/meta/source/freshness/degraded fields without
    # duplicating wrappers in each business handler.
    neutral_prefixes = (
        "/v1/data",
        "/v1/settings",
        "/v1/users",
        "/v1/finance",
        "/v1/research",
        "/v1/workbench",
    )

    @app.middleware("http")
    async def _neutral_api_envelope(request, call_next):
        response = await call_next(request)
        if not request.url.path.startswith(neutral_prefixes):
            return response
        content_type = str(response.headers.get("content-type") or "").lower()
        if "application/json" not in content_type or not hasattr(response, "body_iterator"):
            return response
        raw = b"".join([chunk async for chunk in response.body_iterator])
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return response
        body = ensure_envelope(
            payload,
            status_code=response.status_code,
            path=request.url.path,
            source=f"aiask_agent.routes.{request.url.path.split('/')[2]}",
        )
        headers = {
            key: value
            for key, value in response.headers.items()
            if key.lower() not in {"content-length", "content-type"}
        }
        return JSONResponse(
            status_code=response.status_code,
            content=body,
            headers=headers,
            background=response.background,
        )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(_cors_origins()),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-AIASK-Agent-Token",
            "X-AIASK-Agent-Control-Token",
            "X-AIASK-Local-Control-Token",
            "X-AIASK-Session-Id",
            "X-AIASK-User-Id",
            "X-AIASK-Run-Id",
            "X-AIASK-Trace-Id",
        ],
    )

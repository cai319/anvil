"""Unified HTTP error envelope for API adapters (#486).

Every non-2xx JSON response keeps the legacy ``detail`` payload (string,
structured dict, or validation list) and adds a machine-readable ``error``
object with a stable code, human message, HTTP status and actionable hint.
Existing clients reading ``detail`` remain compatible.
"""
from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..services.use_cases.errors import DEFAULT_ACTIONS, UseCaseError

STATUS_CODES: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    422: "validation_error",
    429: "rate_limited",
    500: "internal_error",
    502: "bad_gateway",
    503: "service_unavailable",
    504: "gateway_timeout",
}


def code_for_status(status: int) -> str:
    return STATUS_CODES.get(status, "http_error")


def action_for_status(status: int) -> str:
    return DEFAULT_ACTIONS.get(status, "Review the error details and retry.")


def error_body(
    status_code: int,
    detail: Any,
    *,
    code: str | None = None,
    message: str | None = None,
    details: Any = None,
    action: str | None = None,
    domain_code: str | None = None,
) -> dict[str, Any]:
    """Build the unified envelope while preserving ``detail`` unchanged."""
    structured_message = None
    if isinstance(detail, dict):
        candidate = detail.get("message")
        if isinstance(candidate, str) and candidate.strip():
            structured_message = candidate
        if domain_code is None:
            candidate_code = detail.get("code") or detail.get("error")
            if isinstance(candidate_code, str) and candidate_code.strip():
                domain_code = candidate_code
    if message is None:
        if structured_message:
            message = structured_message
        elif isinstance(detail, str) and detail.strip():
            message = detail
        elif isinstance(detail, list):
            message = "request validation failed"
        else:
            message = f"request failed with status {status_code}"
    error: dict[str, Any] = {
        "code": code or code_for_status(status_code),
        "message": message,
        "status": status_code,
        "action": action or action_for_status(status_code),
    }
    if details is None and isinstance(detail, dict) and detail is not None:
        details = detail
    if details is not None:
        error["details"] = details
    if domain_code and domain_code != error["code"]:
        error["domain_code"] = domain_code
    return {"detail": detail, "error": error}


def install_error_handlers(app: FastAPI) -> None:
    """Register the unified handlers on the application."""

    @app.exception_handler(UseCaseError)
    async def _use_case_error_handler(
            request: Request, exc: UseCaseError) -> JSONResponse:
        payload = error_body(
            exc.status_code,
            exc.detail,
            code=exc.code,
            message=exc.message,
            details=exc.details,
            action=exc.action,
        )
        if exc.extra_body:
            payload.update(exc.extra_body)
        return JSONResponse(
            payload, status_code=exc.status_code, headers=exc.headers or None)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error_handler(
            request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse(
            error_body(int(exc.status_code), exc.detail),
            status_code=int(exc.status_code),
            headers=dict(exc.headers) if exc.headers else None,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(
            request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = jsonable_encoder(exc.errors())
        return JSONResponse(
            error_body(
                422, errors,
                code="validation_error",
                message="request validation failed",
                details=errors,
            ),
            status_code=422,
        )

"""API-neutral use-case errors with stable codes and actionable hints.

The HTTP adapter (``anvil.api.errors``) maps these to status codes and the
unified error envelope while preserving the legacy ``detail`` payload.
"""
from __future__ import annotations

from typing import Any

DEFAULT_ACTIONS: dict[int, str] = {
    400: "Check the request parameters and retry.",
    401: "Provide a valid X-Anvil-Session header or sign in again.",
    403: "Use an identity with permission for this operation.",
    404: "Verify the resource id and that the resource exists.",
    409: "Refresh the resource state and retry the operation.",
    422: "Correct the request fields and retry.",
    429: "Retry after the indicated delay.",
    500: "Inspect the server logs and retry.",
    503: "Retry shortly after the service recovers.",
}


class UseCaseError(Exception):
    """Base error raised by use-case services.

    ``detail`` preserves the legacy response payload; ``message`` and
    ``action`` feed the machine-readable ``error`` envelope.
    """

    status_code: int = 500
    code: str = "internal_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        detail: Any = None,
        details: Any = None,
        action: str | None = None,
        status_code: int | None = None,
        headers: dict[str, str] | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> None:
        self.message = str(message)
        self.code = code or self.code
        self.detail = self.message if detail is None else detail
        self.details = details
        self.status_code = status_code or self.status_code
        self.action = action or DEFAULT_ACTIONS.get(
            self.status_code, "Review the error details and retry.")
        self.headers = dict(headers or {})
        self.extra_body = dict(extra_body or {})
        super().__init__(self.message)


class BadRequest(UseCaseError):
    status_code = 400
    code = "bad_request"


class Unauthorized(UseCaseError):
    status_code = 401
    code = "unauthorized"


class Forbidden(UseCaseError):
    status_code = 403
    code = "forbidden"


class NotFound(UseCaseError):
    status_code = 404
    code = "not_found"


class Conflict(UseCaseError):
    status_code = 409
    code = "conflict"


class ValidationFailed(UseCaseError):
    status_code = 422
    code = "validation_error"


class RateLimited(UseCaseError):
    status_code = 429
    code = "rate_limited"


class Unavailable(UseCaseError):
    status_code = 503
    code = "service_unavailable"


__all__ = [
    "BadRequest",
    "Conflict",
    "Forbidden",
    "NotFound",
    "RateLimited",
    "Unauthorized",
    "Unavailable",
    "UseCaseError",
    "ValidationFailed",
]

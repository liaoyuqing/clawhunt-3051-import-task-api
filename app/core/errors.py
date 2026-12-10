"""Unified error envelope ``{code, message, detail}`` for every failure path."""

from __future__ import annotations

from typing import Any, Dict

from pydantic import BaseModel, ConfigDict, Field


class ErrorBody(BaseModel):
    """Machine readable error payload returned by the API."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(description="Stable machine readable error code, e.g. INVALID_STATE.")
    message: str = Field(description="Human readable, user facing explanation.")
    detail: Dict[str, Any] = Field(
        description="Structured context such as the offending field or current status; {} when there is nothing to add.",
    )


class ApiError(Exception):
    """Raised by services/routes; converted to a JSON response by exception handlers."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        detail: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.detail: dict[str, Any] = detail or {}
        self.headers = headers or {}

    def to_body(self) -> ErrorBody:
        return ErrorBody(code=self.code, message=self.message, detail=self.detail)


class NotFoundError(ApiError):
    def __init__(self, message: str = "Import batch not found.", detail: dict[str, Any] | None = None) -> None:
        super().__init__(404, "NOT_FOUND", message, detail)


class InvalidStateError(ApiError):
    """State machine violation; always HTTP 409 with code ``INVALID_STATE``."""

    def __init__(
        self,
        message: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(409, "INVALID_STATE", message, detail)


class ValidationFailedError(ApiError):
    def __init__(self, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(422, "VALIDATION_ERROR", message, detail)


class UnsupportedMediaTypeError(ApiError):
    def __init__(self, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(415, "UNSUPPORTED_MEDIA_TYPE", message, detail)


class PayloadTooLargeError(ApiError):
    def __init__(self, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(413, "PAYLOAD_TOO_LARGE", message, detail)


class ForbiddenError(ApiError):
    def __init__(self, message: str = "Not permitted for the current principal.", detail: dict[str, Any] | None = None) -> None:
        super().__init__(403, "FORBIDDEN", message, detail)


class AuthenticationRequiredError(ApiError):
    def __init__(self, message: str = "Authentication required.") -> None:
        super().__init__(401, "UNAUTHENTICATED", message, {"scheme": "Bearer"})


OPENAPI_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorBody, "description": "Missing or invalid credentials."},
    403: {"model": ErrorBody, "description": "Principal lacks access to the organization or site."},
    404: {"model": ErrorBody, "description": "Batch not found inside the caller scope."},
    409: {"model": ErrorBody, "description": "Operation not allowed in the current batch status (INVALID_STATE)."},
    413: {"model": ErrorBody, "description": "Uploaded file exceeds the configured size limit."},
    415: {"model": ErrorBody, "description": "File type or source type is not supported."},
    422: {"model": ErrorBody, "description": "Request validation failed."},
    500: {"model": ErrorBody, "description": "Unexpected server error."},
}

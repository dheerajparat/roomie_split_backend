"""Centralized domain exceptions and safe FastAPI HTTP exception handlers."""

import logging
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)


class AppException(Exception):
    """Base domain exception mapped cleanly to HTTP error responses."""

    def __init__(
        self,
        detail: str,
        *,
        status_code: int = status.HTTP_400_BAD_REQUEST,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code
        self.headers = headers


class AuthenticationError(AppException):
    def __init__(self, detail: str = "Could not validate credentials") -> None:
        super().__init__(
            detail,
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers={"WWW-Authenticate": "Bearer"},
        )


class AuthorizationError(AppException):
    def __init__(self, detail: str = "You do not have permission to perform this action") -> None:
        super().__init__(detail, status_code=status.HTTP_403_FORBIDDEN)


class NotFoundError(AppException):
    def __init__(self, detail: str = "Resource not found") -> None:
        super().__init__(detail, status_code=status.HTTP_404_NOT_FOUND)


class ConflictError(AppException):
    def __init__(self, detail: str = "Resource conflict") -> None:
        super().__init__(detail, status_code=status.HTTP_400_BAD_REQUEST)


class ValidationError(AppException):
    def __init__(self, detail: str = "Invalid request") -> None:
        super().__init__(detail, status_code=status.HTTP_400_BAD_REQUEST)


class PayloadTooLargeError(AppException):
    def __init__(self, detail: str = "Uploaded payload exceeds size limit") -> None:
        super().__init__(detail, status_code=status.HTTP_413_CONTENT_TOO_LARGE)


class RateLimitExceededError(AppException):
    def __init__(self, detail: str = "Too many requests. Please try again later.", retry_after: int = 60) -> None:
        super().__init__(
            detail,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(max(1, retry_after))},
        )


def register_exception_handlers(app: FastAPI) -> None:
    """Attach safe exception handlers so internal errors never leak stack traces."""

    @app.exception_handler(AppException)
    async def handle_app_exception(_request: Request, exc: AppException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        errors: list[dict[str, Any]] = []
        messages: list[str] = []
        for err in exc.errors():
            clean_err = {
                "loc": err.get("loc"),
                "msg": err.get("msg"),
                "type": err.get("type"),
            }
            errors.append(clean_err)
            if err.get("msg"):
                messages.append(str(err["msg"]))
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "detail": "; ".join(messages) if messages else "Validation error",
                "errors": errors,
            },
        )

    @app.exception_handler(HTTPException)
    async def handle_http_exception(_request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=exc.headers,
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_exception(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "An internal server error occurred."},
        )

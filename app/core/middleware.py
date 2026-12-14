"""HTTP middleware for security headers, request correlation IDs, and rate limiting."""

import logging
import time
import uuid

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from app.core.config import settings
from app.core.exceptions import RateLimitExceededError
from app.core.logging import request_id_ctx
from app.core.security import rate_limiter

logger = logging.getLogger(__name__)


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Attach X-Request-ID and log request latency without sensitive payloads."""

    async def dispatch(self, request: Request, call_next) -> Response:
        req_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:16]
        token = request_id_ctx.set(req_id)
        start = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            request_id_ctx.reset(token)
        response.headers["X-Request-ID"] = req_id
        logger.info("%s %s -> %s (%.1fms)", request.method, request.url.path, response.status_code, elapsed_ms)
        return response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Apply baseline HTTP security headers across all API responses."""

    async def dispatch(self, request: Request, call_next) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        response.headers.setdefault("X-XSS-Protection", "1; mode=block")
        if settings.is_production:
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        if request.url.path.startswith(f"{settings.API_V1_STR}/auth"):
            response.headers.setdefault("Cache-Control", "no-store")
            response.headers.setdefault("Pragma", "no-cache")
        return response


def get_client_ip(request: Request) -> str:
    """Resolve client IP from X-Forwarded-For or socket peer address."""
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def rate_limit_dependency(bucket: str, limit, window_seconds):
    """Create a FastAPI dependency that enforces per-IP sliding-window rate limits."""

    def _check_rate_limit(request: Request) -> None:
        if not settings.RATE_LIMIT_ENABLED:
            return
        max_reqs = limit() if callable(limit) else limit
        win_secs = window_seconds() if callable(window_seconds) else window_seconds
        ip = get_client_ip(request)
        allowed, retry_after = rate_limiter.check(f"{bucket}:{ip}", max_reqs, win_secs)
        if not allowed:
            raise RateLimitExceededError(retry_after=retry_after)

    return _check_rate_limit


auth_rate_limit = rate_limit_dependency(
    "auth",
    lambda: settings.AUTH_RATE_LIMIT_REQUESTS,
    lambda: settings.AUTH_RATE_LIMIT_WINDOW_SECONDS,
)

ai_rate_limit = rate_limit_dependency(
    "ai",
    lambda: settings.AI_RATE_LIMIT_REQUESTS,
    lambda: settings.AI_RATE_LIMIT_WINDOW_SECONDS,
)

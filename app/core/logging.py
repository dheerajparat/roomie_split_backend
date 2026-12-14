"""Structured logging setup and PII-safe formatting helpers."""

from contextvars import ContextVar
import logging
import sys

from app.core.config import settings

request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")


class RequestIdFilter(logging.Filter):
    """Inject current request correlation ID into log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_ctx.get("-")
        return True


def configure_logging() -> None:
    """Configure application-wide logging without exposing sensitive payloads."""
    level_name = (settings.LOG_LEVEL or "INFO").strip().upper()
    level = getattr(logging, level_name, logging.INFO)

    root_logger = logging.getLogger()
    if not root_logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        formatter = logging.Formatter(
            fmt="%(asctime)s %(levelname)s [req=%(request_id)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%SZ",
        )
        handler.setFormatter(formatter)
        handler.addFilter(RequestIdFilter())
        root_logger.addHandler(handler)
    else:
        for handler in root_logger.handlers:
            if not any(isinstance(f, RequestIdFilter) for f in handler.filters):
                handler.addFilter(RequestIdFilter())
    root_logger.setLevel(level)


def mask_email(email: str | None) -> str:
    """Mask an email address before writing to logs."""
    raw = (email or "").strip()
    if "@" not in raw:
        return "***"
    local, domain = raw.split("@", 1)
    prefix = local[:2] if len(local) > 2 else local[:1]
    return f"{prefix}***@{domain}"


def mask_identifier(value: str | None) -> str:
    """Mask arbitrary username/email identifiers for safe audit logging."""
    raw = (value or "").strip()
    if not raw:
        return "***"
    if "@" in raw:
        return mask_email(raw)
    prefix = raw[:2] if len(raw) > 2 else raw[:1]
    return f"{prefix}***"

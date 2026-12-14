"""Shared input validators for Pydantic schemas and services."""

import re

from app.core.constants import EXPENSE_CATEGORIES, PaymentMode
from app.core.security import validate_password_strength

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,50}$")


def normalize_email(value: str) -> str:
    return value.strip().lower()


def normalize_username(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Username cannot be empty.")
    if not _USERNAME_RE.fullmatch(cleaned):
        raise ValueError(
            "Username must be 3–50 characters and contain only letters, numbers, '.', '_', or '-'."
        )
    return cleaned


def normalize_full_name(value: str) -> str:
    cleaned = " ".join(value.strip().split())
    if not cleaned or len(cleaned) > 255:
        raise ValueError("Full name must be between 1 and 255 characters.")
    return cleaned


def validate_strong_password(value: str) -> str:
    return validate_password_strength(value)


def normalize_category(value: str | None, default: str = "Groceries") -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        return default
    for cat in EXPENSE_CATEGORIES:
        if cat.lower() == cleaned.lower():
            return cat
    return cleaned[:100]


def normalize_payment_mode(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip().upper()
    if not cleaned:
        return None
    allowed = {mode.value for mode in PaymentMode}
    if cleaned not in allowed:
        raise ValueError(f"Invalid payment_mode. Must be one of: {', '.join(sorted(allowed))}.")
    return cleaned

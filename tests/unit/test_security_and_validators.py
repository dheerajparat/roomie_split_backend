"""Unit tests for Argon2id/bcrypt security primitives, JWTs, Decimal math, and validators."""

from datetime import timedelta
import bcrypt
import pytest

from app.core.config import Settings
from app.core.security import (
    create_access_token,
    decode_access_token,
    get_password_hash,
    needs_password_rehash,
    validate_password_strength,
    verify_password,
)
from app.shared.utils import distribute_equal_shares, ensure_utc, parse_category_budgets, round_money
from app.shared.validators import normalize_category, normalize_payment_mode, normalize_username


def test_argon2id_hashing_and_legacy_bcrypt_compatibility():
    argon_hash = get_password_hash("StrongPass1!")
    assert argon_hash.startswith("$argon2id$")
    assert verify_password("StrongPass1!", argon_hash) is True
    assert verify_password("WrongPass1!", argon_hash) is False
    assert needs_password_rehash(argon_hash) is False

    # Existing bcrypt hash verifies cleanly and signals rehash upgrade
    legacy_bcrypt = bcrypt.hashpw(b"LegacyPass1!", bcrypt.gensalt()).decode("utf-8")
    assert verify_password("LegacyPass1!", legacy_bcrypt) is True
    assert verify_password("Wrong", legacy_bcrypt) is False
    assert verify_password("x" * 73, legacy_bcrypt) is False
    assert needs_password_rehash(legacy_bcrypt) is True


def test_password_strength_validator():
    assert validate_password_strength("RoomieSplit2026!") == "RoomieSplit2026!"
    for bad in ("", "   ", "Short1A", "alllowercase1", "ALLUPPERCASE1", "NoNumbersHere!", "password123", "A1" + "a" * 130):
        with pytest.raises(ValueError):
            validate_password_strength(bad)


def test_access_jwt_claims_and_rejection():
    token = create_access_token(subject=42, token_version=3, role="admin")
    payload = decode_access_token(token)
    assert payload is not None
    assert payload["sub"] == "42"
    assert payload["ver"] == 3
    assert payload["role"] == "admin"
    assert payload["type"] == "access"
    assert payload["jti"]

    expired = create_access_token(subject=42, expires_delta=timedelta(seconds=-5))
    assert decode_access_token(expired) is None
    assert decode_access_token("not-a-jwt") is None


def test_decimal_equal_share_distribution():
    shares = distribute_equal_shares(100.00, [1, 2, 3])
    assert shares == [(1, 33.33), (2, 33.33), (3, 33.34)]
    assert round(sum(s for _, s in shares), 2) == 100.00

    assert round_money(12.345) == 12.35
    assert parse_category_budgets('{"Groceries": 4000, "bad": -5}') == {"Groceries": 4000.0}


def test_validators_and_utc_normalization():
    assert normalize_username("  dheeraj_01  ") == "dheeraj_01"
    with pytest.raises(ValueError):
        normalize_username("ab")
    assert normalize_category("groceries") == "Groceries"
    assert normalize_payment_mode("online_upi") == "ONLINE_UPI"
    assert normalize_payment_mode("") is None
    with pytest.raises(ValueError):
        normalize_payment_mode("CRYPTO")

    from datetime import datetime, timezone

    naive = datetime(2026, 12, 1, 10, 0, 0)
    aware = ensure_utc(naive)
    assert aware is not None and aware.tzinfo == timezone.utc


def test_production_cors_rejects_wildcard_credentials():
    prod_settings = Settings(
        SECRET_KEY="a-very-long-production-secret-key-here",
        ENVIRONMENT="production",
        CORS_ORIGINS="*",
    )
    assert prod_settings.cors_origins_list == []
    assert prod_settings.cors_allow_credentials is False

    allowlist_settings = Settings(
        SECRET_KEY="a-very-long-production-secret-key-here",
        ENVIRONMENT="production",
        CORS_ORIGINS="https://app.roomiesplit.com",
    )
    assert allowlist_settings.cors_origins_list == ["https://app.roomiesplit.com"]
    assert allowlist_settings.cors_allow_credentials is True

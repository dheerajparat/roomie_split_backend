"""Unit tests for Decimal financial engine split modes and rounding invariants."""

from decimal import Decimal
import pytest

from app.shared.utils import (
    distribute_equal_shares_decimal,
    distribute_exact_shares_decimal,
    distribute_percentage_shares_decimal,
    distribute_weighted_shares_decimal,
)


def test_equal_split_final_participant_absorbs_remainder():
    shares = distribute_equal_shares_decimal(Decimal("100.00"), [10, 20, 30])
    assert [(u, s) for u, s, _, _ in shares] == [
        (10, Decimal("33.33")),
        (20, Decimal("33.33")),
        (30, Decimal("33.34")),
    ]
    assert sum(s for _, s, _, _ in shares) == Decimal("100.00")


def test_exact_split_validation():
    shares = distribute_exact_shares_decimal(
        Decimal("250.00"), {1: Decimal("100.00"), 2: Decimal("150.00")}
    )
    assert sum(s for _, s, _, _ in shares) == Decimal("250.00")

    with pytest.raises(ValueError):
        distribute_exact_shares_decimal(
            Decimal("250.00"), {1: Decimal("100.00"), 2: Decimal("140.00")}
        )


def test_percentage_split_and_rounding():
    shares = distribute_percentage_shares_decimal(
        Decimal("100.01"),
        {1: Decimal("33.33"), 2: Decimal("33.33"), 3: Decimal("33.34")},
    )
    assert sum(s for _, s, _, _ in shares) == Decimal("100.01")

    with pytest.raises(ValueError):
        distribute_percentage_shares_decimal(
            Decimal("100.00"), {1: Decimal("50.00"), 2: Decimal("40.00")}
        )


def test_weighted_split_and_rounding():
    shares = distribute_weighted_shares_decimal(
        Decimal("1000.00"), {1: Decimal("2"), 2: Decimal("1"), 3: Decimal("1")}
    )
    assert [(u, s) for u, s, _, _ in shares] == [
        (1, Decimal("500.00")),
        (2, Decimal("250.00")),
        (3, Decimal("250.00")),
    ]
    assert sum(s for _, s, _, _ in shares) == Decimal("1000.00")

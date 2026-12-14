"""Shared utility functions for UTC dates, Decimal financial math, and JSON parsing."""

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
from typing import Dict

CENT = Decimal("0.01")


def utc_now() -> datetime:
    """Return timezone-aware current UTC datetime."""
    return datetime.now(timezone.utc)


def ensure_utc(dt: datetime | None) -> datetime | None:
    """Normalize a naive or aware datetime to UTC."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_decimal(value: float | int | Decimal | str | None) -> Decimal:
    """Convert a numeric amount safely to a 2-decimal Decimal using ROUND_HALF_UP."""
    if value is None:
        return Decimal("0.00")
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def round_money(value: float | int | Decimal | None) -> float:
    """Round a monetary amount cleanly using Decimal ROUND_HALF_UP."""
    return float(to_decimal(value))


def distribute_equal_shares(
    total_amount: float | Decimal, participant_ids: list[int]
) -> list[tuple[int, float]]:
    """Backward-compatible wrapper returning (user_id, float_share) tuples."""
    return [
        (uid, float(share))
        for uid, share, _, _ in distribute_equal_shares_decimal(
            to_decimal(total_amount), participant_ids
        )
    ]


def distribute_equal_shares_decimal(
    total_amount: Decimal, participant_ids: list[int]
) -> list[tuple[int, Decimal, Decimal | None, Decimal | None]]:
    """Split total_amount equally in Decimal; final participant absorbs rounding remainder."""
    if not participant_ids:
        return []
    total = to_decimal(total_amount)
    count = len(participant_ids)
    base_share = (total / Decimal(count)).quantize(CENT, rounding=ROUND_HALF_UP)
    running = Decimal("0.00")
    results: list[tuple[int, Decimal, Decimal | None, Decimal | None]] = []
    for idx, uid in enumerate(participant_ids):
        if idx == count - 1:
            share = total - running
        else:
            share = base_share
            running += share
        results.append((uid, share, None, None))
    return results


def distribute_exact_shares_decimal(
    total_amount: Decimal, exact_map: dict[int, Decimal]
) -> list[tuple[int, Decimal, Decimal | None, Decimal | None]]:
    """Validate and distribute exact participant shares summing exactly to total_amount."""
    total = to_decimal(total_amount)
    if not exact_map:
        raise ValueError("Exact split requires at least one participant.")
    results: list[tuple[int, Decimal, Decimal | None, Decimal | None]] = []
    running = Decimal("0.00")
    for uid, raw_amt in exact_map.items():
        amt = to_decimal(raw_amt)
        if amt < Decimal("0.00"):
            raise ValueError("Participant share cannot be negative.")
        running += amt
        results.append((uid, amt, None, None))
    if running != total:
        raise ValueError(
            f"Exact split shares ({running}) must sum exactly to expense amount ({total})."
        )
    return results


def distribute_percentage_shares_decimal(
    total_amount: Decimal, pct_map: dict[int, Decimal]
) -> list[tuple[int, Decimal, Decimal | None, Decimal | None]]:
    """Split total_amount by percentages summing to 100.00; final participant absorbs rounding diff."""
    total = to_decimal(total_amount)
    if not pct_map:
        raise ValueError("Percentage split requires at least one participant.")
    total_pct = Decimal("0.00")
    cleaned: list[tuple[int, Decimal]] = []
    for uid, raw_pct in pct_map.items():
        pct = to_decimal(raw_pct)
        if pct < Decimal("0.00"):
            raise ValueError("Percentage cannot be negative.")
        total_pct += pct
        cleaned.append((uid, pct))
    if total_pct != Decimal("100.00"):
        raise ValueError(f"Percentages must sum to 100.00 (got {total_pct}).")

    running = Decimal("0.00")
    results: list[tuple[int, Decimal, Decimal | None, Decimal | None]] = []
    for idx, (uid, pct) in enumerate(cleaned):
        if idx == len(cleaned) - 1:
            share = total - running
        else:
            share = (total * pct / Decimal("100.00")).quantize(
                CENT, rounding=ROUND_HALF_UP
            )
            running += share
        results.append((uid, share, pct, None))
    return results


def distribute_weighted_shares_decimal(
    total_amount: Decimal, weight_map: dict[int, Decimal]
) -> list[tuple[int, Decimal, Decimal | None, Decimal | None]]:
    """Split total_amount by positive weights; final participant absorbs rounding diff."""
    total = to_decimal(total_amount)
    if not weight_map:
        raise ValueError("Weighted split requires at least one participant.")
    cleaned: list[tuple[int, Decimal]] = []
    total_weight = Decimal("0.00")
    for uid, raw_w in weight_map.items():
        w = to_decimal(raw_w)
        if w <= Decimal("0.00"):
            raise ValueError("Weights must be greater than zero.")
        total_weight += w
        cleaned.append((uid, w))
    if total_weight <= Decimal("0.00"):
        raise ValueError("Total weight must be positive.")

    running = Decimal("0.00")
    results: list[tuple[int, Decimal, Decimal | None, Decimal | None]] = []
    for idx, (uid, w) in enumerate(cleaned):
        if idx == len(cleaned) - 1:
            share = total - running
        else:
            share = (total * w / total_weight).quantize(CENT, rounding=ROUND_HALF_UP)
            running += share
        results.append((uid, share, None, w))
    return results


def parse_category_budgets(raw: str | None) -> Dict[str, float]:
    """Parse JSON category budget dictionary safely."""
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return {
                str(k): round_money(v)
                for k, v in parsed.items()
                if isinstance(v, (int, float)) and float(v) >= 0
            }
    except (ValueError, TypeError):
        pass
    return {}

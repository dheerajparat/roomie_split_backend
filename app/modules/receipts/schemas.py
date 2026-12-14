"""Pydantic schemas for receipt analysis."""

from datetime import date
from typing import Optional

from pydantic import BaseModel, Field


class ReceiptAnalysis(BaseModel):
    """Normalized fields returned by the receipt/PDF analyzer."""

    title: Optional[str] = None
    amount: Optional[float] = None
    category: Optional[str] = None
    expense_date: Optional[date] = None
    description: Optional[str] = None
    raw_text: str = ""
    detected_items: list[str] = Field(default_factory=list)
    confidence: float = 0.0
    provider: str = "rules"
    warning: Optional[str] = None
    language: Optional[str] = None
    paid_by_name: Optional[str] = None
    split_with_names: list[str] = Field(default_factory=list)
    receipt_hash: Optional[str] = None
    duplicate_detected: bool = False
    duplicate_expense_id: Optional[int] = None

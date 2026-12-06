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


class AiDailySummary(BaseModel):
    room_id: int
    summary_date: date
    language: str = "en"
    total_amount: float = 0.0
    expense_count: int = 0
    by_category: dict[str, float] = Field(default_factory=dict)
    summary: str
    highlights: list[str] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)
    provider: str = "rules"
    warning: Optional[str] = None
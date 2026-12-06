from datetime import date
from typing import Any, Literal, Optional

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


class AiChatMessage(BaseModel):
    role: Literal["user", "assistant"] = "user"
    content: str = Field(min_length=1, max_length=4000)


class AiExpenseDraft(BaseModel):
    title: Optional[str] = None
    amount: Optional[float] = None
    category: Optional[str] = None
    expense_date: Optional[date] = None
    description: Optional[str] = None
    paid_by_id: Optional[int] = None
    split_user_ids: list[int] = Field(default_factory=list)
    paid_by_name: Optional[str] = None
    split_with_names: list[str] = Field(default_factory=list)


class AiPendingAction(BaseModel):
    action_type: Literal[
        "delete_expense",
        "update_expense",
        "set_budget",
        "record_settlement",
        "verify_settlement",
    ]
    target_id: Optional[int] = None
    summary: str
    payload: dict[str, Any] = Field(default_factory=dict)


class AiChatRequest(BaseModel):
    room_id: int
    message: str = Field(min_length=1, max_length=4000)
    language: str = Field(default="auto", max_length=16)
    history: list[AiChatMessage] = Field(default_factory=list, max_length=50)
    draft: Optional[AiExpenseDraft] = None
    pending_action: Optional[AiPendingAction] = None
    confirm: bool = False


class AiChatResponse(BaseModel):
    reply: str
    intent: Literal[
        "answer",
        "create_expense",
        "needs_details",
        "duplicate_warning",
        "confirm_action",
        "action_completed",
        "expense_saved",
    ] = "answer"
    missing_fields: list[str] = Field(default_factory=list)
    draft: Optional[AiExpenseDraft] = None
    pending_action: Optional[AiPendingAction] = None
    duplicate_expense_id: Optional[int] = None
    duplicate_message: Optional[str] = None
    export_data: Optional[str] = None
    share_text: Optional[str] = None
    provider: str = "rules"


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

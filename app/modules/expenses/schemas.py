"""Pydantic schemas for expenses, multi-payer splits, attachments, comments, disputes, templates, and recurring rules."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.constants import RecurringFrequency, SplitType
from app.modules.users.schemas import UserOut
from app.shared.validators import normalize_category


class ExpensePayerIn(BaseModel):
    user_id: int = Field(..., gt=0)
    paid_amount: Decimal = Field(..., gt=0, le=Decimal("100000000"))


class ExpensePayerOut(BaseModel):
    id: int
    user_id: int
    user: UserOut
    paid_amount: float

    model_config = ConfigDict(from_attributes=True)


class ExpenseSplitOut(BaseModel):
    id: int
    user_id: int
    user: UserOut
    share_amount: float
    percentage: Optional[float] = None
    weight: Optional[float] = None

    model_config = ConfigDict(from_attributes=True)


class ExpenseCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=255, description="Item or expense title")
    description: Optional[str] = Field(default=None, max_length=2000)
    amount: float = Field(..., gt=0, le=100_000_000, description="Expense cost in currency")
    category: str = Field(default="Groceries", max_length=100)
    expense_date: Optional[date] = Field(default=None)
    paid_by_id: Optional[int] = Field(default=None, gt=0)
    split_user_ids: Optional[List[int]] = Field(default=None)
    excluded_user_ids: Optional[List[int]] = Field(default=None)

    split_type: str = Field(default=SplitType.EQUAL.value)
    exact_splits: Optional[Dict[int, float]] = Field(default=None)
    percentage_splits: Optional[Dict[int, float]] = Field(default=None)
    weighted_splits: Optional[Dict[int, float]] = Field(default=None)
    payers: Optional[List[ExpensePayerIn]] = Field(default=None)

    currency: str = Field(default="INR", min_length=3, max_length=10)
    exchange_rate: float = Field(default=1.0, gt=0, le=100_000)
    receipt_hash: Optional[str] = Field(default=None, max_length=64)

    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Expense title cannot be empty.")
        return cleaned

    @field_validator("category")
    @classmethod
    def clean_category(cls, value: str) -> str:
        return normalize_category(value, default="Groceries")

    @field_validator("split_type")
    @classmethod
    def validate_split_type(cls, value: str) -> str:
        upper = value.strip().upper()
        allowed = {s.value for s in SplitType}
        if upper not in allowed:
            raise ValueError(f"split_type must be one of: {', '.join(sorted(allowed))}")
        return upper

    @field_validator("currency")
    @classmethod
    def clean_currency(cls, value: str) -> str:
        return value.strip().upper()


class ExpenseUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=255)
    description: Optional[str] = Field(default=None, max_length=2000)
    amount: Optional[float] = Field(default=None, gt=0, le=100_000_000)
    category: Optional[str] = Field(default=None, max_length=100)
    expense_date: Optional[date] = None
    paid_by_id: Optional[int] = Field(default=None, gt=0)
    split_user_ids: Optional[List[int]] = None
    excluded_user_ids: Optional[List[int]] = None
    split_type: Optional[str] = None
    exact_splits: Optional[Dict[int, float]] = None
    percentage_splits: Optional[Dict[int, float]] = None
    weighted_splits: Optional[Dict[int, float]] = None
    payers: Optional[List[ExpensePayerIn]] = None
    currency: Optional[str] = Field(default=None, min_length=3, max_length=10)
    exchange_rate: Optional[float] = Field(default=None, gt=0, le=100_000)


class ExpenseOut(BaseModel):
    id: int
    room_id: int
    title: str
    description: Optional[str]
    amount: float
    category: str
    expense_date: date
    paid_by_id: int
    paid_by: UserOut
    split_type: str = SplitType.EQUAL.value
    currency: str = "INR"
    exchange_rate: float = 1.0
    base_amount: Optional[float] = None
    approval_status: str = "APPROVED"
    created_at: datetime
    splits: List[ExpenseSplitOut] = []
    payers: List[ExpensePayerOut] = []

    model_config = ConfigDict(from_attributes=True)


class ExpenseCommentCreate(BaseModel):
    body: str = Field(..., min_length=1, max_length=2000)


class ExpenseCommentOut(BaseModel):
    id: int
    expense_id: int
    user_id: int
    user: UserOut
    body: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ExpenseAttachmentOut(BaseModel):
    id: int
    expense_id: int
    uploaded_by_id: int
    filename: str
    content_type: str
    file_size: int
    sha256_hash: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ExpenseHistoryOut(BaseModel):
    id: int
    expense_id: int
    changed_by_id: int
    action: str
    previous_data_json: Optional[str] = None
    new_data_json: Optional[str] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ExpenseDisputeCreate(BaseModel):
    reason: str = Field(..., min_length=3, max_length=2000)


class ExpenseDisputeResolve(BaseModel):
    status: str = Field(..., pattern="^(RESOLVED|DISMISSED)$")
    resolution_notes: Optional[str] = Field(default=None, max_length=2000)


class ExpenseDisputeOut(BaseModel):
    id: int
    expense_id: int
    raised_by_id: int
    reason: str
    status: str
    resolution_notes: Optional[str] = None
    resolved_by_id: Optional[int] = None
    created_at: datetime
    resolved_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class SplitTemplateCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    split_type: str = Field(default=SplitType.EQUAL.value)
    config: Dict[str, Any] = Field(default_factory=dict)


class SplitTemplateOut(BaseModel):
    id: int
    room_id: int
    created_by_id: int
    name: str
    split_type: str
    config_json: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class RecurringExpenseCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = Field(default=None, max_length=2000)
    amount: float = Field(..., gt=0, le=100_000_000)
    category: str = Field(default="Utilities", max_length=100)
    paid_by_id: Optional[int] = Field(default=None, gt=0)
    frequency: str = Field(default=RecurringFrequency.MONTHLY.value)
    interval_days: Optional[int] = Field(default=None, ge=1, le=3650)
    split_type: str = Field(default=SplitType.EQUAL.value)
    split_config: Dict[str, Any] = Field(default_factory=dict)
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    auto_create_mode: str = Field(default="EXPENSE", pattern="^(EXPENSE|DRAFT)$")

    @field_validator("frequency")
    @classmethod
    def validate_freq(cls, value: str) -> str:
        upper = value.strip().upper()
        if upper not in {f.value for f in RecurringFrequency}:
            raise ValueError("Invalid recurring frequency.")
        return upper


class RecurringExpenseOut(BaseModel):
    id: int
    room_id: int
    created_by_id: int
    paid_by_id: int
    title: str
    description: Optional[str] = None
    amount: float
    category: str
    frequency: str
    interval_days: Optional[int] = None
    split_type: str
    start_date: date
    end_date: Optional[date] = None
    next_run_date: date
    is_paused: bool
    auto_create_mode: str
    last_generated_for_date: Optional[date] = None
    failure_count: int = 0
    last_error: Optional[str] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)

"""Pydantic schemas for room budgets, member budgets, history, and utilization."""

from datetime import datetime
from typing import Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RoomBudgetUpdate(BaseModel):
    monthly_budget: Optional[float] = Field(default=None, ge=0, le=100_000_000)
    category_budgets: Optional[Dict[str, float]] = None

    @field_validator("category_budgets")
    @classmethod
    def validate_category_budgets(
        cls, value: Optional[Dict[str, float]]
    ) -> Optional[Dict[str, float]]:
        if value is None:
            return None
        if len(value) > 30:
            raise ValueError("Cannot configure more than 30 category budgets.")
        cleaned: Dict[str, float] = {}
        for k, v in value.items():
            key = str(k).strip()[:100]
            if not key:
                raise ValueError("Budget category name cannot be empty.")
            if v is None or float(v) < 0:
                raise ValueError(f"Budget for '{key}' must be non-negative.")
            cleaned[key] = round(float(v), 2)
        return cleaned


class MemberBudgetUpdate(BaseModel):
    member_budget: float = Field(..., ge=0, le=100_000_000)


class RoomBudgetOut(BaseModel):
    room_id: int
    monthly_budget: Optional[float] = None
    category_budgets: Dict[str, float] = Field(default_factory=dict)


class BudgetHistoryOut(BaseModel):
    id: int
    room_id: int
    changed_by_id: int
    monthly_budget: Optional[float] = None
    category_budgets_json: Optional[str] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class CategoryBudgetStatus(BaseModel):
    category: str
    budget: float
    spent: float
    remaining: float
    used_percent: float
    exceeded: bool


class BudgetUtilizationOut(BaseModel):
    room_id: int
    month: str
    monthly_budget: Optional[float] = None
    spent_this_month: float
    spent_last_month: float
    remaining: Optional[float] = None
    used_percent: Optional[float] = None
    exceeded: bool = False
    member_budget: Optional[float] = None
    member_share_this_month: float = 0.0
    categories: List[CategoryBudgetStatus] = []
    alerts: List[str] = []

"""Pydantic schemas for room analytics."""

from typing import Dict, List, Optional

from pydantic import BaseModel


class CategoryBreakdownItem(BaseModel):
    category: str
    amount: float
    count: int
    share_percent: float


class MonthlyTrendItem(BaseModel):
    month: str
    total: float
    count: int


class SpenderBreakdownItem(BaseModel):
    user_id: int
    full_name: str
    total_paid: float
    expense_count: int


class RoomAnalyticsSummary(BaseModel):
    room_id: int
    total_spent: float
    expense_count: int
    this_month_spent: float
    last_month_spent: float
    monthly_budget: Optional[float] = None
    budget_used_percent: Optional[float] = None
    categories: List[CategoryBreakdownItem]
    monthly_trend: List[MonthlyTrendItem]
    top_spenders: List[SpenderBreakdownItem]
    category_budgets: Dict[str, float]

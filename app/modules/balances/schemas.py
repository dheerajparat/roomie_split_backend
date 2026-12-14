"""Pydantic schemas for room balances and debt simplification."""

from typing import List

from pydantic import BaseModel

from app.modules.users.schemas import UserOut


class MemberBalance(BaseModel):
    user_id: int
    user: UserOut
    total_paid: float
    total_share: float
    net_balance: float  # Positive: is owed money; Negative: owes money


class DebtTransaction(BaseModel):
    from_user: UserOut
    to_user: UserOut
    amount: float


class BalanceSummary(BaseModel):
    room_id: int
    total_room_expenses: float
    member_balances: List[MemberBalance]
    suggested_settlements: List[DebtTransaction]

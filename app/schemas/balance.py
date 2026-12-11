from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, Field, ConfigDict
from app.schemas.user import UserOut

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

class SettlementCreate(BaseModel):
    receiver_id: int
    amount: float = Field(..., gt=0)
    notes: Optional[str] = None
    payment_mode: Optional[str] = None  # ONLINE_UPI or OFFLINE_CASH


class SettlementDenyIn(BaseModel):
    reason: Optional[str] = None


class SettlementOut(BaseModel):
    id: int
    room_id: int
    payer_id: int
    payer: UserOut
    receiver_id: int
    receiver: UserOut
    amount: float
    settled_at: datetime
    notes: Optional[str]
    status: str = "PENDING"
    payment_mode: Optional[str] = None
    denied_reason: Optional[str] = None
    is_verified: bool = False
    verified_by_id: Optional[int] = None
    verified_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)

class SettlementNotificationOut(BaseModel):
    settlement_id: int
    room_id: int
    room_name: str
    payer: UserOut
    receiver: Optional[UserOut] = None
    amount: float
    settled_at: datetime
    notes: Optional[str] = None
    status: str = "PENDING"
    payment_mode: Optional[str] = None
    denied_reason: Optional[str] = None

class SettlementVerifyOut(BaseModel):
    id: int
    status: str = "APPROVED"
    is_verified: bool
    verified_by_id: int
    verified_at: datetime
    denied_reason: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)

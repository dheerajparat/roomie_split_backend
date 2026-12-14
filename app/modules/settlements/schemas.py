"""Pydantic schemas for settlements."""

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.constants import SettlementStatus
from app.modules.users.schemas import UserOut
from app.shared.validators import normalize_payment_mode


class SettlementCreate(BaseModel):
    receiver_id: int = Field(..., gt=0)
    amount: float = Field(..., gt=0, le=100_000_000)
    notes: Optional[str] = Field(default=None, max_length=255)
    payment_mode: Optional[str] = Field(default=None, max_length=20)
    payment_reference_id: Optional[str] = Field(default=None, max_length=100)
    receipt_url: Optional[str] = Field(default=None, max_length=500)

    @field_validator("payment_mode")
    @classmethod
    def validate_mode(cls, value: Optional[str]) -> Optional[str]:
        return normalize_payment_mode(value)


class SettlementDenyIn(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=255)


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
    status: str = SettlementStatus.PENDING.value
    payment_mode: Optional[str] = None
    payment_reference_id: Optional[str] = None
    receipt_url: Optional[str] = None
    denied_reason: Optional[str] = None
    is_verified: bool = False
    verified_by_id: Optional[int] = None
    verified_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class SettlementVerifyOut(BaseModel):
    id: int
    status: str = SettlementStatus.APPROVED.value
    is_verified: bool
    verified_by_id: int
    verified_at: datetime
    denied_reason: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)

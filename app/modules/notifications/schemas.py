"""Pydantic schemas for notifications, preferences, and device tokens."""

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.modules.rooms.schemas import RoomInvitationOut
from app.modules.users.schemas import UserOut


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


class InAppNotificationOut(BaseModel):
    id: int
    user_id: int
    room_id: Optional[int] = None
    category: str
    title: str
    body: str
    payload_json: Optional[str] = None
    is_read: bool
    read_at: Optional[datetime] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class NotificationPreferenceOut(BaseModel):
    expense_alerts: bool = True
    settlement_alerts: bool = True
    budget_alerts: bool = True
    invite_alerts: bool = True
    push_enabled: bool = True

    model_config = ConfigDict(from_attributes=True)


class NotificationPreferenceUpdate(BaseModel):
    expense_alerts: Optional[bool] = None
    settlement_alerts: Optional[bool] = None
    budget_alerts: Optional[bool] = None
    invite_alerts: Optional[bool] = None
    push_enabled: Optional[bool] = None


class DeviceTokenRegister(BaseModel):
    token: str = Field(..., min_length=10, max_length=512)
    platform: str = Field(default="android", pattern="^(android|ios|web)$")


class DeviceTokenOut(BaseModel):
    id: int
    platform: str
    is_active: bool
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class NotificationsFeedOut(BaseModel):
    pending_invitations: List[RoomInvitationOut]
    pending_settlements: List[SettlementNotificationOut]
    denied_settlements: List[SettlementNotificationOut]
    in_app_notifications: List[InAppNotificationOut] = []
    total_unread: int

"""Pydantic schemas for rooms, memberships, settings, roles, and join requests."""

from datetime import datetime
from typing import Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.constants import RoomRole, SplitType
from app.modules.budgets.schemas import RoomBudgetOut, RoomBudgetUpdate  # noqa: F401
from app.modules.users.schemas import UserOut


class RoomCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = Field(default=None, max_length=1000)
    monthly_budget: Optional[float] = Field(default=None, ge=0, le=100_000_000)
    currency: str = Field(default="INR", min_length=3, max_length=10)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Room name cannot be empty.")
        return cleaned


class RoomSettingsUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=255)
    description: Optional[str] = Field(default=None, max_length=1000)
    currency: Optional[str] = Field(default=None, min_length=3, max_length=10)
    default_split_mode: Optional[str] = None
    allow_member_invites: Optional[bool] = None
    require_expense_approval: Optional[bool] = None

    @field_validator("default_split_mode")
    @classmethod
    def validate_split_mode(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        upper = value.strip().upper()
        if upper not in {s.value for s in SplitType}:
            raise ValueError("Invalid default_split_mode.")
        return upper


class RoomMembershipOut(BaseModel):
    id: int
    user_id: int
    user: UserOut
    status: str
    role: str = RoomRole.MEMBER.value
    member_budget: Optional[float] = None
    created_at: datetime
    responded_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class RoomOut(BaseModel):
    id: int
    name: str
    description: Optional[str]
    room_code: Optional[str]
    created_by_id: int
    created_at: datetime
    total_members: int = 0
    my_status: Optional[str] = None
    my_role: Optional[str] = None
    is_archived: bool = False
    currency: str = "INR"
    default_split_mode: str = "EQUAL"
    allow_member_invites: bool = True
    require_expense_approval: bool = False
    monthly_budget: Optional[float] = None
    category_budgets: Dict[str, float] = Field(default_factory=dict)

    model_config = ConfigDict(from_attributes=True)


class RoomDetailOut(RoomOut):
    memberships: List[RoomMembershipOut] = []


class RoomInviteRequest(BaseModel):
    username_or_email: str = Field(..., min_length=1, max_length=255)


class RoomInvitationOut(BaseModel):
    membership_id: int
    room_id: int
    room_name: str
    room_description: Optional[str]
    invited_by: UserOut
    expires_at: Optional[datetime] = None
    created_at: datetime


class InvitationResponse(BaseModel):
    action: str  # "ACCEPT" or "REJECT"


class RoomRoleUpdate(BaseModel):
    role: str = Field(..., pattern="^(ADMIN|MEMBER)$")


class OwnershipTransferRequest(BaseModel):
    new_owner_id: int = Field(..., gt=0)


class RoomJoinByCodeRequest(BaseModel):
    room_code: str = Field(..., min_length=4, max_length=20)
    message: Optional[str] = Field(default=None, max_length=255)


class RoomJoinRequestOut(BaseModel):
    id: int
    room_id: int
    user_id: int
    user: UserOut
    status: str
    message: Optional[str] = None
    created_at: datetime
    reviewed_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)

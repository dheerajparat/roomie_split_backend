"""Room, RoomMembership, and RoomJoinRequest ORM models."""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from app.core.constants import JoinRequestStatus, MembershipStatus, RoomRole
from app.db.base import Base


class Room(Base):
    __tablename__ = "rooms"
    __table_args__ = (
        CheckConstraint(
            "monthly_budget IS NULL OR monthly_budget >= 0",
            name="ck_rooms_monthly_budget_nonneg",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    room_code = Column(String(20), unique=True, index=True, nullable=True)
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    monthly_budget = Column(Numeric(12, 2), nullable=True)
    category_budgets_json = Column(Text, nullable=True)

    currency = Column(String(10), nullable=False, default="INR")
    default_split_mode = Column(String(20), nullable=False, default="EQUAL")
    allow_member_invites = Column(Boolean, nullable=False, default=True)
    require_expense_approval = Column(Boolean, nullable=False, default=False)
    is_archived = Column(Boolean, nullable=False, default=False, index=True)
    archived_at = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    # Relationships
    creator = relationship("User", back_populates="created_rooms", foreign_keys=[created_by_id])
    memberships = relationship("RoomMembership", back_populates="room", cascade="all, delete-orphan")
    join_requests = relationship("RoomJoinRequest", back_populates="room", cascade="all, delete-orphan")
    expenses = relationship("Expense", back_populates="room", cascade="all, delete-orphan")
    settlements = relationship("Settlement", back_populates="room", cascade="all, delete-orphan")


class RoomMembership(Base):
    __tablename__ = "room_memberships"
    __table_args__ = (
        UniqueConstraint("room_id", "user_id", name="uq_room_membership_room_user"),
        Index("ix_room_memberships_room_status", "room_id", "status"),
        Index("ix_room_memberships_user_status", "user_id", "status"),
        CheckConstraint(
            "member_budget IS NULL OR member_budget >= 0",
            name="ck_room_memberships_member_budget_nonneg",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    room_id = Column(Integer, ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    status = Column(String(20), default=MembershipStatus.PENDING.value, nullable=False)
    role = Column(String(20), default=RoomRole.MEMBER.value, nullable=False)
    member_budget = Column(Numeric(12, 2), nullable=True)
    invited_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    responded_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    # Relationships
    room = relationship("Room", back_populates="memberships")
    user = relationship("User", back_populates="memberships", foreign_keys=[user_id])
    inviter = relationship("User", foreign_keys=[invited_by_id])


class RoomJoinRequest(Base):
    __tablename__ = "room_join_requests"
    __table_args__ = (
        Index("ix_room_join_requests_room_status", "room_id", "status"),
    )

    id = Column(Integer, primary_key=True, index=True)
    room_id = Column(Integer, ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(String(20), default=JoinRequestStatus.PENDING.value, nullable=False)
    message = Column(String(255), nullable=True)
    reviewed_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    reviewed_at = Column(DateTime(timezone=True), nullable=True)

    room = relationship("Room", back_populates="join_requests")
    user = relationship("User", foreign_keys=[user_id])
    reviewer = relationship("User", foreign_keys=[reviewed_by_id])

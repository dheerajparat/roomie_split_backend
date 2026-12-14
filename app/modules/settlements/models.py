"""Settlement ORM model with state machine, payment reference, and receipts."""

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
)
from sqlalchemy.orm import relationship

from app.core.constants import SettlementStatus
from app.db.base import Base


class Settlement(Base):
    __tablename__ = "settlements"
    __table_args__ = (
        Index("ix_settlements_room_status", "room_id", "status"),
        Index("ix_settlements_receiver_status", "receiver_id", "status"),
        Index("ix_settlements_payer_status", "payer_id", "status"),
        CheckConstraint("amount > 0", name="ck_settlements_amount_pos"),
        CheckConstraint("payer_id != receiver_id", name="ck_settlements_no_self"),
    )

    id = Column(Integer, primary_key=True, index=True)
    room_id = Column(Integer, ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False)
    payer_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    receiver_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    amount = Column(Numeric(12, 2), nullable=False)
    settled_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    notes = Column(String(255), nullable=True)

    status = Column(String(20), default=SettlementStatus.PENDING.value, nullable=False)
    payment_mode = Column(String(20), nullable=True)
    payment_reference_id = Column(String(100), nullable=True)
    receipt_url = Column(String(500), nullable=True)
    denied_reason = Column(String(255), nullable=True)
    is_verified = Column(Boolean, default=False, nullable=False)
    verified_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    verified_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    # Relationships
    room = relationship("Room", back_populates="settlements")
    payer = relationship("User", foreign_keys=[payer_id])
    receiver = relationship("User", foreign_keys=[receiver_id])
    verifier = relationship("User", foreign_keys=[verified_by_id])

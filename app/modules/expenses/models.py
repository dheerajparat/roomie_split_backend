"""Expense, Split, Payer, Attachment, Comment, History, Dispute, Template, and Recurring ORM models."""

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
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

from app.core.constants import DisputeStatus, ExpenseApprovalStatus, SplitType
from app.db.base import Base


class Expense(Base):
    __tablename__ = "expenses"
    __table_args__ = (
        Index("ix_expenses_room_date", "room_id", "expense_date"),
        Index("ix_expenses_room_category", "room_id", "category"),
        Index("ix_expenses_paid_by", "paid_by_id"),
        Index("ix_expenses_receipt_hash", "receipt_hash"),
        CheckConstraint("amount > 0", name="ck_expenses_amount_pos"),
        CheckConstraint("exchange_rate > 0", name="ck_expenses_exchange_rate_pos"),
    )

    id = Column(Integer, primary_key=True, index=True)
    room_id = Column(Integer, ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False)
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    amount = Column(Numeric(12, 2), nullable=False)
    category = Column(String(100), default="Groceries", nullable=False)
    expense_date = Column(Date, default=lambda: datetime.now(timezone.utc).date(), nullable=False)
    paid_by_id = Column(Integer, ForeignKey("users.id"), nullable=False)

    split_type = Column(String(20), nullable=False, default=SplitType.EQUAL.value)
    currency = Column(String(10), nullable=False, default="INR")
    exchange_rate = Column(Numeric(12, 6), nullable=False, default=Decimal("1.000000"))
    base_amount = Column(Numeric(12, 2), nullable=True)

    approval_status = Column(
        String(20), nullable=False, default=ExpenseApprovalStatus.APPROVED.value
    )
    approved_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    receipt_hash = Column(String(64), nullable=True)

    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    # Relationships
    room = relationship("Room", back_populates="expenses")
    payer = relationship("User", back_populates="paid_expenses", foreign_keys=[paid_by_id])
    approver = relationship("User", foreign_keys=[approved_by_id])
    splits = relationship("ExpenseSplit", back_populates="expense", cascade="all, delete-orphan")
    payers = relationship("ExpensePayer", back_populates="expense", cascade="all, delete-orphan")
    attachments = relationship("ExpenseAttachment", back_populates="expense", cascade="all, delete-orphan")
    comments = relationship("ExpenseComment", back_populates="expense", cascade="all, delete-orphan")
    history = relationship("ExpenseHistory", back_populates="expense", cascade="all, delete-orphan")
    disputes = relationship("ExpenseDispute", back_populates="expense", cascade="all, delete-orphan")


class ExpenseSplit(Base):
    __tablename__ = "expense_splits"
    __table_args__ = (
        UniqueConstraint("expense_id", "user_id", name="uq_expense_split_expense_user"),
        Index("ix_expense_splits_user", "user_id"),
        CheckConstraint("share_amount >= 0", name="ck_expense_splits_share_nonneg"),
    )

    id = Column(Integer, primary_key=True, index=True)
    expense_id = Column(Integer, ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    share_amount = Column(Numeric(12, 2), nullable=False)
    percentage = Column(Numeric(6, 2), nullable=True)
    weight = Column(Numeric(8, 2), nullable=True)

    # Relationships
    expense = relationship("Expense", back_populates="splits")
    user = relationship("User", back_populates="splits", foreign_keys=[user_id])


class ExpensePayer(Base):
    __tablename__ = "expense_payers"
    __table_args__ = (
        UniqueConstraint("expense_id", "user_id", name="uq_expense_payer_expense_user"),
        Index("ix_expense_payers_user", "user_id"),
        CheckConstraint("paid_amount > 0", name="ck_expense_payers_amount_pos"),
    )

    id = Column(Integer, primary_key=True, index=True)
    expense_id = Column(Integer, ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    paid_amount = Column(Numeric(12, 2), nullable=False)

    expense = relationship("Expense", back_populates="payers")
    user = relationship("User", foreign_keys=[user_id])


class ExpenseAttachment(Base):
    __tablename__ = "expense_attachments"

    id = Column(Integer, primary_key=True, index=True)
    expense_id = Column(Integer, ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False, index=True)
    uploaded_by_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    filename = Column(String(255), nullable=False)
    content_type = Column(String(100), nullable=False)
    file_size = Column(Integer, nullable=False)
    sha256_hash = Column(String(64), nullable=False, index=True)
    storage_path = Column(String(500), nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    expense = relationship("Expense", back_populates="attachments")
    uploader = relationship("User", foreign_keys=[uploaded_by_id])


class ExpenseComment(Base):
    __tablename__ = "expense_comments"

    id = Column(Integer, primary_key=True, index=True)
    expense_id = Column(Integer, ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    body = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    expense = relationship("Expense", back_populates="comments")
    user = relationship("User", foreign_keys=[user_id])


class ExpenseHistory(Base):
    __tablename__ = "expense_histories"

    id = Column(Integer, primary_key=True, index=True)
    expense_id = Column(Integer, ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False, index=True)
    changed_by_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    action = Column(String(30), nullable=False)
    previous_data_json = Column(Text, nullable=True)
    new_data_json = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    expense = relationship("Expense", back_populates="history")
    changed_by = relationship("User", foreign_keys=[changed_by_id])


class ExpenseDispute(Base):
    __tablename__ = "expense_disputes"

    id = Column(Integer, primary_key=True, index=True)
    expense_id = Column(Integer, ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False, index=True)
    raised_by_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    reason = Column(Text, nullable=False)
    status = Column(String(20), nullable=False, default=DisputeStatus.OPEN.value)
    resolution_notes = Column(Text, nullable=True)
    resolved_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    resolved_at = Column(DateTime(timezone=True), nullable=True)

    expense = relationship("Expense", back_populates="disputes")
    raised_by = relationship("User", foreign_keys=[raised_by_id])
    resolved_by = relationship("User", foreign_keys=[resolved_by_id])


class SplitTemplate(Base):
    __tablename__ = "split_templates"

    id = Column(Integer, primary_key=True, index=True)
    room_id = Column(Integer, ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False, index=True)
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    name = Column(String(100), nullable=False)
    split_type = Column(String(20), nullable=False, default=SplitType.EQUAL.value)
    config_json = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


class RecurringExpense(Base):
    __tablename__ = "recurring_expenses"
    __table_args__ = (
        Index("ix_recurring_expenses_room_next_run", "room_id", "next_run_date", "is_paused"),
        CheckConstraint("amount > 0", name="ck_recurring_expenses_amount_pos"),
    )

    id = Column(Integer, primary_key=True, index=True)
    room_id = Column(Integer, ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False)
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    paid_by_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    amount = Column(Numeric(12, 2), nullable=False)
    category = Column(String(100), nullable=False, default="Utilities")
    frequency = Column(String(20), nullable=False, default="MONTHLY")
    interval_days = Column(Integer, nullable=True)
    split_type = Column(String(20), nullable=False, default=SplitType.EQUAL.value)
    split_config_json = Column(Text, nullable=True)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=True)
    next_run_date = Column(Date, nullable=False)
    is_paused = Column(Boolean, nullable=False, default=False)
    auto_create_mode = Column(String(20), nullable=False, default="EXPENSE")
    last_run_at = Column(DateTime(timezone=True), nullable=True)
    last_generated_for_date = Column(Date, nullable=True)
    failure_count = Column(Integer, nullable=False, default=0)
    last_error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

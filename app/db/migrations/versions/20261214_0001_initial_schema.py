"""Baseline idempotent schema migration (users, auth tokens, rooms, expenses, settlements).

Revision ID: 20261214_0001
Revises:
Create Date: 2026-12-14
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision: str = "20261214_0001"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _ensure_column(table: str, col_name: str, column: sa.Column) -> None:
    bind = op.get_bind()
    insp = inspect(bind)
    if table in insp.get_table_names():
        cols = {c["name"] for c in insp.get_columns(table)}
        if col_name not in cols:
            op.add_column(table, column)


def upgrade() -> None:
    bind = op.get_bind()
    insp = inspect(bind)
    tables = set(insp.get_table_names())

    if "users" not in tables:
        op.create_table(
            "users",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("email", sa.String(255), nullable=False, unique=True),
            sa.Column("username", sa.String(100), nullable=False, unique=True),
            sa.Column("full_name", sa.String(255), nullable=False),
            sa.Column("hashed_password", sa.String(255), nullable=False),
            sa.Column("role", sa.String(20), nullable=False, server_default="user"),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("email_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("email_verification_token_hash", sa.String(64), nullable=True),
            sa.Column("email_verification_expires_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("token_version", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("upi_id", sa.String(100), nullable=True),
            sa.Column("phone_number", sa.String(20), nullable=True),
            sa.Column("upi_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("reset_password_token_hash", sa.String(64), nullable=True),
            sa.Column("reset_password_expires_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )
    else:
        _ensure_column("users", "role", sa.Column("role", sa.String(20), nullable=False, server_default="user"))
        _ensure_column("users", "is_active", sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()))
        _ensure_column("users", "email_verified", sa.Column("email_verified", sa.Boolean(), nullable=False, server_default=sa.false()))
        _ensure_column("users", "email_verified_at", sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True))
        _ensure_column("users", "email_verification_token_hash", sa.Column("email_verification_token_hash", sa.String(64), nullable=True))
        _ensure_column("users", "email_verification_expires_at", sa.Column("email_verification_expires_at", sa.DateTime(timezone=True), nullable=True))
        _ensure_column("users", "token_version", sa.Column("token_version", sa.Integer(), nullable=False, server_default="0"))
        _ensure_column("users", "upi_id", sa.Column("upi_id", sa.String(100), nullable=True))
        _ensure_column("users", "phone_number", sa.Column("phone_number", sa.String(20), nullable=True))
        _ensure_column("users", "upi_verified", sa.Column("upi_verified", sa.Boolean(), nullable=False, server_default=sa.false()))
        _ensure_column("users", "reset_password_token_hash", sa.Column("reset_password_token_hash", sa.String(64), nullable=True))
        _ensure_column("users", "reset_password_expires_at", sa.Column("reset_password_expires_at", sa.DateTime(timezone=True), nullable=True))
        _ensure_column("users", "updated_at", sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))

    if "refresh_tokens" not in tables:
        op.create_table(
            "refresh_tokens",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
            sa.Column("family_id", sa.String(64), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("replaced_by_id", sa.Integer(), sa.ForeignKey("refresh_tokens.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("user_agent", sa.String(255), nullable=True),
            sa.Column("ip_address", sa.String(64), nullable=True),
        )
        op.create_index("ix_refresh_tokens_user_revoked", "refresh_tokens", ["user_id", "revoked_at"])

    if "rooms" not in tables:
        op.create_table(
            "rooms",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(255), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("room_code", sa.String(20), nullable=True, unique=True),
            sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("monthly_budget", sa.Numeric(12, 2), nullable=True),
            sa.Column("category_budgets_json", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        )
    else:
        _ensure_column("rooms", "room_code", sa.Column("room_code", sa.String(20), nullable=True))
        _ensure_column("rooms", "monthly_budget", sa.Column("monthly_budget", sa.Numeric(12, 2), nullable=True))
        _ensure_column("rooms", "category_budgets_json", sa.Column("category_budgets_json", sa.Text(), nullable=True))

    if "room_memberships" not in tables:
        op.create_table(
            "room_memberships",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("room_id", sa.Integer(), sa.ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("status", sa.String(20), nullable=False, server_default="PENDING"),
            sa.Column("invited_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("room_id", "user_id", name="uq_room_membership_room_user"),
        )
    else:
        _ensure_column("room_memberships", "responded_at", sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_room_memberships_room_status ON room_memberships (room_id, status)"))
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_room_memberships_user_status ON room_memberships (user_id, status)"))

    if "expenses" not in tables:
        op.create_table(
            "expenses",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("room_id", sa.Integer(), sa.ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False),
            sa.Column("title", sa.String(255), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("amount", sa.Numeric(12, 2), nullable=False),
            sa.Column("category", sa.String(100), nullable=False, server_default="Groceries"),
            sa.Column("expense_date", sa.Date(), nullable=False),
            sa.Column("paid_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        )
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_expenses_room_date ON expenses (room_id, expense_date)"))
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_expenses_room_category ON expenses (room_id, category)"))

    if "expense_splits" not in tables:
        op.create_table(
            "expense_splits",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("expense_id", sa.Integer(), sa.ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("share_amount", sa.Numeric(12, 2), nullable=False),
            sa.UniqueConstraint("expense_id", "user_id", name="uq_expense_split_expense_user"),
        )
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_expense_splits_user ON expense_splits (user_id)"))

    if "settlements" not in tables:
        op.create_table(
            "settlements",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("room_id", sa.Integer(), sa.ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False),
            sa.Column("payer_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("receiver_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("amount", sa.Numeric(12, 2), nullable=False),
            sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("notes", sa.String(255), nullable=True),
            sa.Column("status", sa.String(20), nullable=False, server_default="PENDING"),
            sa.Column("payment_mode", sa.String(20), nullable=True),
            sa.Column("denied_reason", sa.String(255), nullable=True),
            sa.Column("is_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("verified_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        )
    else:
        _ensure_column("settlements", "status", sa.Column("status", sa.String(20), nullable=False, server_default="PENDING"))
        _ensure_column("settlements", "payment_mode", sa.Column("payment_mode", sa.String(20), nullable=True))
        _ensure_column("settlements", "denied_reason", sa.Column("denied_reason", sa.String(255), nullable=True))
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_settlements_room_status ON settlements (room_id, status)"))
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_settlements_receiver_status ON settlements (receiver_id, status)"))
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_settlements_payer_status ON settlements (payer_id, status)"))


def downgrade() -> None:
    # Irreversible if run against pre-existing data; drops only tables created by baseline.
    for tbl in (
        "settlements",
        "expense_splits",
        "expenses",
        "room_memberships",
        "rooms",
        "refresh_tokens",
        "users",
    ):
        op.execute(sa.text(f"DROP TABLE IF EXISTS {tbl}"))

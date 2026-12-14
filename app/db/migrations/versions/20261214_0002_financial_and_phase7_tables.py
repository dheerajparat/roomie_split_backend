"""Convert monetary columns to NUMERIC(12,2), add Phase 5/6/7 tables and constraints.

Revision ID: 20261214_0002
Revises: 20261214_0001
Create Date: 2026-12-14
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision: str = "20261214_0002"
down_revision: Union[str, Sequence[str], None] = "20261214_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _add_missing_column(table: str, col_name: str, column: sa.Column) -> None:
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

    # Convert PostgreSQL FLOAT/DOUBLE monetary columns safely to NUMERIC(12, 2) preserving data
    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE rooms ALTER COLUMN monthly_budget TYPE NUMERIC(12, 2) USING ROUND(monthly_budget::numeric, 2)")
        op.execute("ALTER TABLE expenses ALTER COLUMN amount TYPE NUMERIC(12, 2) USING ROUND(amount::numeric, 2)")
        op.execute("ALTER TABLE expense_splits ALTER COLUMN share_amount TYPE NUMERIC(12, 2) USING ROUND(share_amount::numeric, 2)")
        op.execute("ALTER TABLE settlements ALTER COLUMN amount TYPE NUMERIC(12, 2) USING ROUND(amount::numeric, 2)")

    # Extend rooms
    _add_missing_column("rooms", "currency", sa.Column("currency", sa.String(10), nullable=False, server_default="INR"))
    _add_missing_column("rooms", "default_split_mode", sa.Column("default_split_mode", sa.String(20), nullable=False, server_default="EQUAL"))
    _add_missing_column("rooms", "allow_member_invites", sa.Column("allow_member_invites", sa.Boolean(), nullable=False, server_default=sa.true()))
    _add_missing_column("rooms", "require_expense_approval", sa.Column("require_expense_approval", sa.Boolean(), nullable=False, server_default=sa.false()))
    _add_missing_column("rooms", "is_archived", sa.Column("is_archived", sa.Boolean(), nullable=False, server_default=sa.false()))
    _add_missing_column("rooms", "archived_at", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True))
    _add_missing_column("rooms", "updated_at", sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))

    # Extend room_memberships
    _add_missing_column("room_memberships", "role", sa.Column("role", sa.String(20), nullable=False, server_default="MEMBER"))
    _add_missing_column("room_memberships", "member_budget", sa.Column("member_budget", sa.Numeric(12, 2), nullable=True))
    _add_missing_column("room_memberships", "expires_at", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
    _add_missing_column("room_memberships", "updated_at", sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))

    # Extend expenses & splits
    _add_missing_column("expenses", "split_type", sa.Column("split_type", sa.String(20), nullable=False, server_default="EQUAL"))
    _add_missing_column("expenses", "currency", sa.Column("currency", sa.String(10), nullable=False, server_default="INR"))
    _add_missing_column("expenses", "exchange_rate", sa.Column("exchange_rate", sa.Numeric(12, 6), nullable=False, server_default="1.000000"))
    _add_missing_column("expenses", "base_amount", sa.Column("base_amount", sa.Numeric(12, 2), nullable=True))
    _add_missing_column("expenses", "approval_status", sa.Column("approval_status", sa.String(20), nullable=False, server_default="APPROVED"))
    _add_missing_column("expenses", "approved_by_id", sa.Column("approved_by_id", sa.Integer(), nullable=True))
    _add_missing_column("expenses", "approved_at", sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True))
    _add_missing_column("expenses", "receipt_hash", sa.Column("receipt_hash", sa.String(64), nullable=True))
    _add_missing_column("expenses", "updated_at", sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))

    _add_missing_column("expense_splits", "percentage", sa.Column("percentage", sa.Numeric(6, 2), nullable=True))
    _add_missing_column("expense_splits", "weight", sa.Column("weight", sa.Numeric(8, 2), nullable=True))

    # Extend settlements
    _add_missing_column("settlements", "payment_reference_id", sa.Column("payment_reference_id", sa.String(100), nullable=True))
    _add_missing_column("settlements", "receipt_url", sa.Column("receipt_url", sa.String(500), nullable=True))
    _add_missing_column("settlements", "updated_at", sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))

    # New Phase 5-7 tables
    if "room_join_requests" not in tables:
        op.create_table(
            "room_join_requests",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("room_id", sa.Integer(), sa.ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("status", sa.String(20), nullable=False, server_default="PENDING"),
            sa.Column("message", sa.String(255), nullable=True),
            sa.Column("reviewed_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_room_join_requests_room_status", "room_join_requests", ["room_id", "status"])

    if "expense_payers" not in tables:
        op.create_table(
            "expense_payers",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("expense_id", sa.Integer(), sa.ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("paid_amount", sa.Numeric(12, 2), nullable=False),
            sa.UniqueConstraint("expense_id", "user_id", name="uq_expense_payer_expense_user"),
            sa.CheckConstraint("paid_amount > 0", name="ck_expense_payers_amount_pos"),
        )

    if "expense_attachments" not in tables:
        op.create_table(
            "expense_attachments",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("expense_id", sa.Integer(), sa.ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False),
            sa.Column("uploaded_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("filename", sa.String(255), nullable=False),
            sa.Column("content_type", sa.String(100), nullable=False),
            sa.Column("file_size", sa.Integer(), nullable=False),
            sa.Column("sha256_hash", sa.String(64), nullable=False),
            sa.Column("storage_path", sa.String(500), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        )

    if "expense_comments" not in tables:
        op.create_table(
            "expense_comments",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("expense_id", sa.Integer(), sa.ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )

    if "expense_histories" not in tables:
        op.create_table(
            "expense_histories",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("expense_id", sa.Integer(), sa.ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False),
            sa.Column("changed_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("action", sa.String(30), nullable=False),
            sa.Column("previous_data_json", sa.Text(), nullable=True),
            sa.Column("new_data_json", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        )

    if "expense_disputes" not in tables:
        op.create_table(
            "expense_disputes",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("expense_id", sa.Integer(), sa.ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False),
            sa.Column("raised_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("status", sa.String(20), nullable=False, server_default="OPEN"),
            sa.Column("resolution_notes", sa.Text(), nullable=True),
            sa.Column("resolved_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        )

    if "split_templates" not in tables:
        op.create_table(
            "split_templates",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("room_id", sa.Integer(), sa.ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False),
            sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("split_type", sa.String(20), nullable=False, server_default="EQUAL"),
            sa.Column("config_json", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )

    if "recurring_expenses" not in tables:
        op.create_table(
            "recurring_expenses",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("room_id", sa.Integer(), sa.ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False),
            sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("paid_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("title", sa.String(255), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("amount", sa.Numeric(12, 2), nullable=False),
            sa.Column("category", sa.String(100), nullable=False, server_default="Utilities"),
            sa.Column("frequency", sa.String(20), nullable=False, server_default="MONTHLY"),
            sa.Column("interval_days", sa.Integer(), nullable=True),
            sa.Column("split_type", sa.String(20), nullable=False, server_default="EQUAL"),
            sa.Column("split_config_json", sa.Text(), nullable=True),
            sa.Column("start_date", sa.Date(), nullable=False),
            sa.Column("end_date", sa.Date(), nullable=True),
            sa.Column("next_run_date", sa.Date(), nullable=False),
            sa.Column("is_paused", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("auto_create_mode", sa.String(20), nullable=False, server_default="EXPENSE"),
            sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_generated_for_date", sa.Date(), nullable=True),
            sa.Column("failure_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_recurring_expenses_room_next_run", "recurring_expenses", ["room_id", "next_run_date", "is_paused"])

    if "budget_histories" not in tables:
        op.create_table(
            "budget_histories",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("room_id", sa.Integer(), sa.ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False),
            sa.Column("changed_by_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("monthly_budget", sa.Numeric(12, 2), nullable=True),
            sa.Column("category_budgets_json", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )

    if "notifications" not in tables:
        op.create_table(
            "notifications",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("room_id", sa.Integer(), sa.ForeignKey("rooms.id", ondelete="CASCADE"), nullable=True),
            sa.Column("category", sa.String(30), nullable=False, server_default="SYSTEM"),
            sa.Column("title", sa.String(200), nullable=False),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("payload_json", sa.Text(), nullable=True),
            sa.Column("is_read", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_notifications_user_read_created", "notifications", ["user_id", "is_read", "created_at"])

    if "notification_preferences" not in tables:
        op.create_table(
            "notification_preferences",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True),
            sa.Column("expense_alerts", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("settlement_alerts", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("budget_alerts", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("invite_alerts", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("push_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )

    if "device_tokens" not in tables:
        op.create_table(
            "device_tokens",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("token", sa.String(512), nullable=False, unique=True),
            sa.Column("platform", sa.String(20), nullable=False, server_default="android"),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )

    if "audit_logs" not in tables:
        op.create_table(
            "audit_logs",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("actor_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("room_id", sa.Integer(), sa.ForeignKey("rooms.id", ondelete="SET NULL"), nullable=True),
            sa.Column("action", sa.String(100), nullable=False),
            sa.Column("entity_type", sa.String(50), nullable=False),
            sa.Column("entity_id", sa.String(64), nullable=True),
            sa.Column("details_json", sa.Text(), nullable=True),
            sa.Column("ip_address", sa.String(64), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_audit_logs_room_created", "audit_logs", ["room_id", "created_at"])
        op.create_index("ix_audit_logs_actor_created", "audit_logs", ["actor_user_id", "created_at"])


def downgrade() -> None:
    for tbl in (
        "audit_logs",
        "device_tokens",
        "notification_preferences",
        "notifications",
        "budget_histories",
        "recurring_expenses",
        "split_templates",
        "expense_disputes",
        "expense_histories",
        "expense_comments",
        "expense_attachments",
        "expense_payers",
        "room_join_requests",
    ):
        op.execute(sa.text(f"DROP TABLE IF EXISTS {tbl}"))

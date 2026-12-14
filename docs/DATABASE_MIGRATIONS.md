# Database Migrations (Alembic)

Schema evolution is managed with **Alembic** under `app/db/migrations/` (configured via `alembic.ini`). Handwritten startup `ALTER TABLE` scripts have been removed.

## Revisions

1. `20261214_0001_initial_schema.py` — Idempotent baseline creating or upgrading core tables (`users`, `refresh_tokens`, `rooms`, `room_memberships`, `expenses`, `expense_splits`, `settlements`) and indexes safely without losing existing data.
2. `20261214_0002_financial_and_phase7_tables.py` — Converts PostgreSQL monetary columns (`rooms.monthly_budget`, `expenses.amount`, `expense_splits.share_amount`, `settlements.amount`) from `DOUBLE PRECISION` to `NUMERIC(12, 2)` using `ROUND(...::numeric, 2)`, adds new columns, and creates Phase 5–7 tables (`room_join_requests`, `expense_payers`, `expense_attachments`, `expense_comments`, `expense_histories`, `expense_disputes`, `split_templates`, `recurring_expenses`, `budget_histories`, `notifications`, `notification_preferences`, `device_tokens`, `audit_logs`).

## Existing Neon PostgreSQL Rollout

Before running migrations against an existing pre-Alembic database:
1. Back up or branch the Neon database (`neon branches create`).
2. Run `alembic upgrade head` (Revision `0001` checks `inspector.get_table_names()` and `get_columns()` so existing tables are preserved intact).
3. Verify schema state with `alembic current`.

## Irreversible Notes

- Downgrading `20261214_0001` drops the core tables and is only intended for disposable test environments.
- Converting `DOUBLE PRECISION` to `NUMERIC(12, 2)` in `20261214_0002` rounds existing float values to 2 decimal places (`ROUND(..., 2)`).

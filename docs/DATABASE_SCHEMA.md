# Database Schema

RoomieSplit uses PostgreSQL (Neon in production) with SQLAlchemy 2.x models and `NUMERIC(12, 2)` for monetary columns.

## Core Tables

- **`users`:** Accounts, Argon2id password hashes, `role` (`user`/`admin`), `is_active`, `email_verified`, `token_version`, UPI metadata, reset/verification token hashes, timestamps.
- **`refresh_tokens`:** Hashed refresh tokens, `family_id` for rotation/reuse detection, `expires_at`, `revoked_at`, `replaced_by_id`.
- **`rooms`:** Shared groups, `room_code`, `created_by_id`, `monthly_budget` (`NUMERIC(12,2)`), `category_budgets_json`, `currency`, `default_split_mode`, `allow_member_invites`, `require_expense_approval`, `is_archived`.
- **`room_memberships`:** Unique `(room_id, user_id)`, `status` (`PENDING`/`ACCEPTED`/`REJECTED`), `role` (`ADMIN`/`MEMBER`), `member_budget`, `expires_at`.
- **`room_join_requests`:** Room-code join requests (`PENDING`/`APPROVED`/`REJECTED`).
- **`expenses`:** `amount` (`NUMERIC(12,2)`), `currency`, `exchange_rate`, `base_amount`, `split_type`, `approval_status`, `receipt_hash`, composite indexes on `(room_id, expense_date)` and `(room_id, category)`.
- **`expense_splits`:** Unique `(expense_id, user_id)`, `share_amount` (`NUMERIC(12,2)`), optional `percentage`/`weight`.
- **`expense_payers`:** Multi-payer contributions (`paid_amount` `NUMERIC(12,2)`), unique `(expense_id, user_id)`.
- **`expense_attachments`, `expense_comments`, `expense_histories`, `expense_disputes`, `split_templates`, `recurring_expenses`:** Full expense collaboration, edit snapshots, and recurring rules.
- **`settlements`:** `amount` (`NUMERIC(12,2)`), state machine (`PENDING`/`APPROVED`/`DENIED`/`CANCELLED`), `payment_mode`, `payment_reference_id`, `receipt_url`, `is_verified`, check constraint `payer_id != receiver_id`.
- **`budget_histories`:** Historical snapshots of room budget updates.
- **`notifications`, `notification_preferences`, `device_tokens`:** In-app notification inbox, per-category opt-in settings, and FCM device tokens.
- **`audit_logs`:** Append-only trail of user, room, expense, settlement, budget, admin, and AI financial actions.

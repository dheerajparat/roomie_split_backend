-- Migration 001: Security Hardening Columns, Refresh Tokens Table, and Performance Indexes

ALTER TABLE users ADD COLUMN IF NOT EXISTS role VARCHAR(20) NOT NULL DEFAULT 'user';
ALTER TABLE users ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified_at TIMESTAMPTZ;
ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verification_token_hash VARCHAR(64);
ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verification_expires_at TIMESTAMPTZ;
ALTER TABLE users ADD COLUMN IF NOT EXISTS token_version INTEGER NOT NULL DEFAULT 0;
ALTER TABLE users ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS refresh_tokens (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash VARCHAR(64) NOT NULL UNIQUE,
    family_id VARCHAR(64) NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    replaced_by_id INTEGER REFERENCES refresh_tokens(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    user_agent VARCHAR(255),
    ip_address VARCHAR(64)
);

CREATE INDEX IF NOT EXISTS ix_refresh_tokens_user_revoked ON refresh_tokens (user_id, revoked_at);
CREATE INDEX IF NOT EXISTS ix_room_memberships_room_status ON room_memberships (room_id, status);
CREATE INDEX IF NOT EXISTS ix_room_memberships_user_status ON room_memberships (user_id, status);
CREATE INDEX IF NOT EXISTS ix_expenses_room_date ON expenses (room_id, expense_date);
CREATE INDEX IF NOT EXISTS ix_expenses_room_category ON expenses (room_id, category);
CREATE INDEX IF NOT EXISTS ix_expenses_paid_by ON expenses (paid_by_id);
CREATE INDEX IF NOT EXISTS ix_expense_splits_user ON expense_splits (user_id);
CREATE INDEX IF NOT EXISTS ix_settlements_room_status ON settlements (room_id, status);
CREATE INDEX IF NOT EXISTS ix_settlements_receiver_status ON settlements (receiver_id, status);
CREATE INDEX IF NOT EXISTS ix_settlements_payer_status ON settlements (payer_id, status);

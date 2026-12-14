# Changelog

## 2.0.0 — Security Hardening, Modular Refactor & Feature Expansion

### Security
- Replaced bcrypt-only hashing with **Argon2id** (`argon2-cffi`) with transparent legacy bcrypt verification and automatic re-hash on login.
- Added strict password complexity validation (8–128 chars, upper, lower, digit, common-password blocklist).
- Implemented short-lived JWT access tokens (`ver`, `jti`, `type`), rotated HMAC-SHA256 hashed refresh tokens with family reuse detection, `/auth/refresh`, `/auth/logout`, `/auth/logout-all`, `/auth/change-password`, and `/auth/verify-email`.
- Removed insecure unauthenticated `/auth/direct-reset-password` endpoint and replaced it with role-checked `POST /auth/admin/reset-password`.
- Fixed cross-tenant IDORs in `/auth/upi-lookup` and `/auth/users/search` and added missing active-membership check on `DELETE /rooms/{room_id}/expenses/{expense_id}`.
- Added sliding-window rate limiting, brute-force login lockouts, HTTP security headers, bounded upload validation, and sanitized error handling.

### Database & Financial Engine
- Migrated monetary columns to `NUMERIC(12, 2)` and Python calculations to `Decimal` (`ROUND_HALF_UP`).
- Added Alembic migrations (`app/db/migrations/`) and removed handwritten startup `ALTER TABLE` scripts.
- Added multi-payer (`expense_payers`), `EXACT`/`UNEQUAL`/`PERCENTAGE`/`WEIGHTED`/excluded splits, multi-currency exchange rates, edit history, comments, attachments, disputes, split templates, and recurring expense rules.
- Hardened settlement state machine (`PENDING -> APPROVED | DENIED | CANCELLED`) with atomic transitions and over-settlement prevention.

### Architecture, Features & Operations
- Refactored into Hybrid Modular Architecture (`app/core`, `app/db`, `app/shared`, `app/modules/*`) while preserving legacy imports and `/api` compatibility alongside `/api/v1`.
- Fixed runtime `KeyError`/`TypeError` bugs in `GeminiRoomToolkit` and added `"deny_settlement"` to `AiPendingAction`.
- Eliminated N+1 queries via eager loading (`joinedload`/`selectinload`) and batch `GROUP BY` counts.
- Added room roles, join requests, ownership transfer, archiving, budget utilization/history, in-app notifications/preferences/device tokens, CSV/PDF analytics exports, append-only audit logs, GitHub Actions CI, and Railway deployment files.

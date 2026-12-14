# RoomieSplit Backend — Complete Codebase Audit Report

**Repository:** `dheerajparat/roomie_split_backend`  
**Audit Date:** 2026-12-14  
**Scope:** Complete inspection of all source files, models, schemas, routers, services, database configuration, authentication/authorization, AI & receipt processing, tests, dependencies, and deployment configuration.

---

## Executive Summary

The RoomieSplit backend is a FastAPI + SQLAlchemy 2.x + PostgreSQL application serving a Flutter mobile client. While core roommate expense-sharing, settlement verification, UPI validation, and AI/receipt parsing features work (22/22 baseline tests pass), the codebase exhibits **critical (P0)** authentication/authorization vulnerabilities (an unauthenticated global master-password reset backdoor, cross-tenant IDOR on UPI lookup and user search, missing room-membership check on expense deletion, 7-day non-revocable JWTs without refresh tokens, wildcard CORS with credentials, weak password policy on bcrypt), **high (P1)** runtime defects in the Gemini tool-calling adapter (`ai_tools.py` vs `ai_assistant.py` context key mismatches), non-atomic multi-commit database writes, floating-point money calculations, unbounded upload reads, thread-unsafe global socket monkeypatching in `email.py`, and **medium/low (P2/P3)** N+1 queries, missing DB constraints/indexes, duplicated logic, and flat monolithic router/service organization.

| Severity | Count | Summary |
|---|---:|---|
| **P0 (Critical)** | 7 | Master-password backdoor, IDORs, broken delete authz, non-revocable JWTs, CORS misconfig, weak password/bcrypt policy, hardcoded admin emails |
| **P1 (High)** | 7 | `ai_tools.py` runtime KeyErrors/TypeErrors + missing `deny_settlement` schema literal, non-atomic commits & race conditions, float money math, no rate limiting, unbounded upload memory read, missing security headers/error sanitization, global `socket.getaddrinfo` monkeypatch |
| **P2 (Medium)** | 7 | Severe N+1 queries, missing composite DB indexes/unique constraints, missing pagination, naive DateTime + `declarative_base()` legacy pattern, weak input validation, duplicate `/me` route & router-calls-router coupling, ad-hoc migrations & deployment gaps |
| **P3 (Low)** | 4 | Duplicated helpers (`_to_expense_out`, `_active_membership`, `_prefers_hindi`), dead code (`_chat_with_gemini`), unguarded `int(user_id)` in `deps.py`, tracked `.pyc` artifacts |

---

## P0 — Critical Issues

### [P0-1] Unauthenticated Global Master-Password Reset Backdoor
- **Location:** `app/routers/auth.py` lines 162–203 (`direct_reset_password`), `app/schemas/user.py` lines 43–53 (`DirectResetPasswordRequest`), `app/core/config.py` line 19 (`DIRECT_RESET_PASSWORD`)
- **Description:** `POST /api/auth/direct-reset-password` allows any unauthenticated caller who supplies a static shared `DIRECT_RESET_PASSWORD` string to overwrite the password of any user account by email or username, without JWT authentication, role verification, rate limiting, or audit logging, while printing user email/username directly to stdout (`print(...)`).
- **Security / Business Impact:** Full account takeover across all users (including admins) if `DIRECT_RESET_PASSWORD` is leaked, brute-forced, or misconfigured.
- **Recommended Fix:** Remove `POST /api/auth/direct-reset-password`, `DirectResetPasswordRequest`, and `DIRECT_RESET_PASSWORD`. Replace with an authenticated, role-checked (`role == "admin"`), rate-limited administrative endpoint (`POST /api/auth/admin/reset-password`) that invalidates the target user's active sessions (`token_version += 1`) and revokes refresh tokens.
- **Dependencies:** User `role` / `is_admin` model field, `token_version`, admin dependency, rate limiter.
- **Verification Method:** Security integration test verifying `/api/auth/direct-reset-password` returns 404/410, non-admin callers to the new admin endpoint receive 403, unauthenticated callers receive 401, and admin reset updates the password and invalidates prior tokens.

### [P0-2] Cross-Tenant IDOR and PII Scraping in `upi-lookup` and `users/search`
- **Location:** `app/routers/auth.py` lines 623–660 (`lookup_upi`), lines 243–265 (`search_users`)
- **Description:**
  1. `GET /api/auth/upi-lookup` accepts arbitrary `user_id` or `phone` from any authenticated user without checking whether the caller shares an active (`ACCEPTED`) room with the target user.
  2. `GET /api/auth/users/search` returns `List[UserOut]` (which includes `email`, `phone_number`, `upi_id`, `upi_verified`) for any user across the entire system matching a 2-character substring.
- **Security / Business Impact:** Any registered user can enumerate phone numbers, UPI IDs, full names, and emails of unrelated users on the platform (mass PII harvesting / IDOR).
- **Recommended Fix:**
  1. In `upi-lookup`, require that `target.id == current_user.id` OR both users share at least one `ACCEPTED` `RoomMembership`; otherwise return `403 Forbidden` (or `found=False` without PII for phone lookups on non-roommates).
  2. In `users/search`, filter to `is_active=True` users and mask sensitive fields (`phone_number`, `upi_id`) for users who do not share an active room with `current_user` (preserving `UserOut` schema compatibility for the mobile client).
- **Dependencies:** Shared room membership repository helper.
- **Verification Method:** Security tests confirming non-roommates cannot retrieve another user's `upi_id` or `phone_number` via `/api/auth/upi-lookup` or `/api/auth/users/search`, while active roommates can.

### [P0-3] Broken Room Membership Authorization on `DELETE /api/rooms/{room_id}/expenses/{expense_id}`
- **Location:** `app/routers/expenses.py` lines 314–341 (`delete_expense`)
- **Description:** `delete_expense` checks `exp.paid_by_id != current_user.id` but never verifies that `current_user` is currently an `ACCEPTED` member of `room_id`.
- **Security / Business Impact:** A former roommate who left or was removed from a room can still delete historical expenses they paid for, silently altering balances for current room members.
- **Recommended Fix:** Enforce active `RoomMembership` (`status == ACCEPTED`) for `current_user.id` in `room_id` before allowing expense deletion.
- **Dependencies:** Centralized `require_active_room_member` permission dependency.
- **Verification Method:** Integration/security test where a member pays an expense, leaves the room, and receives `403 Forbidden` when attempting to delete that expense.

### [P0-4] Long-Lived Non-Revocable JWTs Without Refresh Tokens, Session Versioning, or Account Status Checks
- **Location:** `app/core/config.py` line 18 (`ACCESS_TOKEN_EXPIRE_MINUTES = 10080`), `app/core/security.py` lines 24–33 (`create_access_token`), `app/routers/deps.py` lines 11–31 (`get_current_user`), `app/models/user.py`
- **Description:** Access tokens remain valid for 7 days, carry no `type` or `jti` claim, and cannot be revoked. There are no refresh tokens, no logout or logout-all endpoints, no `token_version` check, and `get_current_user` does not verify `is_active`. Changing/resetting a password leaves stolen JWTs valid for days.
- **Security / Business Impact:** Compromised tokens cannot be invalidated on logout, password change, password reset, or account deactivation.
- **Recommended Fix:**
  - Shorten default `ACCESS_TOKEN_EXPIRE_MINUTES` (e.g., 15–30 minutes) and include `type="access"`, `jti`, and `ver` (`token_version`).
  - Add DB-backed `RefreshToken` table storing SHA-256/HMAC hashes, expiration, `revoked_at`, `replaced_by_id` (rotation + reuse detection).
  - Add `/api/auth/refresh`, `/api/auth/logout`, `/api/auth/logout-all`, `/api/auth/change-password`.
  - Increment `user.token_version` on password reset, password change, admin reset, deactivation, and logout-all.
  - Verify `user.is_active` and `token_version` in `get_current_user`.
- **Dependencies:** DB schema migration for `users.token_version`, `users.is_active`, and `refresh_tokens` table.
- **Verification Method:** Security tests covering expired access token rejection, refresh token rotation, refresh token reuse revocation, logout, logout-all, password-change session invalidation, and deactivated user rejection.

### [P0-5] Wildcard CORS (`*`) Combined with `allow_credentials=True`
- **Location:** `app/main.py` lines 27–33, `app/core/config.py` line 35 (`CORS_ORIGINS = "*"`)
- **Description:** Configuring `allow_origins=["*"]` together with `allow_credentials=True` is insecure and misconfigures browser credential boundaries.
- **Security / Business Impact:** Any arbitrary web origin is reflected/permitted in cross-origin requests.
- **Recommended Fix:** Reject wildcard `*` in production environments (or automatically disable `allow_credentials` when wildcard is used in local development) and enforce an explicit allowlist via `CORS_ORIGINS`.
- **Dependencies:** `core/config.py` validator, `main.py` CORS setup.
- **Verification Method:** Unit/security test verifying CORS origin enforcement and non-wildcard credential safety.

### [P0-6] Bcrypt-Only Hashing & Zero Password Complexity Validation
- **Location:** `app/core/security.py` lines 10–22, `app/schemas/user.py` lines 11–20, 31–41
- **Description:** Passwords are hashed using bcrypt (capped at 72 bytes) and registration/reset schemas impose zero minimum length or complexity requirements (a 1-character password like `"a"` is accepted!).
- **Security / Business Impact:** Users can register with trivial 1-character passwords, and password hashing does not use memory-hard Argon2id.
- **Recommended Fix:**
  - Migrate password hashing to **Argon2id** (`argon2-cffi`) with transparent verification + automatic upgrade-on-login for existing bcrypt hashes so existing user accounts continue working uninterrupted.
  - Enforce strong password validation (min 8 chars, max 128 chars, uppercase, lowercase, digit, special character or strong entropy rules, rejecting common weak passwords).
- **Dependencies:** `argon2-cffi` package in `requirements.txt`, shared password validator.
- **Verification Method:** Unit and integration tests verifying Argon2id hash generation, legacy bcrypt hash login + transparent re-hash, and rejection of weak passwords on register/reset/change-password.

### [P0-7] Hardcoded Personal Admin Emails in Source Code & Missing DB RBAC
- **Location:** `app/core/config.py` line 46 (`ADMIN_EMAILS: str = "dk1747056@gmail.com,dheerajparat@gmail.com"`), `app/models/user.py`
- **Description:** Personal email addresses are hardcoded in `config.py`, and the `User` model has no `role` / `is_active` / `email_verified` columns.
- **Security / Business Impact:** Leaks developer emails in source control and lacks proper database-backed authorization roles and account state management.
- **Recommended Fix:** Remove hardcoded personal emails (`ADMIN_EMAILS: str = ""` default). Add `role` (`"user"` / `"admin"`), `is_active`, `email_verified`, `email_verified_at` to `User` model and startup/Alembic migrations.
- **Dependencies:** User model migration, centralized RBAC dependency (`require_admin`).
- **Verification Method:** Verify no personal emails exist in code defaults; test admin vs regular user access controls.

---

## P1 — High Severity Issues

### [P1-1] Runtime `KeyError` / `TypeError` & Schema Mismatch in Gemini Tool-Calling Agent
- **Location:** `app/services/ai_tools.py` lines 497–509, 512–531, 626–630, 825, 840–861, and `app/schemas/ai.py` lines 42–49
- **Description:**
  1. `ai_assistant.py` stores `ctx["duplicates"]` as `list[tuple[Expense, Expense]]`, but `ai_tools.py` lines 514–518 index items as dicts (`d["a"]`, `d["b"]`) → raises `TypeError`.
  2. `ai_assistant.py` stores `ctx["anomalies"]` items with keys `{"expense", "reason"}`, but `ai_tools.py` line 528 accesses `a["avg"]` → raises `KeyError`.
  3. `ai_assistant.py` stores `ctx["recurring_bills"][key]` with keys `current_month`, `last_month`, `paid_this_month`, etc., while `ai_tools.py` lines 500–505 & 627 access non-existent keys (`this_month`, `is_pending_this_month`, `last_3`, `next_payer`, or unguarded `"rent"`) → raises `KeyError`.
  4. `ai_tools.py` line 825 silently falls back to `self.all_expenses[0]` when a requested `expense_id` is not found, and `update_expense` (lines 840–861) omits payer/creator authorization checks before creating a confirmation prompt.
  5. `app/schemas/ai.py` lines 43–49 omits `"deny_settlement"` from `AiPendingAction.action_type` `Literal`, causing HTTP 422 validation failure whenever a client confirms a `deny_settlement` action generated by `ai_tools.py`.
- **Security / Business Impact:** Gemini tool calls for budgets, diagnostics, and rent-hike simulations crash at runtime; confirming AI-prepared `deny_settlement` actions always fails; wrong expense could be targeted for deletion.
- **Recommended Fix:** Align context structures and tool adapters cleanly, guard missing keys, disallow silent fallback when `expense_id` is explicitly supplied and invalid, enforce permission checks before preparing `update_expense`, and add `"deny_settlement"` to `AiPendingAction.action_type`.
- **Dependencies:** `modules/ai/schemas.py`, `modules/ai/tools.py`, `modules/ai/service.py`.
- **Verification Method:** Unit/integration tests invoking every tool in `GeminiRoomToolkit` (`get_budget_and_trends`, `run_room_diagnostics`, `calculate_and_simulate`, `prepare_room_action` including `deny_settlement`).

### [P1-2] Non-Atomic Multi-Commit Writes & Settlement Concurrency Races
- **Location:** `app/routers/rooms.py` lines 58–72 (`create_room`), `app/routers/expenses.py` lines 142–148 (`create_expense`), `app/routers/balances.py` lines 238–274 & 298–338 (`verify_settlement`, `deny_settlement`)
- **Description:**
  1. `create_room` commits the `Room` before inserting the creator's `RoomMembership`, risking an ownerless/memberless room on failure.
  2. `create_expense` commits the `Expense` before inserting `ExpenseSplit` rows, risking an expense with zero splits (corrupting balances) on failure.
  3. `verify_settlement` and `deny_settlement` lack row locking / atomic status transition checks.
- **Security / Business Impact:** Partial database writes corrupt room state and financial balances; concurrent requests can race settlement approvals/denials.
- **Recommended Fix:** Use `db.flush()` and a single `db.commit()` per transaction boundary; use `with_for_update()` (where supported) and atomic status transition validation in settlement verification/denial.
- **Dependencies:** Repository + service transaction boundaries.
- **Verification Method:** Integration tests verifying rollback on split/membership failure and atomic settlement state transitions.

### [P1-3] Floating-Point Precision Issues in Financial Calculations
- **Location:** `app/models/expense.py` lines 13, 31, `app/models/settlement.py` line 13, `app/services/calculation.py` lines 29–131, `app/routers/expenses.py` lines 34–45
- **Description:** Monetary totals and shares are accumulated in Python `float` (`+=`), risking IEEE-754 rounding drift over many expenses.
- **Security / Business Impact:** Subtle penny/paisa discrepancies in net balances and settlement suggestions.
- **Recommended Fix:** Use `decimal.Decimal` with `ROUND_HALF_UP` (quantized to `0.01`) inside `calculation.py` and expense split calculation helpers, converting cleanly to 2-decimal floats for API schema compatibility (`BalanceSummary`, `ExpenseOut`, `SettlementOut`).
- **Dependencies:** Shared currency/Decimal utility in `app/shared/utils.py`.
- **Verification Method:** Unit tests covering repeating decimals (e.g., 100 / 3, 1000 / 7), multi-expense aggregation, and zero-sum balance invariants (`sum(net_balance) == 0.00`).

### [P1-4] No Rate Limiting or Brute-Force Protection
- **Location:** `app/routers/auth.py`, `app/routers/ai.py`, `app/main.py`
- **Description:** Login, registration, password reset, email verification, and AI endpoints have no rate limiting or brute-force lockouts.
- **Security / Business Impact:** Vulnerable to credential stuffing, email bombing via `/forgot-password`, and Gemini/OCR DoS/cost abuse.
- **Recommended Fix:** Implement configurable rate limiting (sliding-window limiter middleware/dependencies) and per-account/IP failed-login brute-force protection with HTTP `429 Too Many Requests` and `Retry-After` headers.
- **Dependencies:** `core/middleware.py`, `core/security.py`, `core/config.py`.
- **Verification Method:** Security tests confirming 429 responses after exceeding login/reset/AI rate limits and lockout reset on legitimate success/expiry.

### [P1-5] Unbounded Upload Read in Memory Before Size Validation
- **Location:** `app/routers/ai.py` lines 119–126 (`analyze_receipt`)
- **Description:** `file_bytes = await file.read()` reads the entire uploaded payload into RAM before checking `len(file_bytes) > max_bytes`. Also accepts arbitrary non-image/non-PDF payloads without early rejection.
- **Security / Business Impact:** Memory exhaustion / DoS via large file uploads.
- **Recommended Fix:** Read upload in bounded chunks up to `max_bytes + 1` (immediately aborting with 413 if exceeded) and validate magic bytes / allowed MIME types (`image/jpeg`, `image/png`, `image/webp`, `image/gif`, `application/pdf`).
- **Dependencies:** `modules/receipts/router.py`, `modules/receipts/service.py`.
- **Verification Method:** Security tests uploading oversized files (> `AI_MAX_UPLOAD_MB`) and unsupported binary payloads.

### [P1-6] Missing Security Headers, Unhandled Exception Sanitization, and PII in Logs
- **Location:** `app/main.py`, `app/routers/auth.py` lines 153–156, 199
- **Description:** Responses lack standard HTTP security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, `Cache-Control: no-store` on auth endpoints); there is no global unhandled exception handler; `forgot_password` logs raw user email and `direct_reset_password` prints email/username to stdout.
- **Security / Business Impact:** Risk of stack-trace leakage on unhandled errors, browser MIME-sniffing/clickjacking, cached auth tokens, and PII leakage in log aggregators.
- **Recommended Fix:** Add `SecurityHeadersMiddleware`, `RequestContextMiddleware` (correlation ID + safe structured logging), and global exception handlers in `core/exceptions.py`. Remove raw emails/tokens from logs.
- **Dependencies:** `core/middleware.py`, `core/logging.py`, `core/exceptions.py`.
- **Verification Method:** Integration/security tests asserting security headers on responses and sanitized 500 JSON error bodies without stack traces.

### [P1-7] Thread-Unsafe Global Socket Monkeypatching & Unescaped HTML Email Link
- **Location:** `app/services/email.py` lines 18–35, 170–195 (`_send_via_smtp`, `_build_reset_email_html`)
- **Description:** `_send_via_smtp` overwrites process-wide `socket.getaddrinfo` inside a request handler without synchronization, and `_build_reset_email_html` interpolates `reset_url` without `html.escape(..., quote=True)`.
- **Security / Business Impact:** Concurrent requests (DB, Gemini, Brevo) can fail or experience race conditions when `socket.getaddrinfo` is mutated globally; unescaped URL could allow HTML attribute injection if `PASSWORD_RESET_WEB_URL` were misconfigured.
- **Recommended Fix:** Remove global `socket.getaddrinfo` mutation (use socket creation / `smtplib` directly or per-connection IPv4 resolution without modifying global `socket`) and escape `reset_url` with `html.escape`.
- **Dependencies:** `app/services/email.py` / shared email utility.
- **Verification Method:** Unit test verifying `socket.getaddrinfo` is never mutated globally and HTML email bodies escape special characters.

---

## P2 — Medium Severity Issues

### [P2-1] Severe N+1 Query Problems Across Routers and Balance Calculation
- **Location:** `app/routers/rooms.py` lines 105–138, 147–168, 245–274; `app/routers/expenses.py` lines 179–207; `app/routers/balances.py` lines 67–96, 216–222; `app/services/calculation.py` lines 13–62
- **Description:** Endpoints fetch parent ORM collections and trigger lazy loads inside loops (`m.room`, `m.user`, `m.inviter`, `exp.payer`, `exp.splits`, `s.user`, `s.room`, `s.payer`, `s.receiver`, plus per-room `.count()` queries in `list_user_rooms`).
- **Security / Business Impact:** Latency scales linearly (`O(N)`) with rooms/expenses/splits, degrading mobile responsiveness and exhausting Neon PostgreSQL connection/query budgets.
- **Recommended Fix:** Use `selectinload`/`joinedload` in repository queries and a single `GROUP BY` aggregate query for room member counts.
- **Dependencies:** Repository layer under `app/modules/*/repository.py`.
- **Verification Method:** Query-count / SQLAlchemy event listener assertion in integration tests ensuring constant query counts independent of list length.

### [P2-2] Missing Composite Database Indexes & Unique Constraints
- **Location:** `app/models/membership.py`, `app/models/expense.py`, `app/models/settlement.py`, `app/models/user.py`
- **Description:**
  - `RoomMembership` lacks `UniqueConstraint("room_id", "user_id")` and composite indexes on `(room_id, status)` / `(user_id, status)`.
  - `ExpenseSplit` lacks `UniqueConstraint("expense_id", "user_id")` and index on `user_id`.
  - `Expense` lacks indexes on `(room_id, expense_date)`, `(room_id, category)`, `paid_by_id`.
  - `Settlement` lacks indexes on `(room_id, status)`, `(receiver_id, status)`, `(payer_id, status)`.
- **Security / Business Impact:** Concurrent room invitations or split writes can create duplicate rows; filtered queries perform sequential table scans.
- **Recommended Fix:** Add SQLAlchemy `UniqueConstraint` and `Index` definitions on models plus idempotent `CREATE INDEX IF NOT EXISTS` / migration statements.
- **Dependencies:** `db/migrations.py`, `modules/*/models.py`.
- **Verification Method:** Migration & schema inspection tests verifying indexes and unique constraints exist on both SQLite and PostgreSQL DDL.

### [P2-3] Missing Pagination on List Endpoints
- **Location:** `app/routers/rooms.py` (`list_user_rooms`), `app/routers/expenses.py` (`list_expenses`), `app/routers/balances.py` (`list_settlements`)
- **Description:** List endpoints load and serialize entire tables unconditionally.
- **Security / Business Impact:** Memory spikes and slow payloads as rooms accumulate years of expenses/settlements.
- **Recommended Fix:** Add optional `limit` (bounded, e.g., `1..200`) and `offset` (`>= 0`) pagination parameters while preserving existing `List[...]` JSON responses when omitted so mobile clients remain 100% compatible; provide shared pagination helpers (`app/shared/pagination.py`) for new/paginated endpoints.
- **Dependencies:** `app/shared/pagination.py`.
- **Verification Method:** Integration tests checking `limit`/`offset` slicing and validation bounds.

### [P2-4] Deprecated `declarative_base()` & Naive `DateTime` Columns
- **Location:** `app/db/session.py` line 32, `app/models/*.py`
- **Description:** Uses SQLAlchemy 1.x `declarative_base()` instead of 2.x `DeclarativeBase` (`app/db/base.py`), and uses timezone-naive `DateTime` columns with `datetime.now(timezone.utc)` defaults.
- **Security / Business Impact:** SQLAlchemy deprecation warnings and repeated naive-vs-aware datetime normalization boilerplate across routers.
- **Recommended Fix:** Introduce `app/db/base.py` with `class Base(DeclarativeBase): pass` and `utils.ensure_utc()` helper; use `DateTime(timezone=True)` for newly added columns while staying compatible with existing Postgres columns.
- **Dependencies:** `app/db/base.py`, `app/db/session.py`.
- **Verification Method:** Unit tests verifying `Base` metadata registration and UTC datetime normalization.

### [P2-5] Insufficient Input Validation & Silent Coercion
- **Location:** `app/schemas/user.py`, `app/schemas/room.py`, `app/schemas/expense.py`, `app/schemas/balance.py`, `app/schemas/ai.py`
- **Description:** Unbounded or unstripped strings in `RoomCreate.name`, `ExpenseCreate.category`, `UserCreate.username` / `full_name`; `RoomBudgetUpdate` silently ignores negative category budgets; `SettlementCreate.payment_mode` silently turns invalid strings into `None`; `AiChatRequest.room_id` allows `<= 0`.
- **Security / Business Impact:** Dirty data persisted in DB, confusing silent failures on invalid input.
- **Recommended Fix:** Add strict Pydantic v2 field validators (`min_length`, `max_length`, whitespace stripping, regex for username, `gt=0` IDs, `Literal` / validated enums where backward-compatible).
- **Dependencies:** `app/shared/validators.py`, `app/modules/*/schemas.py`.
- **Verification Method:** Unit tests for schema validation boundaries.

### [P2-6] Duplicate `/me` Route & Router-Calling-Router Coupling
- **Location:** `app/routers/auth.py` lines 239–241 and 563–565; `app/routers/ai.py` lines 16–19, 212, 442, 451, 472, 499, 521, 529, 818
- **Description:** `@router.get("/me")` is declared twice in `auth.py`. `ai.py` imports FastAPI endpoint functions from `expenses.py`, `rooms.py`, and `balances.py` and invokes them directly as services.
- **Security / Business Impact:** Tight coupling across routers, fragile OpenAPI generation, and inability to evolve HTTP validation/rate-limits separately from domain logic.
- **Recommended Fix:** Remove duplicate `/me` route; extract business logic into dedicated service modules (`modules/*/service.py`) called by both routers and AI tools.
- **Dependencies:** Phase 2 hybrid modular architecture refactoring.
- **Verification Method:** OpenAPI schema inspection (no duplicate operationIds/routes) and full test suite pass.

### [P2-7] Monolithic Layout, Ad-Hoc Startup Migrations & Missing Deployment Config
- **Location:** `app/db/migrations.py`, `app/routers/*.py`, `app/services/*.py`
- **Description:** Business logic and raw SQLAlchemy queries are embedded directly in routers (`rooms.py`, `expenses.py`, `balances.py`, `auth.py`); `app/routers/ai.py` (1,417 lines) and `app/services/ai_assistant.py` (2,675 lines) are monolithic; no Alembic migrations directory or container/Railway config exists; `/health` does not offer a DB readiness probe.
- **Security / Business Impact:** Hard to maintain, test in isolation, or safely deploy schema changes on Neon PostgreSQL.
- **Recommended Fix:** Incrementally refactor into `app/core/`, `app/db/`, `app/modules/*`, `app/shared/`, add Alembic configuration under `app/db/migrations/` alongside safe idempotent startup migrations, and add `/health/ready` DB check.
- **Dependencies:** Phase 2 architecture rollout.
- **Verification Method:** `GET /health` and `GET /health/ready` checks; Alembic/startup migration tests.

---

## P3 — Low Severity Issues

### [P3-1] Duplicated Helpers & Redundant Implementations
- **Location:** `app/routers/expenses.py` lines 48–70 vs 181–207 (`_to_expense_out` duplicated inside `list_expenses`); `app/routers/ai.py` line 420 (`_active_membership`) vs inline queries in `rooms.py`/`expenses.py`/`balances.py`/`ai.py:daily_summary`; `app/routers/ai.py` line 1238 (`_prefers_hindi`) duplicating `app/services/ai_assistant.py` line 86 (`prefers_hindi`).
- **Recommended Fix:** Consolidate into `app/shared/permissions.py` and module presenters/services.
- **Verification Method:** Code inspection + full test suite.

### [P3-2] Dead / Unused Code
- **Location:** `app/routers/ai.py` lines 548–655 (`_chat_with_gemini` never called); `app/routers/auth.py` line 40 (`is_email_configured` unused import); `app/services/email.py` line 60 (`is_smtp_configured` unused alias).
- **Recommended Fix:** Remove dead `_chat_with_gemini` and unused imports.
- **Verification Method:** Static analysis / tests pass.

### [P3-3] Unguarded `int(user_id)` in JWT Dependency
- **Location:** `app/routers/deps.py` line 28
- **Description:** `int(user_id)` raises `ValueError` (HTTP 500) if a token contains a non-integer `sub`.
- **Recommended Fix:** Catch `(TypeError, ValueError)` and raise `401 Unauthorized`.
- **Verification Method:** Security unit test passing a JWT with non-integer `sub`.

### [P3-4] Tracked Compiled `.pyc` Files in Git Repository
- **Location:** `app/**/__pycache__/*.pyc` (e.g. `app/db/__pycache__/migrations.cpython-314.pyc`, etc.)
- **Description:** Compiled bytecode files are tracked in git despite `.gitignore` containing `__pycache__/`.
- **Recommended Fix:** Untrack cached `.pyc` files from git index (`git rm --cached`) while preserving `.gitignore`.
- **Verification Method:** `git status` shows clean working tree after running tests.

---

## Target Architecture & Remediation Roadmap

1. **Phase 2 (Hybrid Modular Refactor — Incremental):**
   - Establish `app/core/` (`config.py`, `constants.py`, `exceptions.py`, `logging.py`, `middleware.py`, `security.py`), `app/db/` (`base.py`, `session.py`, `migrations.py`, `migrations/`), and `app/shared/` (`pagination.py`, `permissions.py`, `validators.py`, `utils.py`).
   - Incrementally migrate `auth`, `users`, `rooms`, `expenses`, `settlements`, `balances`, `budgets`, `notifications`, `analytics`, `ai`, and `receipts` into `app/modules/<domain>/` with thin routers, service layers, and repositories, preserving legacy `app.models.*`, `app.routers.*`, `app.schemas.*`, and `app.services.*` import shims.
2. **Phase 3 (Security Hardening & Feature Expansion):**
   - Implement Argon2id + bcrypt migration, strong password rules, short-lived access JWTs (`type="access"`, `ver`, `jti`), rotated hashed refresh tokens, logout / logout-all, change password, email verification, account activation/deactivation/deletion, authenticated admin password-reset workflow (removing `/api/auth/direct-reset-password`), room-scoped IDOR fixes, strict CORS, upload streaming cap, security headers, rate limiting, and brute-force protection.
3. **Verification:**
   - Reorganize tests into `tests/conftest.py`, `tests/unit/`, `tests/integration/`, and `tests/security/`, plus keep existing regression tests green.

---

## Remediation & Verification Status

All P0, P1, P2, and P3 issues documented in this audit have been remediated and verified in the codebase:

- **P0-1 through P0-7 (Critical Security):** Removed `POST /api/auth/direct-reset-password` and `DIRECT_RESET_PASSWORD`, replaced with authenticated RBAC-checked admin reset; restricted `upi-lookup` and masked `users/search` against cross-tenant IDOR; enforced active room membership checks on expense deletion; introduced short-lived access JWTs (`type="access"`, `ver`, `jti`), DB-hashed rotating refresh tokens with reuse revocation, `/logout`, `/logout-all`, `/change-password`, and `is_active`/`token_version` checks; enforced production CORS safeguards; migrated password hashing to Argon2id (with transparent bcrypt upgrade) + password strength rules; removed hardcoded personal emails from `ADMIN_EMAILS`.
- **P1-1 through P1-7 (High Severity):** Fixed `GeminiRoomToolkit` context key mismatches and added `"deny_settlement"` to `AiPendingAction.action_type`; moved writes into atomic single-commit service transactions with `with_for_update()` / atomic settlement state transitions; migrated financial calculations and schemas to `Decimal` / PostgreSQL `NUMERIC(12,2)` (converted via Alembic revision `20261214_0002`); added auth/AI rate limiting and brute-force lockouts; added bounded streaming upload checks and magic-byte validation; added security headers, sanitized exception handlers, and PII masking; removed global `socket.getaddrinfo` mutation in `email.py` and escaped HTML reset links.
- **P2-1 through P2-7 & P3-1 through P3-4:** Replaced N+1 loops with `selectinload`/`joinedload` and `GROUP BY` aggregates; added composite indexes and unique constraints; added bounded pagination parameters; adopted SQLAlchemy 2.x `DeclarativeBase` and `ensure_utc` timezone-aware timestamps; tightened Pydantic v2 validation; removed duplicate `/me` route and router-to-router imports via `app/modules/*` service/repository boundaries; replaced handwritten `app/db/migrations.py` with versioned Alembic migrations (`20261214_0001`, `20261214_0002`); consolidated duplicated helpers, removed dead `_chat_with_gemini`, guarded `int(sub)` decoding, and untracked `*.pyc` artifacts.
- **Observed Verification:** Alembic `upgrade head -> downgrade 20261214_0001 -> upgrade head` exited `0`, and `./venv/bin/python3 -m pytest -v` passed **50/50** unit, integration, security, and concurrency tests on SQLite test databases. (Live PostgreSQL/Neon execution against `20261214_0002` awaits staging/production deployment.)

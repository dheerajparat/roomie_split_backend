# Implementation Plan & Milestones

| Milestone | Scope | Status |
|---|---|---|
| 1. Inventory & Audit | Complete inspection + `docs/AUDIT_REPORT.md` | Completed |
| 2. Critical Security Fixes | Remove `direct-reset-password`, Argon2id, strong passwords, IDOR fixes, CORS, headers, rate limiting | Completed |
| 3. Database Engineering | SQLAlchemy 2.x `DeclarativeBase`, `NUMERIC(12,2)`, check/unique constraints, Alembic migrations | Completed |
| 4. Financial Engine Rebuild | `Decimal` arithmetic, multi-payer, exact/percentage/weighted/excluded splits, zero-sum balance invariant | Completed |
| 5. Auth & Session Lifecycle | Short-lived JWTs, rotated hashed refresh tokens, reuse detection, logout-all, email verification, account lifecycle | Completed |
| 6. Modular Architecture | `app/core`, `app/db`, `app/shared`, `app/modules/*` with repository/service/router separation & legacy shims | Completed |
| 7. Settlement & Room Expansion | `PENDING->APPROVED/DENIED/CANCELLED` state machine, over-settlement guard, room roles/archive/transfer/join requests | Completed |
| 8. Budgets, Notifications, Analytics | Budget history/utilization, in-app notifications/preferences/FCM tokens, CSV/PDF reports | Completed |
| 9. AI & Receipt Intelligence | Fixed `GeminiRoomToolkit` context bugs, `deny_settlement` schema, SHA-256 duplicate receipt detection, AI audit logs | Completed |
| 10. Performance & API v1 | Eager-loaded repositories, composite indexes, pagination, `/api/v1` + `/api` dual mount | Completed |
| 11. Testing & CI/CD | Unit, integration, security, and concurrency test suites + `.github/workflows/ci.yml` | Completed |
| 12. Deployment & Docs | Railway `Procfile`/`railway.json`, `.env.example`, full `docs/` suite | Completed |

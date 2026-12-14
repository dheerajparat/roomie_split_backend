# Architecture

RoomieSplit Backend follows a **Hybrid Modular Architecture** built on FastAPI, SQLAlchemy 2.x, and Pydantic v2.

## Directory Layout

```text
app/
  main.py                  # FastAPI app, middleware, exception handlers, /api & /api/v1 mounts
  core/                    # Cross-cutting infrastructure
    config.py              # Pydantic BaseSettings & strict CORS/secret validation
    constants.py           # Domain enums & security constants
    exceptions.py          # AppException hierarchy & sanitized JSON handlers
    logging.py             # Request-ID structured logging & PII masking
    middleware.py          # RequestContextMiddleware, SecurityHeadersMiddleware, rate limits
    security.py            # Argon2id/bcrypt, JWT access tokens, opaque token hashing, rate/brute-force
  db/
    base.py                # SQLAlchemy 2.x DeclarativeBase
    session.py             # Engine, connection pooling, SessionLocal, health check
    migrations/            # Alembic configuration & versioned schema revisions
  shared/
    pagination.py          # PaginationParams & PaginatedResponse
    permissions.py         # Centralized JWT auth, admin RBAC, room membership & IDOR guards
    utils.py               # UTC helpers & exact Decimal split calculators
    validators.py          # Shared input normalization & password strength rules
  modules/
    auth/                  # Register, login, refresh rotation, logout, password reset, verify email
    users/                 # Profile, UPI management/lookup, deactivation, deletion, admin status
    rooms/                 # Rooms, memberships, roles, settings, join requests, archive, transfer
    expenses/              # Expenses, multi-payer, splits, comments, attachments, disputes, recurring
    settlements/           # Settlement creation, approve/deny/cancel state machine
    balances/              # Decimal balance aggregation & greedy debt simplification
    budgets/               # Monthly/category/member budgets, utilization alerts, history
    notifications/         # Settlement/invite feed, in-app inbox, preferences, FCM device tokens
    analytics/             # Room summaries, weekly reports, CSV & PDF exports
    receipts/              # Bounded upload validation, SHA-256 duplicate check, OCR/vision
    ai/                    # Multilingual AI chat, Gemini function-calling tools, daily summary
    audit/                 # Append-only AuditLog recording & query endpoints
```

## Layer Responsibilities

1. **Routers (`router.py`):** Thin HTTP controllers handling request parsing, dependency injection, rate limits, and status codes.
2. **Services (`service.py`):** Business rules, authorization checks, Decimal accounting invariants, atomic transaction boundaries, and audit recording.
3. **Repositories (`repository.py`):** Eager-loaded SQLAlchemy queries (`joinedload`/`selectinload`) and atomic state-transition updates.
4. **Legacy Shims:** `app/models/*`, `app/schemas/*`, `app/routers/*`, and `app/services/*` preserve backward-compatible imports for existing callers and tests.

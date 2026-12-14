# RoomieSplit Backend

FastAPI + PostgreSQL + SQLAlchemy 2.x backend powering the RoomieSplit shared-expense and settlement application.

## Key Capabilities

- **Authentication & Security:** Argon2id password hashing (with automatic legacy bcrypt upgrade), short-lived JWT access tokens, rotated hashed refresh tokens with reuse detection, `token_version` session invalidation, email verification, password reset, brute-force lockouts, sliding-window rate limiting, HTTP security headers, and role-based admin workflows.
- **Financial Engine:** `Decimal` + PostgreSQL `NUMERIC(12, 2)` precision across all expenses, multi-payer contributions, equal/exact/unequal/percentage/weighted splits, multi-currency conversion, and zero-sum balance & debt simplification invariants.
- **Settlement State Machine:** `PENDING -> APPROVED | DENIED | CANCELLED` with atomic transitions, over-settlement guards, payment reference tracking, and append-only audit trails.
- **Room & Collaboration Features:** Room roles (`ADMIN` / `MEMBER`), ownership transfer, room archiving, join-by-code requests, expense comments/attachments/disputes/history, split templates, recurring expense automation, budgets & utilization alerts, notifications & device tokens, analytics & CSV/PDF exports, and multilingual AI assistant + receipt OCR/vision.
- **API Compatibility:** All routes are served under both `/api` (existing mobile client compatibility) and `/api/v1` (canonical versioned API).

## Quickstart

```bash
cp .env.example .env
# Edit .env with SECRET_KEY and DATABASE_URL
alembic upgrade head
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

## Testing

```bash
pytest -v
```

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Audit Report](docs/AUDIT_REPORT.md)
- [Implementation Plan](docs/IMPLEMENTATION_PLAN.md)
- [API Reference](docs/API.md)
- [Security Architecture](docs/SECURITY.md)
- [Database Schema](docs/DATABASE_SCHEMA.md)
- [Database Migrations](docs/DATABASE_MIGRATIONS.md)
- [Deployment Guide](docs/DEPLOYMENT.md)
- [Environment Configuration](docs/ENVIRONMENT.md)
- [Changelog](docs/CHANGELOG.md)

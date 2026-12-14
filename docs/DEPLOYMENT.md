# Deployment Guide (Railway + Neon PostgreSQL)

## Configuration Files

- `Procfile`: Runs `alembic upgrade head` in `release` phase and launches `uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}` in `web`.
- `railway.json`: Configures Nixpacks builder, `preDeployCommand: "alembic upgrade head"`, `/health` healthcheck, and restart policy.

## Pre-Deployment Checklist

1. Create a Neon PostgreSQL branch or snapshot before deploying schema updates.
2. Set required environment variables in Railway (`SECRET_KEY`, `DATABASE_URL`, `ENVIRONMENT=production`, `CORS_ORIGINS`, email provider keys, optional `GEMINI_API_KEY`).
3. Verify `CORS_ORIGINS` is an explicit allowlist (not `*`) when `ENVIRONMENT=production`.
4. Confirm `preDeployCommand` executes `alembic upgrade head`.
5. Verify `/health` returns `200` and `/health/ready` confirms database connectivity (`{"status": "ready", "database": "ok"}`).

## Rollback Procedure

1. Roll back the Railway deployment to the previous release image.
2. If a schema rollback is required, run `alembic downgrade 20261214_0001` (or restore the Neon branch/snapshot created prior to deploy).

# Database Migrations

Schema changes are applied safely and idempotently on startup via `app/db/migrations.py`,
and documented as SQL migration scripts in this directory for Neon PostgreSQL / manual rollouts.

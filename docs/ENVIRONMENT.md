# Environment Configuration

See `.env.example` for safe placeholder defaults. Never commit real secrets.

## Required Variables

| Variable | Description | Example / Default |
|---|---|---|
| `SECRET_KEY` | Signing key for JWTs and HMAC token hashes (>=16 chars) | `openssl rand -hex 32` |
| `DATABASE_URL` | PostgreSQL connection URL (Neon/local) | `postgresql://user:pass@host:5432/db` |
| `ENVIRONMENT` | `development` or `production` | `production` |

## Authentication & Security

| Variable | Description | Default |
|---|---|---|
| `ACCESS_TOKEN_EXPIRE_MINUTES` | JWT access token TTL in minutes | `30` |
| `REFRESH_TOKEN_EXPIRE_DAYS` | Refresh token TTL in days | `30` |
| `CORS_ORIGINS` | Comma-separated origin allowlist | `http://localhost:3000,...` |
| `ADMIN_EMAILS` | Optional comma-separated bootstrap admin emails | `""` |
| `RATE_LIMIT_ENABLED` | Enable sliding-window rate limits | `true` |
| `AUTH_RATE_LIMIT_REQUESTS` | Auth requests per window per IP | `20` |
| `AUTH_RATE_LIMIT_WINDOW_SECONDS` | Auth rate limit window | `60` |
| `AI_RATE_LIMIT_REQUESTS` | AI/receipt requests per window per IP | `30` |
| `AI_RATE_LIMIT_WINDOW_SECONDS` | AI rate limit window | `60` |
| `LOGIN_MAX_FAILED_ATTEMPTS` | Failed logins before temporary lockout | `5` |
| `LOGIN_LOCKOUT_SECONDS` | Brute-force lockout duration | `300` |

## Email, AI & Uploads

- `BREVO_API_KEY`, `BREVO_FROM_EMAIL`, `RESEND_API_KEY`, `RESEND_FROM_EMAIL`, `SMTP_*`
- `PASSWORD_RESET_WEB_URL`, `EMAIL_VERIFICATION_WEB_URL`
- `AI_PROVIDER` (`auto` / `rules`), `GEMINI_API_KEY`, `GEMINI_MODEL`, `OLLAMA_BASE_URL`, `OCR_ENABLED`, `AI_MAX_UPLOAD_MB`

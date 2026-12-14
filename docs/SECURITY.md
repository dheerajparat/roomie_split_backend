# Security Architecture

## Authentication & Password Storage

- **Argon2id Password Hashing:** All new registrations, password resets, and password changes hash passwords with `argon2-cffi` (`Argon2id`). Existing bcrypt hashes are verified transparently on login and automatically re-hashed to Argon2id.
- **Password Policy:** Minimum 8 characters, maximum 128 characters, requires uppercase, lowercase, and numeric characters, and rejects common weak passwords.
- **Short-Lived JWT Access Tokens:** Default 30-minute lifetime (`ACCESS_TOKEN_EXPIRE_MINUTES`), carrying `sub`, `type="access"`, `ver` (`token_version`), `role`, and `jti`.
- **Rotated Hashed Refresh Tokens:** Opaque 48-byte tokens stored as HMAC-SHA256 digests (`refresh_tokens.token_hash`). Every `/auth/refresh` rotates the token atomically; replaying an already-rotated token revokes the entire `family_id`.
- **Session Invalidation:** `logout-all`, `change-password`, `reset-password`, `admin/reset-password`, deactivation, and deletion increment `users.token_version` and revoke all refresh tokens.

## Authorization & IDOR Protections

- Active room membership (`RoomMembership.status == ACCEPTED`) is enforced across all room, expense, budget, balance, settlement, analytics, and AI endpoints—including `DELETE /rooms/{room_id}/expenses/{expense_id}`.
- `GET /auth/upi-lookup` requires shared active room membership (`403 Forbidden` for non-roommates).
- `GET /auth/users/search` filters out deactivated accounts and masks `upi_id` and `phone_number` for non-roommates.
- The legacy unauthenticated `/auth/direct-reset-password` backdoor has been removed and replaced by `POST /auth/admin/reset-password` protected by `require_admin`.

## API & Transport Hardening

- **Rate Limiting & Brute-Force Protection:** Sliding-window per-IP rate limiting on `/auth/*` and `/ai/*` / `/receipts/*`, plus per-account/IP failed login lockouts (`429 Too Many Requests` with `Retry-After`).
- **CORS:** Production environment rejects wildcard `*` with `allow_credentials=True` and enforces explicit origin allowlists.
- **Security Headers:** `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, `Cache-Control: no-store` on `/auth/*`, `Strict-Transport-Security` in production, and `X-Request-ID` correlation.
- **Upload Security:** Streaming bounded read (`AI_MAX_UPLOAD_MB`) with magic-byte MIME validation (`PDF`, `JPEG`, `PNG`, `WEBP`, `GIF`).
- **Safe Logging & Errors:** Global exception handlers sanitize unhandled 500 errors; logs mask emails/identifiers and never emit passwords or tokens.

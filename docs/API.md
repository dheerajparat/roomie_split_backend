# API Reference

All endpoints are mounted under both `/api` (legacy mobile compatibility) and `/api/v1` (canonical versioned API).

## Health & Metadata

- `GET /health` — Liveness probe (`{"status": "healthy"}`)
- `GET /health/ready` — Database readiness probe (`200` or `503`)
- `GET /` — Service metadata

## Auth (`/api/v1/auth`)

- `POST /auth/register` — Register user, return short-lived access JWT + refresh token + user
- `POST /auth/login` — Authenticate (supports Argon2id & legacy bcrypt auto-upgrade), brute-force protected
- `POST /auth/refresh` — Rotate refresh token (with family reuse detection)
- `POST /auth/logout` — Revoke provided refresh token or bump session `token_version`
- `POST /auth/logout-all` — Increment `token_version` and revoke all active refresh tokens
- `POST /auth/change-password` — Verify current password, update to Argon2id, invalidate all sessions
- `POST /auth/forgot-password` — Issue single-use hashed password reset token & dispatch email
- `POST /auth/reset-password` — Validate hashed reset token, update password, invalidate all sessions
- `GET /auth/forgetpassword` — HTML password-reset form for email links
- `POST /auth/verify-email/request` — Send email verification link
- `POST /auth/verify-email` — Confirm single-use email verification token
- `POST /auth/admin/reset-password` — Authenticated admin-only password reset workflow
- `GET /auth/me` — Current user profile
- `PUT /auth/me/upi` — Update UPI ID & phone number
- `POST /auth/verify-upi` — Validate UPI handle format & PSP
- `GET /auth/upi-lookup` — Roommate-scoped UPI lookup (IDOR protected)
- `GET /auth/users/search` — Search active users (masks UPI/phone for non-roommates)

## Users (`/api/v1/users`)

- `GET /users/me`, `PATCH /users/me` — Read/update profile
- `POST /users/me/deactivate` — Deactivate own account and revoke sessions
- `DELETE /users/me` — Password-confirmed account deletion & PII anonymization
- `POST /users/{user_id}/activate`, `POST /users/{user_id}/deactivate` — Admin account management

## Rooms & Budgets (`/api/v1/rooms`)

- `POST /rooms`, `GET /rooms` (`?include_archived=&limit=&offset=`), `GET /rooms/{room_id}`, `DELETE /rooms/{room_id}`
- `PATCH /rooms/{room_id}/settings`, `POST /rooms/{room_id}/archive`, `POST /rooms/{room_id}/unarchive`
- `POST /rooms/{room_id}/invite`, `GET /rooms/invitations/pending`, `POST /rooms/invitations/{membership_id}/respond`
- `POST /rooms/join`, `GET /rooms/{room_id}/join-requests`, `POST /rooms/{room_id}/join-requests/{request_id}/respond`
- `PUT /rooms/{room_id}/members/{user_id}/role`, `POST /rooms/{room_id}/transfer-ownership`, `DELETE /rooms/{room_id}/members/{user_id}`
- `GET /rooms/{room_id}/budget`, `PUT /rooms/{room_id}/budget`, `PUT /rooms/{room_id}/budget/member`
- `GET /rooms/{room_id}/budget/history`, `GET /rooms/{room_id}/budget/utilization`
- `GET /rooms/{room_id}/activity` — Room activity audit logs

## Expenses & Recurring (`/api/v1/rooms/{room_id}`)

- `POST /rooms/{room_id}/expenses` — Create expense (supports `EQUAL`, `EXACT`, `UNEQUAL`, `PERCENTAGE`, `WEIGHTED`, `excluded_user_ids`, multi-payer `payers`, multi-currency)
- `GET /rooms/{room_id}/expenses` — List with `category`, `search`, `date_from`, `date_to`, `paid_by_id`, `sort_by`, `limit`, `offset`
- `PUT /rooms/{room_id}/expenses/{expense_id}`, `DELETE /rooms/{room_id}/expenses/{expense_id}`
- `POST /rooms/{room_id}/expenses/{expense_id}/duplicate`
- `POST /rooms/{room_id}/expenses/{expense_id}/approve`, `/reject`
- `GET /rooms/{room_id}/expenses/{expense_id}/history`
- `POST /rooms/{room_id}/expenses/{expense_id}/comments`, `GET .../comments`
- `POST /rooms/{room_id}/expenses/{expense_id}/attachments`, `GET .../attachments`
- `POST /rooms/{room_id}/expenses/{expense_id}/disputes`, `POST .../disputes/{dispute_id}/resolve`
- `POST /rooms/{room_id}/split-templates`, `GET /rooms/{room_id}/split-templates`
- `POST /rooms/{room_id}/recurring-expenses`, `GET .../recurring-expenses`, `POST .../{id}/pause`, `/resume`, `POST .../run-due`

## Balances & Settlements (`/api/v1/rooms/{room_id}`)

- `GET /rooms/{room_id}/balances` — Member totals (`Decimal`) and greedy debt simplification plan
- `POST /rooms/{room_id}/settle` — Record pending settlement (with over-settlement guard)
- `GET /rooms/{room_id}/settlements` (`?limit=&offset=`)
- `POST /rooms/{room_id}/settlements/{settlement_id}/verify` — Receiver approves (`PENDING -> APPROVED`)
- `POST /rooms/{room_id}/settlements/{settlement_id}/deny` — Receiver denies (`PENDING -> DENIED`)
- `POST /rooms/{room_id}/settlements/{settlement_id}/cancel` — Payer cancels (`PENDING -> CANCELLED`)

## Notifications, Analytics, Receipts, AI & Admin

- `GET /rooms/settlements/pending`, `GET /rooms/settlements/denied`
- `GET /notifications`, `GET /notifications/inbox`, `POST /notifications/{id}/read`, `POST /notifications/read-all`
- `GET /notifications/preferences`, `PUT /notifications/preferences`
- `POST /notifications/device-tokens`, `DELETE /notifications/device-tokens`
- `GET /analytics/rooms/{room_id}/summary`, `GET /analytics/rooms/{room_id}/weekly`, `GET /analytics/rooms/{room_id}/export/csv`, `GET /analytics/rooms/{room_id}/export/pdf`
- `POST /receipts/analyze`, `POST /ai/receipt/analyze`
- `POST /ai/chat`, `GET /ai/rooms/{room_id}/daily-summary`
- `GET /admin/audit-logs`

# NetScope Password Reset Architecture Plan

NetScope does not currently implement self-service password reset. This document records the
recommended secure architecture for adding it later without weakening the existing authentication
or password-security guarantees.

## 1. Data Model & Migration

Add a dedicated `password_reset_tokens` table:

- `id`: UUID primary key.
- `user_id`: UUID foreign key to `users.id` (`ON DELETE CASCADE`), indexed.
- `token_hash`: `VARCHAR(64)`, unique, indexed — SHA-256 hex digest of a cryptographically secure `secrets.token_urlsafe(32)` token. Raw tokens are **never** persisted.
- `created_at`: timezone-aware UTC timestamp.
- `expires_at`: timezone-aware UTC timestamp (recommended short TTL: **30–60 minutes**), indexed.
- `used_at`: nullable timezone-aware UTC timestamp.
- `revoked_at`: nullable timezone-aware UTC timestamp.

Also add a `password_changed_at` (or integer `session_version`) column to `users` so active sessions
can be invalidated cleanly whenever a password changes:

- Store `session_version` inside the Flask-Login session cookie.
- In `load_user()` / request guard, reject sessions whose `session_version` does not match `user.session_version`.

## 2. API Endpoints

1. `POST /api/v1/auth/forgot-password`
   - Accepts `{email}`.
   - Enforces sliding-window rate limits per IP and per normalized email hash (`429` + `Retry-After`).
   - Always returns a generic `202 Accepted` response (*"If an account exists for this email address, a password reset link has been sent."*) to prevent account enumeration.
   - If the user exists, revokes any previous active reset tokens for that user, stores a new hashed token, and sends a reset email via an SMTP email delivery service introduced alongside password reset.

2. `POST /api/v1/auth/reset-password`
   - Accepts `{token, password, password_confirm}`.
   - Uses `POST` (not `GET`) so email link scanners cannot consume single-use tokens.
   - Validates `token` hash, existence, `used_at is None`, `revoked_at is None`, and `expires_at > now()`.
   - Validates `password` and `password_confirm` with the exact same `validate_password_policy()` used for registration (complexity, blocklist, email-derived check, confirmation match).
   - Atomically:
     1. Updates `user.password_hash` with `hash_password(password)`.
     2. Increments `user.session_version` (invalidating all existing sessions).
     3. Sets `token.used_at = now()` and revokes all other active reset tokens for the user.
   - Sends a confirmation email notifying the user that their password was changed (without leaking tokens or secrets).
   - Clears the caller's session and redirects to `/login`.

## 3. Security Properties

- **Single-use & expiring**: Tokens expire in 30–60 minutes and cannot be reused after `used_at` or `revoked_at` is set.
- **Hashed at rest**: Compromise of the database does not expose usable reset links.
- **Rate-limited without permanent lockout**: Sliding-window limits per IP and email hash mitigate abuse without enabling permanent denial-of-service.
- **Enumeration-safe**: Forgot-password responds identically for existing and non-existing accounts.
- **Session invalidation**: Password changes immediately invalidate prior Flask-Login sessions via `session_version`.
- **Policy parity**: Reset passwords must satisfy the exact same password policy and blocklist rules as registration.
- **Auditability**: Log reset requests, completions, and invalid/expired attempts (never logging plaintext passwords or raw tokens).

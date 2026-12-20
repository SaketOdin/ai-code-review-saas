# ADR 0002: First-party auth with short-lived JWTs, rotating refresh tokens and cookie CSRF protection

- Status: accepted
- Date: 2026-12-18

## Context

Users sign in with email and password (no third-party identity provider, by requirement). The web app should not hold tokens in JavaScript-readable storage, and API clients (scripts, CI) need a non-cookie path.

## Decision

- **Passwords**: argon2id via `argon2-cffi`, hashed off the event loop (`asyncio.to_thread`). Login runs a dummy hash for unknown emails so timing does not reveal which emails exist, and rehashes when parameters change. Signup and login are rate-limited per client IP (`CRS_LOGIN_ATTEMPTS_PER_MINUTE`).
- **Access token**: HS256 JWT, 15 minutes, with `sub`, `iss`, `iat`, `exp` and a `jti`. An expired token returns 401 with `details.reason = "expired"`, which the web client uses to refresh once and retry.
- **Refresh token**: an opaque random value; only its SHA-256 is stored. Each refresh rotates it within a family. Presenting an already-rotated token is treated as theft: the whole family is revoked.
- **Cookies**: `crs_access` (httpOnly, SameSite=Lax), `crs_refresh` (httpOnly, SameSite=Strict, `Path=/api/v1/auth`), `crs_csrf` (readable). `Secure` is required in prod.
- **CSRF**: double-submit. Unsafe requests authenticated by cookie must send `X-CSRF-Token` equal to the `crs_csrf` cookie. A middleware also rejects unsafe requests whose `Origin` is not in the allow-list (the Stripe webhook path is exempt; it is authenticated by signature).
- **API clients**: `POST /api/v1/auth/token` returns a Bearer access token. Bearer requests skip CSRF, since browsers do not attach them automatically.
- **Same origin**: the browser calls the Next.js origin, and a route handler proxies `/api/v1/*` to FastAPI, so the cookies are first-party.
- **Authorization**: users belong to orgs with `owner`, `admin` or `member`. Every org-scoped route resolves an `OrgContext` from memberships; services check roles.

## Consequences

- No tokens in `localStorage`; XSS cannot read the session, though it could still act within the page, so the CSP-style headers and React escaping still matter.
- Revoking a user takes effect within the access-token lifetime (15 minutes) unless refresh families are revoked as well (logout does this).
- The proxy adds a hop, in exchange for avoiding cross-site cookies and CORS credential handling in the browser.

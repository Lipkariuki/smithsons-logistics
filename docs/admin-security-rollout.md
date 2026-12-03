# Administrator OTP and data protection rollout

Status: production migration 009 was applied and verified on 3 December 2026. The application release remains local pending approval of its exact backend and frontend commits. No production accounts, passwords, roles, financial amounts or SMS configuration have been changed. OTP and data-protection flags must remain at their current values during this infrastructure release; OTP must be disabled.

## Existing authentication and compatible changes

The existing `/login` uses phone and bcrypt password verification, signs HS256 JWTs with the unchanged `JWT_SECRET_KEY`, and grants a 30 minute bearer token. Authorization reads the current database role and rejects inactive accounts. There is no existing refresh token. The frontend stores those legacy short tokens in localStorage, removes them on expiration, and previously logged out only in the browser.

The existing administrator user screen already creates individual admin, owner and driver accounts. Keep using it; there is no additional role system or duplicated initial account. User administration still requires the existing admin role. Security changes require authentication within the last 10 minutes. For enrolled admins this means recent OTP verification. New or changed passwords have a minimum of eight characters and a maximum of 72 UTF-8 bytes; existing passwords and hashing behavior are preserved. New phone values must normalize to a valid international number and cannot duplicate existing Kenyan aliases.

Both `/login` and the compatible `/auth/login` alias preserve legacy login for non-enrolled users. The frontend uses the alias so a narrowly scoped `/auth` cookie is available. OTP is disabled by default. The initial allowlist must select the existing account associated with 0722760992; no account is created or role changed. Ambiguous historical phone aliases are refused rather than selecting an arbitrary account.

## OTP and trusted sessions

Enrolled admins first pass password verification. A six-digit cryptographically random code is sent through the existing `utils.sms.send_sms`, Africa's Talking client and sender environment configuration. There is no second provider implementation, fallback OTP or live test send.

Challenges persist only an HMAC of the code, a browser nonce digest, account fingerprint and timestamps. Codes expire after five minutes, have five attempts, are single-use and require a valid browser-bound challenge. Resend invalidates the earlier challenge. Delivery failure consumes the challenge and never issues a JWT. PostgreSQL row/advisory locks serialize verification, sending limits and concurrent actions across workers.

Verification creates a fixed ten-day session. A random credential is stored in a host-only HttpOnly cookie, while only its HMAC is stored in PostgreSQL. The cookie is Secure in production. The frontend keeps the associated ten-minute access JWT in memory and obtains another short token from `/auth/session` on refresh or access expiration. The legacy 12-hour client idle logout applies only to legacy sessions; it does not force a trusted admin into daily OTP. Neither refresh nor an ordinary return login advances the original ten-day expiry or recent-authentication timestamp. A fresh password and OTP is required when that period expires. A fresh OTP in the current browser revokes its previous session; other verified devices retain their own bounded sessions.

Logout revokes the server session before clearing client state. Password, phone, role and active-status changes revoke challenges/sessions; stored fingerprints additionally reject a session if its account changes outside these endpoints. Deactivation is checked on every authenticated request. Legacy JWTs are rejected after audited security changes. Enrolled admin accounts remain enrolled across phone corrections or a paused OTP pilot while security controls stay enabled.

## Database migration

Migration `migrations/009_admin_security.sql` is already applied in production. Its runner committed atomically after reconfirming the database cluster identity and restore-verified backup. All 22 original tables matched their pre-migration row counts and original-field content checksums; existing columns, constraints, indexes, triggers, functions and sequences were preserved. Production now has 27 tables. Do not rerun this migration during the application release. The migration created five security tables:

- `auth_otp_challenges`
- `auth_trusted_sessions`
- `security_rate_buckets`
- `security_audit_events`
- `security_action_receipts`

The only existing-table addition is `fuel_expenses.is_deleted boolean NOT NULL DEFAULT false`, because fuel previously had no archive field. No financial amounts, historical snapshots, PDFs, users or existing foreign keys are rewritten. User deactivation reuses `users.is_active/deleted_at`; ordinary expenses reuse `expenses.is_deleted`.

New security foreign keys use RESTRICT. Session/challenge expiry and attempt limits have database constraints. An audit trigger rejects UPDATE/DELETE of audit events. Ordinary APIs expose only read access to audits. Session credentials, OTPs, passwords and request bodies are never included in audit events. Request fingerprints use HMAC rather than an unkeyed password-containing request hash.

`SecurityBase` is separate from application metadata, so application startup does not automatically create these tables. Migration 009 must precede this release even with OTP disabled because the fuel model now expects its archive flag. Startup fails closed if enabled controls are missing their schema/configuration. The explicit runner is `python scripts/migrate_admin_security.py`; without `--apply` it opens no connection. An approved application uses a privately supplied `ADMIN_SECURITY_MIGRATION_URL`; nonlocal execution additionally requires `--allow-nonlocal`. The runner uses one transaction, bounded lock/statement timeouts and an advisory migration lock. Reapplying the SQL is tested locally.

## Destructive endpoint audit

| Endpoint or action | Protection |
| --- | --- |
| `DELETE /expenses/{id}` | Existing soft deletion retained; removal reason recorded; no row deletion |
| `POST /expenses/{id}/restore` | Admin-only restoration with a reason and audit |
| `DELETE /trips/{id}/fuel` | Required reason; archive flag replaces permanent deletion |
| `POST /trips/{id}/fuel/restore` | Restore original values with a reason; creating a replacement over an archived row is rejected |
| `DELETE /users/drivers/{id}` | Delegates to audited user deactivation; historical links retained |
| `PUT /users/{id}` and driver alias | Recent authentication for security fields; no self-deactivation; serialized last-active-admin protection; session revocation |
| Legacy raw DHL replacement | When security controls are enabled, reject existing-period permanent replacement with 409 before the legacy importer deletes anything; retain the existing manual-payslip guard too. Saved workbook versions and evidence attachment remain the safe correction paths. |
| Other orders, trips, vehicles, commissions, insurance, maintenance, monthly reports, workbook versions and statements | No new DELETE functionality introduced. Existing immutable/versioned financial correction paths retained. |

ORM hard deletion of protected business entities is rejected while controls are enabled. Fuel archives stay hidden even if OTP/security flags are paused. Active driver listings exclude deactivated drivers; their historical trips and relationships remain intact. Existing report queries exclude deleted expenses and the central ORM filter excludes archived fuel from active lists, joins and aggregate totals. Administrative archive access uses an explicit read option; `GET /security/archives` and `GET /security/audit` are admin-only and have bounded result counts.

Business mutation auditing records the actor, entity/ID, timestamp and safe field changes. Password/phone/email security changes record that the field changed, not its secret or contact values. Core monthly reports retain their existing immutable financial audit mechanisms.

## Abuse and duplicate controls

All limits are shared database windows, not process-local counters. Sending attempts count even if a provider times out. Fixed-window boundaries do not shorten the separately enforced 60-second challenge cooldown.

| Operation | Limit |
| --- | --- |
| Login | 20 attempts per normalized phone per 15 minutes; 100 per client IP per 15 minutes |
| OTP sending | 60-second per-account cooldown; 10 per account/phone per UTC day |
| OTP IP budgets | 30 per hour and 100 per day |
| OTP total budget | 500 per day |
| OTP resend requests | 30 per IP per five minutes, including invalid challenge IDs |
| OTP verification | Five attempts per challenge; 60 requests per IP per five minutes, including invalid challenge IDs |
| Session refresh | 120 requests per session per 15 minutes |
| Business writes | 120 per authenticated actor per minute |
| User creation | 30 per authenticated admin per hour |
| Manual report sends | 10 per admin per minute; 300 per day |
| Request-triggered SMS | 50 per actor per minute, 1000 per day; 10 per recipient per minute, 300 per day; 2000 batches globally per day |

IP limits use the server's trusted client address, never arbitrary forwarded headers. Validate Render's trusted proxy configuration before pilot activation; a shared proxy may otherwise group office users. Scheduled reminders keep their existing scheduler and deduplication rules. The added SMS budget applies to authenticated request-triggered sends; OTP has its own stricter sending budget.

User/order/trip/expense/commission/fleet/report/financial write APIs use durable actor-scoped reservations. An optional `Idempotency-Key` replays a completed JSON result and rejects reuse with a different body. Older clients receive identical-request protection for 60 seconds. Multipart financial imports retain their existing workbook-hash and database integrity guards as well. An in-flight or uncertain operation returns 409, never runs again blindly, and requires review. A 5xx after a possible business commit leaves its reservation pending. This deliberately favors avoiding double deductions or repeated SMS over an automatic retry. There is no ordinary admin API to erase pending reservations or audit history.

The frontend keeps the existing simple pages, adds the OTP step/cooldown/expiry, disables repeated login actions, reports sending failures and asks for a removal reason. No owner financial access or security dashboard is added.

## Configuration and rollout

Keep existing `DATABASE_URL`, `JWT_SECRET_KEY`, `AFRICASTALKING_USERNAME`, `AFRICASTALKING_API_KEY` and the established sender configuration unchanged. Additional settings are:

- `SECURITY_CONTROLS_ENABLED`: default false; enable after migration and deployment verification.
- `ADMIN_SMS_OTP_ENABLED`: default false; enable only for an approved pilot.
- `ADMIN_SMS_OTP_PHONES`: comma-separated pilot phones, normalized server-side. Initially select only the existing approved account.
- `ADMIN_SMS_OTP_ALL_ADMINS`: default false; do not enable during the initial pilot.
- `OTP_HMAC_KEY`: independently generated private secret, at least 32 characters. Generate locally with `python -c 'import secrets; print(secrets.token_urlsafe(48))'` in a private terminal and paste directly into Render. Never send it in chat or commit it. Retain it during rollback so trusted sessions remain readable.
- `SECURITY_FRONTEND_ORIGINS`: exact authorized browser origins, matching the actual frontend deployment.
- `AUTH_COOKIE_SAMESITE`: default lax. Prefer the Smithsons frontend and API custom domains under the same site. Separate Render sites require Secure/SameSite=None and a real-browser third-party-cookie check; if cookies are blocked, stop the pilot rather than storing a long-lived bearer token in localStorage.
- `APP_ENV=production` remains required for Secure cookies.

After approval of exact application commits: verify the already-applied migration state without further DDL, deploy backend first with OTP disabled and all data-protection flags unchanged, complete read-only authentication/reporting checks, then deploy frontend and verify login, navigation, fleet/user pages, saved payslips and logout. Do not exercise archive, restore or financial mutation controls during production verification. Approve a specific pilot SMS test before enabling OTP for the existing initial account. Verify actual sender acceptance and handset receipt, second-device verification, refresh, logout and ten-day expiry behavior. Only then expand the allowlist. Do not enable all administrators at once.

## Rollback

Before enrolling anyone, leave OTP disabled. Application rollback must keep an archive-aware backend if any fuel entry has been archived; older binaries would otherwise include those retained entries in active totals. A return to the earlier application pair is safe only after verifying that no fuel archives, OTP enrollments or security revocations depend on the new code. Keep the additive schema and all records. Do not drop archive fields, security tables or audit events.

After enrollment, keep `SECURITY_CONTROLS_ENABLED=true`, the HMAC key and a backend that enforces enrollment/session revocation. Pausing `ADMIN_SMS_OTP_ENABLED` blocks new password-only login for enrolled administrators; existing verified sessions remain valid until expiry/revocation. Use maintenance mode and repair the OTP path if an enrolled user cannot authenticate. Do not downgrade to a password-only binary, remove enrollment history, clear rate budgets as a bypass, restore hardcoded credentials or turn both flags off to regain access.

## Verification

The local fixture creates only synthetic accounts in a randomly named schema on loopback PostgreSQL and mocks the existing SMS sender. It includes the initial phone number solely as a synthetic fixture; no production account is created or changed. `tests/test_admin_security.py` covers challenge expiry/single-use/attempts, concurrent verification, shared limits, delivery failure, fixed session expiry, browser binding, logout/revocation, enrollment retention, recent authentication, roles, last-admin protection, duplicate/uncertain writes, archival totals/restoration and migration preservation/idempotency. `tests/serve_admin_security_fixture.py` is a separate local-only server and is never mounted by production.

The native Chromium workflow checks real API login, wrong-code rejection, HttpOnly persistence, no admin localStorage JWT, refresh without another SMS, second-browser denial, logout and owner/driver admin-route denial. Financial formulas, immutable PDF rendering and SMS sender behavior are covered by the existing regression suite. Final run counts are recorded in the delivery report.

SMS OTP is a practical reuse of the current provider, not phishing-resistant authentication. Its delivery and SIM-swap risks remain; no insecure recovery bypass is included. See [OWASP MFA guidance](https://cheatsheetseries.owasp.org/cheatsheets/Multifactor_Authentication_Cheat_Sheet.html) and [FastAPI cookie settings](https://fastapi.tiangolo.com/reference/response/).

## Local results and changed files

The complete backend run passed 270 tests with 14 skipped. The final focused security run passed all 28 cases, including the additional legacy-schema migration preservation case. Existing configuration and SMS safety checks passed all 20 cases. Frontend verification passed 25 unit tests, 23 browser regressions and eight real-API Chromium workflow checks. The production build passed with its existing large-bundle warning. No provider credentials or private keys were found by the scoped pattern scan. These are local results, not claims of production OTP delivery or production cookie compatibility.

Backend changes: `main.py`, `models.py`, `routers/auth.py`, `routers/admin_sessions.py`, `routers/security_audit.py`, `routers/users.py`, `routers/expenses.py`, `routers/trips.py`, `routers/fleet.py`, `services/admin_security.py`, `services/business_protection.py`, `services/security_requests.py`, `services/dhl_import.py`, `utils/sms.py`, `migrations/009_admin_security.sql`, `scripts/migrate_admin_security.py`, `tests/test_admin_security.py`, `tests/serve_admin_security_fixture.py`, `tests/test_production_safety.py` and this rollout note.

Frontend changes: `src/pages/LoginPage.jsx`, `src/utils/axiosAuth.js`, `src/components/ProtectedRoute.jsx`, `src/components/IdleLogout.jsx`, `src/layouts/SidebarLayout.jsx`, `src/pages/partners/PartnerOrdersDashboard.jsx`, `src/pages/ExpensesPage.jsx`, `src/pages/admin/AdminDashboard.jsx`, `src/pages/admin/AdminUsersPage.jsx`, `tests/adminSecurity.real.browser.test.mjs`, `tests/authLogging.browser.test.mjs` and `tests/monthlyExpenses.browser.test.mjs`.

Reproduce the dedicated backend checks with an explicit loopback-only `SECURITY_TEST_URL` and `python -m unittest discover -s tests -p test_admin_security.py`. For native browser checks, start `tests/serve_admin_security_fixture.py` with that disposable database and a local Vite frontend on port 8069 pointing to the synthetic API on port 8073. Supply `PLAYWRIGHT_MODULE` and `CHROME_PATH`, then run the frontend's `tests/adminSecurity.real.browser.test.mjs`. The fixture intercepts every SMS and rejects nonlocal database targets. Never mount its synthetic helpers in the application or run it against production.

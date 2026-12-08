# Smithsons SMS password reset release

Prepared locally on 8 December 2026. Local release commits are authorized; production approval is required for migration 010, pushes, deployment, recovery enrollment and SMS testing. Existing production passwords and flags have not been changed.

## Implemented behavior

The login card adds Forgot password. Recovery uses the registered phone, a six-digit code, and a new password. Codes expire five minutes after creation, allow five attempts, and are single-use. Verification creates a purpose-specific grant that expires at the original challenge deadline. Codes, browser credentials and grants are stored as HMAC digests; frontend recovery credentials stay in memory.

The same generic response is sent before account lookup or provider work for eligible, unknown, inactive, unverified and provider-failure cases. Request cooldown and phone/IP budgets apply to all numbers; eligible deliveries also reserve the shared login-OTP account/global SMS budgets. Origin checks, bounded inputs and verification/completion IP limits remain enforced.

Reset requires an active account and an independently verified binding to its current registered phone. No existing account is automatically enrolled. A different active administrator must record an ownership-verification reference; a 24-hour cooling period follows enrollment. A trusted session or login OTP cannot authorize recovery. Public reset remains unavailable by default through PASSWORD_RESET_ENABLED=false.

Successful reset uses existing bcrypt hashing, revokes trusted sessions and outstanding login/reset challenges, records a safe audit event and sets a durable user token cutoff. Previously issued JWTs are rejected even if security flags are later paused. No replacement JWT is issued: fresh sign-in is required. Passwords must have at least 12 characters, at most 72 UTF-8 bytes, and pass basic predictable-password checks. Reusing the current password is rejected.

Ordinary API phone changes now return 409 after recent-authentication checking. Independent identity/phone ownership verification must precede an operator-reviewed change and recovery re-enrollment. Direct database changes to password, phone, role or active status revoke authentication through a database trigger; phone changes also revoke recovery enrollment. No phone-change recovery bypass is provided.

## Schema and preservation

Migration 010 adds nullable users.auth_revoked_before and two separate tables: auth_recovery_phones and auth_password_reset_challenges. It installs the account-security revocation trigger. It does not update existing passwords, enroll accounts, backfill verification or touch business/financial tables. The runner wraps the SQL in one transaction, with advisory locking and lock/statement timeouts. Migration 009 must already exist. Rerunning 010 is tested locally.

This backend release requires migration 010 even while recovery is disabled. Startup explicitly rejects a missing recovery schema rather than failing during an authentication request. Retain all historical recovery/audit records during rollback.

## Credential inspection

No hardcoded administrator password or production password-authentication fallback was found in the runtime login path. Explicit bootstrap still requires BOOTSTRAP_ADMIN_PASSWORD and never changes an existing account. Shared owner/driver CSV password defaults and shared driver seeding were removed; new CSV accounts require individual password values. Import failure output omits raw exceptions and SQL parameters.

Existing production password hashes have not been checked against historical defaults: production access was not used for this task. Before rollout, perform an approved private account review, identify accounts only by restricted internal IDs, and arrange individual password rotation for any known shared/default passwords. Never log candidate passwords or hashes. Existing administrator identities must be assigned individually; the application cannot prove that two people are not sharing an account.

## Local verification

All SMS was mocked. Tests use synthetic users and disposable local PostgreSQL schemas.

- 26 password-reset checks: expiry, five attempts including fifth-attempt success, code/grant replay, purpose separation, account enumeration, response-before-provider ordering, aliases/cooldown, daily quotas, provider failure, concurrent requests/verification/completion, enrollment/cooling, phone edits, password strength, JWT/session/code revocation, secret-free audit, migration rerun/preservation and startup prerequisite.
- 28 existing administrator-security regressions.
- 20 production-safety and SMS configuration regressions, plus one focused CSV import entrypoint check during release preparation.
- 20 existing monthly-expense parser/calculation regressions.
- 25 frontend unit checks.
- Real Chromium with real local API/PostgreSQL: four browser scenarios cover request/cooldown, wrong/correct OTP, password confirmation/reset, old-password rejection, fresh login and logout. No production requests are permitted by the browser test.
- Frontend production build passes; existing large-bundle warning remains.

## Exact release sequence

1. Review these local changes and approve migration 010 and the isolated backend/frontend release commits. Exclude financial workbooks, output directories, private connection files and unrelated untracked documents.
2. Privately verify the active Render smithsons-logistics DATABASE_URL targets the intended Railway PostgreSQL database. Create a fresh custom-format backup and restore-test it. Rehearse 010 against that restore and compare existing table counts and account hashes before production approval.
3. With separately approved execution, set PASSWORD_RESET_MIGRATION_URL privately for the runner and run `python -m scripts.migrate_password_reset --apply --allow-nonlocal`. The runner never loads a fallback URL. Verify both tables, the nullable column and trigger; compare existing users, financial records and saved documents. Never redeploy Railway PostgreSQL.
4. Deploy the approved backend first with PASSWORD_RESET_ENABLED absent/false. Keep JWT_SECRET_KEY, API URL, OTP pilot flags and existing data-protection settings unchanged. Verify login, permissions, reporting and saved PDFs using read-only requests. Do not touch smithsons-logistics-1.
5. Verify an existing strong OTP_HMAC_KEY is configured privately (minimum 32 characters), without printing or rotating it. Keep SECURITY_CONTROLS_ENABLED=true. Use the existing SECURITY_FRONTEND_ORIGINS allowlist; no cookie/CORS/API URL change is required for the browser-bound reset credentials.
6. Independently verify the pilot account and its registered phone with a different active administrator. After explicit account-specific approval, run `python -m scripts.enroll_recovery_phone --apply --allow-nonlocal --user-id USER_ID --reviewer-id REVIEWER_ID --reference APPROVED_REFERENCE` with RECOVERY_ENROLLMENT_URL configured privately and the same OTP_HMAC_KEY as the backend. Use a non-sensitive evidence reference, not identity documents or secrets. This command does not change users.phone or passwords. Allow the 24-hour cooling period; if no independent administrator exists, stop for a separately approved enrollment process.
7. Separately approve PASSWORD_RESET_ENABLED=true. Only independently enrolled accounts become eligible, so recovery can be piloted without enabling administrator login OTP. Deploy the approved frontend only after the matching backend is healthy and the reset pilot is ready. All administrator OTP flags remain unchanged.
8. Separately authorize one live reset SMS and password change for the pilot account. Confirm delivery, fresh sign-in and old-session rejection before enrolling others. Review delivery/audit outcomes without logging codes, passwords, grants or tokens.

## Rollback

Disable PASSWORD_RESET_ENABLED to stop recovery requests without changing login OTP or data-protection flags. Keep migration 010, password hashes, cutoff timestamps and audit history. Revert the frontend if needed. Prefer a backend correction that retains token-cutoff enforcement: rolling back to the previous backend after real resets would lose cutoff validation and could accept older JWTs until expiry. Do not undo password changes or restore the database over current business data. No signing-key rotation is part of this feature.

## Limits and approvals

SMS cannot eliminate SIM-swap risk. Independent verification, enrollment cooling, quotas and safe phone-change restrictions reduce risk; accounts with suspected SIM compromise require operator review. Provider acceptance is not proof of handset delivery. There is no external carrier SIM-change feed or automated ownership verification in this release.

Production migration, code release, recovery enrollment, feature activation and live SMS/password-reset pilot remain separate approval gates. No production account or financial record was modified during implementation.

## Release preparation gate

The release contains 17 backend files and four frontend files. Only password recovery, required revocation/enrollment safeguards, removal of shared-password seed defaults, focused tests and this handoff are included. Financial workbooks, generated outputs, local environment files and unrelated documents remain outside the release.

Migration 010 is compatible with the checked-in migration 009 definitions: users has an integer ID; auth_otp_challenges and auth_trusted_sessions contain user_id and consumed_at/revoked_at respectively. Its new trigger does not replace migration 009's immutable security-audit trigger. It adds no financial columns and executes no UPDATE against existing data during application. PostgreSQL takes a brief users table lock for ALTER TABLE and trigger installation; the runner uses a five-second lock timeout and rolls back the whole transaction on failure. CREATE IF NOT EXISTS does not prove a partially installed schema is correct: compare exact columns, constraints and existing function/trigger names on the live database before approval.

Live schema verification and the private known-default administrator-password check are blocked while /private/tmp/smithsons-production-db-url is unavailable. Do not substitute old credentials from conversation history. Restore the current public URL privately with mode 0600 and confirm it matches Render before opening a read-only transaction. Never report password candidates or hashes; report restricted account IDs only if a match is found. A match requires controlled individual rotation, not an automatic password change.

PASSWORD_RESET_ENABLED is absent/false by code default. ADMIN_SMS_OTP_ENABLED and ADMIN_SMS_OTP_ALL_ADMINS were last user-confirmed absent/false, and SECURITY_CONTROLS_ENABLED was user-activated and verified via authenticated audit HTTP 200 on 8 December. These are last verified production observations, not a fresh provider environment read. Reconfirm those three existing settings plus PASSWORD_RESET_ENABLED before deployment; do not change JWT signing, CORS, API URL or OTP flags.

Pilot enrollment for the existing administrator uses its existing canonical registered number, not a new account or phone edit. Confirm one unambiguous active administrator record for 0722760992 and its +254 alias; independently check identity and phone ownership with a different active administrator. Record a non-sensitive evidence reference through the operator helper only after enrollment approval. The database enforces eligible_after >= verified_at + 24 hours and verified_by != user_id. No SMS or password change occurs at enrollment. If another independently authorized active administrator is unavailable, stop for an explicitly approved recovery-enrollment decision; never self-enroll or backdate the cooldown.

For the fresh backup, use pg_dump custom format through a mode-0600 temporary PostgreSQL service/passfile generated from the privately restored URL; do not put the URL/password in command arguments, shell history or logs. Write a timestamped dump outside both repositories in a mode-0700 directory with dump mode 0600. Verify with pg_restore --list, restore into isolated local PostgreSQL, and compare full existing table counts and schema. Apply 010 only to that isolated restore for rehearsal, then compare users (including password hashes privately), business records, statement/PDF metadata and stored-file bytes where applicable. Only after explicit migration approval run the production runner from the approved backend commit and verify the same preservation checks. Never restore a backup over live production as routine rollback.

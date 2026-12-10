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


## Initial administrator enrollment preparation

Local follow-up prepared on 9 December 2026. This changes the initial enrollment path because the two existing administrator accounts are controlled by the same person. It does not represent MIRITI as an independent reviewer. No production access, migration, approval record, phone verification, feature activation, password change or live SMS was performed in this follow-up.

The initial deployment owner can approve exactly one existing active administrator with an unambiguous registered Kenyan mobile. Approval is made through a privileged operator command, not an HTTP endpoint or admin self-approval button. The singleton approval expires after 48 hours if unused and cannot be reassigned through the application. The reference records the real deployment-owner authorization; it must not claim independent review. Existing independent recovery enrollment closes this initial bootstrap path. This is a one-time initial enrollment facility, not a general recovery bypass for locked accounts.

Approval alone does not mark a phone verified or start cooling. The approved administrator must sign in using the existing password, with authentication less than ten minutes old, then open Users and select Send phone verification code. The server derives the phone from the approved existing account; no replacement phone can be supplied. A purpose-isolated, browser-bound six-digit SMS code expires in five minutes, permits five attempts and is single-use. Resend invalidates the old challenge and uses the existing cooldown/account/phone/IP/global SMS budgets. Provider failures cannot verify the phone.

Only successful code verification records verified_at and eligible_after = verified_at + 24 hours. It creates no JWT, changes no password, and never emits the login-OTP enrollment event. Password recovery remains blocked through cooling and while PASSWORD_RESET_ENABLED is false. After cooling, the existing reset flow can use this verified phone proof even when the temporary bootstrap flag is disabled. Other users still require independently verified recovery enrollment; no users are bulk-enrolled from the contact list.

### Migration 011

`011_recovery_bootstrap.sql` adds one singleton table, auth_recovery_bootstrap. It keeps auth_recovery_phones and its different-reviewer constraint unchanged. It updates the existing revocation function without removing the users trigger or changing business tables. A phone change revokes the bootstrap proof permanently, including if the number later changes back. Password/account security changes before verification revoke the pending approval; after verified proof, a password reset preserves current phone ownership but still revokes all existing authentication via migration 010. Existing audit integrity and financial calculations are unchanged.

The migration runner is `python -m scripts.migrate_recovery_bootstrap`; its default mode opens no connection. Approved application uses RECOVERY_BOOTSTRAP_MIGRATION_URL privately and `--apply --allow-nonlocal`. It checks migration 010 prerequisites and runs with a single transaction, advisory lock and bounded lock/statement timeouts. No production migration has been authorized in this follow-up. Apply 011 before enabling bootstrap or password recovery on this code version. With both features disabled, existing login and reporting continue without querying the new table.

### Controlled release and pilot

1. Review the local changes and approve isolated commits, migration 011 and deployment separately. Reconfirm the active Railway target, take a fresh backup and restore-test it, then rehearse 011 and compare existing records. Preserve migration 010 and all previous data.
2. After explicit execution approval, apply 011 and verify the new table is empty, the revocation function is correct and original data is unchanged. Deploy backend first, verify existing login/reporting, then deploy the optional Users card. Keep SECURITY_CONTROLS_ENABLED=true, PASSWORD_RESET_ENABLED=false, ADMIN_SMS_OTP_ENABLED=false, ADMIN_SMS_OTP_ALL_ADMINS=false and RECOVERY_BOOTSTRAP_ENABLED absent/false. Keep the API URL, CORS, cookies and signing key unchanged.
3. Privately verify OTP_HMAC_KEY is present and at least 32 characters, plus the existing provider/origin configuration. Never print secret values. After account-specific deployment-owner approval, run `python -m scripts.approve_recovery_bootstrap --apply --allow-nonlocal --user-id 1 --reference APPROVED_NON_SENSITIVE_REFERENCE` in the active backend's operator environment, using RECOVERY_ENROLLMENT_URL privately. Recheck account 1 is still the intended active administrator before execution. This records authorization only; no phone is verified, no cooling begins and no SMS is sent.
4. Separately approve temporary RECOVERY_BOOTSTRAP_ENABLED=true and one live verification SMS. The administrator signs out/in, opens Users and requests a code. Enter the code only in the application. Successful verification displays the actual eligible-after date/time and preserves the password. Record that outcome; never backdate verification or treat the mocked test codes as real approval. If the approval expires or is revoked, stop for an operator review rather than clearing it automatically.
5. Leave password reset and login OTP disabled during the full 24 hours. Disable the temporary bootstrap flag after verification. After the cooling deadline and separate activation/SMS-test approval, enable PASSWORD_RESET_ENABLED only and exercise the existing Forgot password flow. Login OTP remains disabled.

Rollback: disable RECOVERY_BOOTSTRAP_ENABLED to stop new verification requests. Keep the singleton row, audit trail, phone revocation protections and schema. Do not erase an approval to reassign it or shorten cooling. Leave PASSWORD_RESET_ENABLED=false if recovery must be paused. Do not roll back to a backend that ignores token revocation after real password resets.

### Focused local results

27 bootstrap checks cover operator approval and singleton scope, fresh authentication/roles/origin, separation from reset codes and login OTP, expiry/browser binding/five attempts, resend invalidation and shared quotas, provider failures, concurrent requests/verification, persisted cooling, phone/account-change revocation, mature-proof reset, strict database expiry/cooling constraints, runner prerequisites/application and preservation of existing accounts/independent-review rules. Existing password-reset regressions passed 26 checks, and administrator-security regressions passed 28 checks. All SMS was mocked in disposable local PostgreSQL schemas.

Real Chromium against the local API passed four workflow scenarios: password-only login and card availability without auto-send; wrong/correct verification codes; persisted cooling with no repeated enrollment; unchanged password/login OTP behavior. Existing frontend unit checks passed 25 tests, and the production build passed with the existing bundle-size warning. No financial calculation source file was modified.

## Admin managed phone verification

Prepared locally on 10 December 2026. No production accounts, phone proofs, flags or SMS were changed. Deployment and live SMS remain subject to approval.

Admins use the existing Users page to select an active existing user and choose Verify Phone or Resend Code. A recent administrator login is required. The phone comes only from the existing user record; the request cannot nominate a different number. The recipient signs into their own account and uses the verification prompt shown on authenticated admin, partner and driver pages. The admin receives status only, never the OTP or recipient browser credential. There is no direct mark-verified API.

A recipient-only claim binds a temporary browser credential to the challenge. Codes are six digits, expire five minutes after creation, allow five attempts, and are consumed on success. Resends replace older codes and use the existing phone/account/IP/global SMS budgets and 60-second cooldown. The existing durable request protection also deduplicates repeated admin actions. Unknown, inactive, ambiguous and already-verified accounts are rejected without sending. An existing valid proof is never refreshed merely to restart cooling.

Successful recipient verification writes the existing auth_recovery_phones record with the initiating admin as verified_by and a recipient-SMS reference. The immutable audit records the initiating admin, requested/sent timestamps, actual recipient completion, verification method and eligible-after timestamp. It does not claim an independent identity review. The recipient must be different from the initiating admin to preserve the existing database constraint; an unverified admin needs another existing admin to initiate. The sole-owner bootstrap remains the separate initial-owner path, and its completed phone proof is recognized without rewriting or restarting it.

Admin statuses are Not Verified, SMS Sent, Verified, Cooling Period and Recovery Ready. Sending is shown while the provider request is pending. Cooling starts only on successful OTP submission and lasts 24 hours. Recovery Ready requires both elapsed cooling and PASSWORD_RESET_ENABLED=true; otherwise an eligible phone is shown as Verified with recovery disabled. Completed phone verification never activates login OTP or changes a password/session. Users who cannot currently authenticate cannot use this enrollment flow; already-locked-out unverified accounts still require an authorized separate recovery/onboarding process.

### Reused storage and deployment control

No migration is required. Purpose-prefixed phone challenges reuse auth_password_reset_challenges with separate HMAC domains; password-reset verification explicitly rejects these IDs. Completion consumes the phone challenge without issuing a reset grant or changing the reset challenge's verified/grant fields. New proofs reuse auth_recovery_phones, retaining its 24-hour and different-initiator constraints. Initiator metadata comes from the existing immutable audit records. Existing account-change triggers already invalidate pending challenges and revoke changed-phone proof.

ADMIN_PHONE_VERIFICATION_ENABLED defaults false and is independent of login OTP, password-reset activation and the sole-owner bootstrap flag. Enabling it requires SECURITY_CONTROLS_ENABLED=true, the existing strong OTP_HMAC_KEY, existing migrations 009–011 and correct SMS/origin settings. Keep all flags unchanged during code deployment; activate this new feature only after explicit approval. No code creates Karis or any other production account; existing/future active accounts use the same workflow after ordinary account creation.

After release approval, deploy the backend first and verify existing login, roles, reports and saved PDFs read-only. Deploy the frontend only after backend checks pass. Enabling the new flag sends no messages automatically; each admin send/resend is an explicit action. Any live SMS must be authorized. Keep PASSWORD_RESET_ENABLED and administrator login OTP flags unchanged. Roll back by disabling ADMIN_PHONE_VERIFICATION_ENABLED while retaining completed proofs/audit/history and the backend's existing token-revocation checks. No database rollback is needed.

### Endpoints and changed files

- GET /users/phone-verifications: admin-only bounded batch status, with no challenge credentials.
- POST /users/{user_id}/phone-verification: admin-only initiation/resend to the registered phone.
- GET /auth/phone-verification/status: the signed-in user's own status.
- POST /auth/phone-verification/claim: recipient-only browser binding; sends no SMS.
- POST /auth/phone-verification/verify: recipient-only OTP submission and cooling start.

Backend: main.py; routers/phone_verification.py; services/phone_verification.py; services/admin_security.py; services/password_reset.py; services/recovery_bootstrap.py. Tests/support: tests/test_phone_verification.py and tests/serve_admin_security_fixture.py. Frontend: src/App.jsx; src/components/UserPhoneVerification.jsx; src/pages/admin/AdminUsersPage.jsx; tests/adminPhoneVerification.real.browser.test.mjs. This handoff is also updated. No financial, payslip, trip, fleet or SMS-sender implementation was changed.

Focused local verification: 30 new workflow checks, 26 password-reset regressions, 44 sole-owner/bootstrap checks and 28 existing authentication/security checks passed (128 backend checks total). Five real-browser scenarios passed against the local API/disposable PostgreSQL using separate admin/recipient sessions, with SMS mocked. Existing frontend unit checks passed 25 tests and the production build passed with its existing bundle-size warning. Batch status avoids per-user query growth; expired/provider-failed requests cannot create proof, and expired/reset/login codes cannot cross verification purposes. No production request was used for these tests.

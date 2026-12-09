-- Local preparation only. Separate approval required before production application.
-- One deployment-owner-approved initial account; no fabricated second reviewer.
CREATE TABLE IF NOT EXISTS auth_recovery_bootstrap (
 id integer PRIMARY KEY CHECK(id = 1),
 user_id integer NOT NULL UNIQUE REFERENCES users(id) ON DELETE RESTRICT,
 phone_digest text NOT NULL, account_digest text NOT NULL,
 approval_reference text NOT NULL CHECK(length(trim(approval_reference)) >= 8),
 approved_at timestamp NOT NULL, approval_expires_at timestamp NOT NULL,
 challenge_id text UNIQUE, browser_digest text, code_digest text,
 requested_at timestamp, expires_at timestamp,
 attempts integer NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 5),
 delivered_at timestamp, verified_at timestamp, eligible_after timestamp, revoked_at timestamp,
 CHECK(approval_expires_at > approved_at AND approval_expires_at <= approved_at + interval '48 hours'),
 CHECK((challenge_id IS NULL AND browser_digest IS NULL AND code_digest IS NULL AND requested_at IS NULL AND expires_at IS NULL AND delivered_at IS NULL)
    OR (challenge_id IS NOT NULL AND browser_digest IS NOT NULL AND code_digest IS NOT NULL AND requested_at IS NOT NULL
        AND expires_at IS NOT NULL AND expires_at > requested_at AND expires_at <= requested_at + interval '5 minutes')),
 CHECK((verified_at IS NULL AND eligible_after IS NULL)
    OR (verified_at IS NOT NULL AND delivered_at IS NOT NULL AND eligible_after IS NOT NULL AND eligible_after >= verified_at + interval '24 hours'))
);
CREATE OR REPLACE FUNCTION revoke_changed_account_security() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE stamp timestamp := clock_timestamp() AT TIME ZONE 'UTC';
BEGIN
 IF NEW.phone IS DISTINCT FROM OLD.phone OR NEW.password_hash IS DISTINCT FROM OLD.password_hash
    OR NEW.role IS DISTINCT FROM OLD.role OR NEW.is_active IS DISTINCT FROM OLD.is_active THEN
  NEW.auth_revoked_before := greatest(stamp,coalesce(NEW.auth_revoked_before,stamp));
  UPDATE auth_trusted_sessions SET revoked_at=stamp WHERE user_id=OLD.id AND revoked_at IS NULL;
  UPDATE auth_otp_challenges SET consumed_at=stamp WHERE user_id=OLD.id AND consumed_at IS NULL;
  UPDATE auth_password_reset_challenges SET consumed_at=stamp WHERE user_id=OLD.id AND consumed_at IS NULL;
  UPDATE auth_recovery_bootstrap SET revoked_at=stamp
   WHERE user_id=OLD.id AND revoked_at IS NULL
    AND (verified_at IS NULL OR NEW.phone IS DISTINCT FROM OLD.phone);
  IF NEW.phone IS DISTINCT FROM OLD.phone THEN
   UPDATE auth_recovery_phones SET revoked_at=stamp WHERE user_id=OLD.id AND revoked_at IS NULL;
  END IF;
 END IF;
 RETURN NEW;
END $$;

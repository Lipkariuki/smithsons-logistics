-- Local preparation only. Explicit approval required before production application.
-- No existing account is enrolled and no existing password/role is changed.
ALTER TABLE users ADD COLUMN IF NOT EXISTS auth_revoked_before timestamp;
CREATE TABLE IF NOT EXISTS auth_recovery_phones (
 user_id integer PRIMARY KEY REFERENCES users(id) ON DELETE RESTRICT,
 phone_digest text NOT NULL, verified_at timestamp NOT NULL,
 eligible_after timestamp NOT NULL, verified_by integer NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
 verification_reference text NOT NULL CHECK(length(trim(verification_reference)) >= 8), revoked_at timestamp,
 CHECK(verified_by <> user_id), CHECK(eligible_after >= verified_at + interval '24 hours')
);
CREATE TABLE IF NOT EXISTS auth_password_reset_challenges (
 id text PRIMARY KEY, user_id integer REFERENCES users(id) ON DELETE RESTRICT,
 phone_digest text NOT NULL, browser_digest text NOT NULL, code_digest text NOT NULL,
 account_digest text, created_at timestamp NOT NULL, expires_at timestamp NOT NULL,
 attempts integer NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 5),
 delivered_at timestamp, verified_at timestamp, grant_digest text, consumed_at timestamp,
 CHECK(expires_at > created_at AND expires_at <= created_at + interval '5 minutes'),
 CHECK((verified_at IS NULL AND grant_digest IS NULL) OR
       (verified_at IS NOT NULL AND grant_digest IS NOT NULL AND delivered_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS ix_auth_password_reset_challenges_user_id ON auth_password_reset_challenges(user_id);
CREATE INDEX IF NOT EXISTS ix_auth_password_reset_phone_created ON auth_password_reset_challenges(phone_digest,created_at DESC);
CREATE OR REPLACE FUNCTION revoke_changed_account_security() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE stamp timestamp := clock_timestamp() AT TIME ZONE 'UTC';
BEGIN
 IF NEW.phone IS DISTINCT FROM OLD.phone OR NEW.password_hash IS DISTINCT FROM OLD.password_hash
    OR NEW.role IS DISTINCT FROM OLD.role OR NEW.is_active IS DISTINCT FROM OLD.is_active THEN
  NEW.auth_revoked_before := greatest(stamp,coalesce(NEW.auth_revoked_before,stamp));
  UPDATE auth_trusted_sessions SET revoked_at=stamp WHERE user_id=OLD.id AND revoked_at IS NULL;
  UPDATE auth_otp_challenges SET consumed_at=stamp WHERE user_id=OLD.id AND consumed_at IS NULL;
  UPDATE auth_password_reset_challenges SET consumed_at=stamp WHERE user_id=OLD.id AND consumed_at IS NULL;
  IF NEW.phone IS DISTINCT FROM OLD.phone THEN
   UPDATE auth_recovery_phones SET revoked_at=stamp WHERE user_id=OLD.id AND revoked_at IS NULL;
  END IF;
 END IF;
 RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS users_security_revocation ON users;
CREATE TRIGGER users_security_revocation BEFORE UPDATE OF phone,password_hash,role,is_active ON users
FOR EACH ROW EXECUTE FUNCTION revoke_changed_account_security();

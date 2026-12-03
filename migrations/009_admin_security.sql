-- Local preparation only. Run using an explicit transaction on the verified target.
-- Five new security tables plus one fuel archive flag. No financial values or historical rows are changed.
ALTER TABLE fuel_expenses ADD COLUMN IF NOT EXISTS is_deleted boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS auth_otp_challenges (
 id text PRIMARY KEY, user_id integer NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
 phone_digest text NOT NULL, code_digest text NOT NULL, browser_digest text NOT NULL,
 account_digest text NOT NULL, created_at timestamp NOT NULL, expires_at timestamp NOT NULL,
 attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 5),
 consumed_at timestamp, delivered_at timestamp,
 CHECK (expires_at > created_at AND expires_at <= created_at + interval '5 minutes')
);
CREATE INDEX IF NOT EXISTS ix_auth_otp_challenges_user_id ON auth_otp_challenges(user_id);
CREATE TABLE IF NOT EXISTS auth_trusted_sessions (
 id text PRIMARY KEY, user_id integer NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
 credential_digest text NOT NULL UNIQUE, account_digest text NOT NULL,
 created_at timestamp NOT NULL, verified_at timestamp NOT NULL,
 expires_at timestamp NOT NULL, revoked_at timestamp,
 CHECK (expires_at > created_at AND expires_at <= created_at + interval '10 days')
);
CREATE INDEX IF NOT EXISTS ix_auth_trusted_sessions_user_id ON auth_trusted_sessions(user_id);
CREATE TABLE IF NOT EXISTS security_rate_buckets (
 id text PRIMARY KEY, count integer NOT NULL CHECK(count >= 0), expires_at timestamp NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_security_rate_buckets_expires_at ON security_rate_buckets(expires_at);
CREATE TABLE IF NOT EXISTS security_audit_events (
 id text PRIMARY KEY, actor_id integer REFERENCES users(id) ON DELETE RESTRICT,
 action text NOT NULL, record_type text NOT NULL, record_id text NOT NULL,
 created_at timestamp NOT NULL, details jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_security_audit_record ON security_audit_events(record_type,record_id,created_at);
CREATE TABLE IF NOT EXISTS security_action_receipts (
 id text PRIMARY KEY, actor_id integer NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
 request_digest text NOT NULL, created_at timestamp NOT NULL, status integer, response_json jsonb
);
CREATE OR REPLACE FUNCTION protect_security_audit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'Security audit events are immutable'; END $$;
DROP TRIGGER IF EXISTS security_audit_immutable ON security_audit_events;
CREATE TRIGGER security_audit_immutable BEFORE UPDATE OR DELETE ON security_audit_events
FOR EACH ROW EXECUTE FUNCTION protect_security_audit();

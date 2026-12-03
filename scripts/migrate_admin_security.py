"""Reviewable 009 migration runner. Production requires separate approval."""
import argparse
import os
from pathlib import Path
from urllib.parse import urlsplit
import psycopg


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--allow-nonlocal', action='store_true')
    args = parser.parse_args()
    if not args.apply:
        print('Review migrations/009_admin_security.sql. No connection opened.')
        return
    url = os.environ.get('ADMIN_SECURITY_MIGRATION_URL')
    if not url:
        parser.error('Set ADMIN_SECURITY_MIGRATION_URL privately')
    if urlsplit(url).hostname not in {'localhost','127.0.0.1','::1'} and not args.allow_nonlocal:
        parser.error('Nonlocal execution requires separate approval and --allow-nonlocal')
    with psycopg.connect(url) as conn:
        conn.execute("SET LOCAL lock_timeout='5s'")
        conn.execute("SET LOCAL statement_timeout='120s'")
        conn.execute('SELECT pg_advisory_xact_lock(736282,9)')
        conn.execute((Path(__file__).resolve().parents[1]/'migrations/009_admin_security.sql').read_text())
        expected = {'auth_otp_challenges','auth_trusted_sessions','security_rate_buckets','security_audit_events','security_action_receipts'}
        tables = {r[0] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname=current_schema()")}
        if not expected.issubset(tables):
            raise RuntimeError('Security schema verification failed; transaction rolled back')
    print('Security migration committed atomically. No financial amounts changed.')


if __name__ == '__main__':
    main()

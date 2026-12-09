"""Explicit migration 011 runner. Production requires separate approval."""
import argparse,os
from pathlib import Path
from urllib.parse import urlsplit
import psycopg

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true');parser.add_argument('--allow-nonlocal',action='store_true')
    args=parser.parse_args()
    if not args.apply:
        print('Review migrations/011_recovery_bootstrap.sql; no connection opened.');return
    url=os.getenv('RECOVERY_BOOTSTRAP_MIGRATION_URL')
    if not url:parser.error('Set RECOVERY_BOOTSTRAP_MIGRATION_URL privately')
    if urlsplit(url).hostname not in {'localhost','127.0.0.1','::1'} and not args.allow_nonlocal:
        parser.error('Nonlocal execution requires separate approval and --allow-nonlocal')
    with psycopg.connect(url) as c:
        c.execute("SET LOCAL lock_timeout='5s'");c.execute("SET LOCAL statement_timeout='120s'")
        c.execute('SELECT pg_advisory_xact_lock(736282,11)')
        prerequisites = c.execute("SELECT to_regclass('auth_recovery_phones') IS NOT NULL, to_regclass('auth_password_reset_challenges') IS NOT NULL, EXISTS(SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='users' AND column_name='auth_revoked_before'), EXISTS(SELECT 1 FROM pg_trigger WHERE tgrelid='users'::regclass AND tgname='users_security_revocation')").fetchone()
        if not all(prerequisites):
            raise RuntimeError('Migration 010 must be applied before migration 011.')
        c.execute((Path(__file__).resolve().parents[1]/'migrations/011_recovery_bootstrap.sql').read_text())
    print('Recovery bootstrap schema committed atomically; no approval, verification, password change or SMS.')

if __name__=='__main__':main()

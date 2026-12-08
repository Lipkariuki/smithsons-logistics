"""Explicit migration 010 runner. Production requires separate approval."""
import argparse,os
from pathlib import Path
from urllib.parse import urlsplit
import psycopg

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true');parser.add_argument('--allow-nonlocal',action='store_true')
    args=parser.parse_args()
    if not args.apply:
        print('Review migrations/010_password_reset.sql; no connection opened.');return
    url=os.getenv('PASSWORD_RESET_MIGRATION_URL')
    if not url:parser.error('Set PASSWORD_RESET_MIGRATION_URL privately')
    if urlsplit(url).hostname not in {'localhost','127.0.0.1','::1'} and not args.allow_nonlocal:
        parser.error('Nonlocal execution requires separate approval and --allow-nonlocal')
    with psycopg.connect(url) as c:
        c.execute("SET LOCAL lock_timeout='5s'");c.execute("SET LOCAL statement_timeout='120s'")
        c.execute('SELECT pg_advisory_xact_lock(736282,10)')
        c.execute((Path(__file__).resolve().parents[1]/'migrations/010_password_reset.sql').read_text())
    print('Password-reset schema committed atomically; no accounts enrolled or passwords changed.')

if __name__=='__main__':main()

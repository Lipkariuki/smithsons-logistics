"""Explicit deployment-owner approval for one existing initial admin, no SMS.

This does not verify a phone. Fresh authentication and SMS verification in the
application remain required before the 24-hour cooling period can start.
"""
import argparse
import os
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--apply', action='store_true')
    p.add_argument('--allow-nonlocal', action='store_true')
    p.add_argument('--user-id', type=int)
    p.add_argument('--reference')
    args = p.parse_args()
    if not args.apply:
        print('No connection opened. Deployment-owner approval is required; this command never verifies a phone or sends SMS.')
        return
    raw = os.getenv('RECOVERY_ENROLLMENT_URL')
    if not raw:
        p.error('Set RECOVERY_ENROLLMENT_URL privately')
    url = make_url(raw)
    if url.host not in {'localhost', '127.0.0.1', '::1'} and not args.allow_nonlocal:
        p.error('Nonlocal approval requires separate authorization and --allow-nonlocal')
    if not args.user_id or not args.reference:
        p.error('Existing administrator ID and non-sensitive approval reference required')
    from models import User
    from services.recovery_bootstrap import approve
    with Session(create_engine(url, hide_parameters=True)) as db:
        user = db.query(User).filter(User.id == args.user_id).with_for_update().one()
        approve(db, user, args.reference)
        db.commit()
    print('Initial approval recorded for 48 hours. No phone verified, cooling started, password changed or SMS sent.')


if __name__ == '__main__':
    main()

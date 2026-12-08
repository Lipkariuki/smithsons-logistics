"""Enroll only after independently verified identity/phone ownership; no SMS.

This is a privileged operator workflow, never an admin HTTP endpoint. A second
active administrator and a recorded verification reference are required. Merely
running this command does not constitute an ownership check. Production use
requires explicit account-specific approval; it never changes users.phone.
"""
import argparse,os
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--apply',action='store_true');p.add_argument('--allow-nonlocal',action='store_true')
    p.add_argument('--user-id',type=int);p.add_argument('--reviewer-id',type=int);p.add_argument('--reference')
    a=p.parse_args()
    if not a.apply:print('Independent ownership verification and explicit enrollment approval are required; no connection opened.');return
    raw=os.getenv('RECOVERY_ENROLLMENT_URL')
    if not raw:p.error('Set RECOVERY_ENROLLMENT_URL privately')
    u=make_url(raw)
    if u.host not in {'localhost','127.0.0.1','::1'} and not a.allow_nonlocal:p.error('Production requires separate approval and --allow-nonlocal')
    if not all([a.user_id,a.reviewer_id,a.reference]):p.error('User, independent reviewer and verification reference are required')
    from services.password_reset import enroll
    from models import User
    with Session(create_engine(u,hide_parameters=True)) as db:
        user=db.query(User).filter(User.id==a.user_id).with_for_update().one()
        reviewer=db.get(User,a.reviewer_id)
        if not reviewer:p.error('Independent reviewer not found')
        enroll(db,user,reviewer,a.reference);db.commit()
    print('Recovery enrollment recorded with a 24-hour cooling period; no password or registered phone changed.')

if __name__=='__main__':main()

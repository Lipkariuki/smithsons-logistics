"""Purpose-isolated recovery built on the shared OTP HMAC, quotas and SMS sender.

No phone is automatically trusted. Enrollment requires an independent ownership
check; binding to the current phone is enforced on every recovery operation.
"""
import hmac
import os
import secrets
from datetime import timedelta
from sqlalchemy import Column, String, Integer, DateTime, Text
from fastapi import HTTPException
from services import admin_security as sec

GENERIC = 'If this active account is eligible for recovery, a code will be sent to its verified phone.'

class RecoveryPhone(sec.SecurityBase):
    __tablename__ = 'auth_recovery_phones'
    user_id = Column(Integer, primary_key=True)
    phone_digest = Column(String, nullable=False)
    verified_at = Column(DateTime, nullable=False)
    eligible_after = Column(DateTime, nullable=False)
    verified_by = Column(Integer, nullable=False)
    verification_reference = Column(Text, nullable=False)
    revoked_at = Column(DateTime)

class ResetChallenge(sec.SecurityBase):
    __tablename__ = 'auth_password_reset_challenges'
    id = Column(String, primary_key=True)
    user_id = Column(Integer, index=True)
    phone_digest = Column(String, nullable=False)
    browser_digest = Column(String, nullable=False)
    code_digest = Column(String, nullable=False)
    account_digest = Column(String)
    created_at = Column(DateTime, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    attempts = Column(Integer, nullable=False, default=0)
    delivered_at = Column(DateTime)
    verified_at = Column(DateTime)
    grant_digest = Column(String)
    consumed_at = Column(DateTime)


def enabled():
    return os.getenv('PASSWORD_RESET_ENABLED', 'false').lower() == 'true'


def require_enabled():
    if not enabled():
        raise HTTPException(404, 'Not found')
    # Reset must not lose rate limiting/audit protection when a flag is paused.
    if not sec.enabled():
        raise HTTPException(503, 'Account recovery is temporarily unavailable.')
    sec.digest('reset-configuration-check')


def validate_password(value):
    if len(value) < 12 or len(value.encode('utf-8')) > 72:
        raise HTTPException(400, 'Use at least 12 characters and at most 72 UTF-8 bytes.')
    compact = value.casefold().strip()
    if compact in {'password1234','password12345','123456789012','qwerty123456','smithsons123','smithsons1234'} or len(set(compact)) < 4:
        raise HTTPException(400, 'Choose a less predictable password or a longer passphrase.')


def enroll(db, user, reviewer, reference):
    """Operator-only helper; never exposed as an ordinary admin API.

    A reference is evidence of an already completed independent identity and
    phone-ownership check, not proof produced by merely editing users.phone.
    """
    if reviewer.id == user.id or reviewer.role != 'admin' or not reviewer.is_active:
        raise HTTPException(403, 'An independent active administrator must verify recovery enrollment.')
    if not user.is_active or not reference or len(reference.strip()) < 8:
        raise HTTPException(400, 'Active account and independent verification reference required.')
    import re
    number = sec.phone(user.phone)
    if not re.fullmatch(r'\+254[17]\d{8}', number):
        raise HTTPException(400, 'A registered Kenyan mobile number is required.')
    sec.lock(db, 'recovery-enrollment:' + str(user.id))
    old = db.get(RecoveryPhone, user.id)
    stamp = sec.now()
    values = dict(phone_digest=sec.digest('recovery-phone:' + number), verified_at=stamp,
                  eligible_after=stamp + timedelta(hours=24), verified_by=reviewer.id,
                  verification_reference=reference.strip(), revoked_at=None)
    if old:
        for key,value in values.items():setattr(old,key,value)
    else:db.add(RecoveryPhone(user_id=user.id, **values))
    sec.audit(db, reviewer.id, 'recovery_phone_enrolled', 'user', user.id,
              {'independently_verified':True,'cooling_period_hours':24})


def eligible(db, user):
    if not user or not user.is_active:
        return False
    record = db.get(RecoveryPhone,user.id)
    if record and not record.revoked_at and record.eligible_after <= sec.now() and hmac.compare_digest(record.phone_digest, sec.digest('recovery-phone:' + sec.phone(user.phone))):
        return True
    from services.recovery_bootstrap import proof_eligible
    return proof_eligible(db, user)


def request_code(db, request, number):
    number = sec.phone(number)
    stamp = sec.now()
    ip = request.client.host if request.client else 'unknown'
    phone_id = sec.digest(number)
    # Every number follows exactly this request path. Account lookup, account
    # quotas and SMS happen only AFTER the generic HTTP response has been sent.
    sec.limit(db, 'otp-ip-hour:' + ip, 30, 3600)
    sec.limit(db, 'otp-ip-day:' + ip, 100, 86400)
    sec.limit(db, 'otp-minute:phone:' + phone_id, 1, 60)
    sec.limit(db, 'otp-day:phone:' + phone_id, 10, 86400)
    sec.lock(db,'reset-phone:' + phone_id)
    previous = db.query(ResetChallenge).filter(ResetChallenge.phone_digest==phone_id).order_by(ResetChallenge.created_at.desc()).first()
    if previous and (stamp-previous.created_at).total_seconds()<60:
        db.commit()
        raise HTTPException(429,'Too many requests. Please try again later.',headers={'Retry-After':'60'})
    challenge_id,browser=secrets.token_hex(24),secrets.token_urlsafe(32)
    code=f'{secrets.randbelow(1000000):06d}'
    db.add(ResetChallenge(id=challenge_id,user_id=None,phone_digest=phone_id,
        browser_digest=sec.digest('reset-browser:'+browser),code_digest=sec.digest('reset-code:'+challenge_id+':'+code),
        account_digest=None,created_at=stamp,expires_at=stamp+timedelta(minutes=5),attempts=0))
    db.commit()
    response={'message':GENERIC,'challenge_id':challenge_id,'browser_token':browser,'expires_in':300,'resend_after':60}
    return response, (challenge_id,code,number)


def deliver(challenge_id, code, number, session_factory):
    """Runs after the generic HTTP response; provider latency/failure is private."""
    from models import User
    from utils.sms import send_sms
    try:
        with session_factory() as db:
            sec.lock(db, 'reset-phone:' + sec.digest(number))
            ch=db.query(ResetChallenge).filter(ResetChallenge.id==challenge_id).with_for_update().first()
            if not ch or ch.consumed_at or ch.expires_at<=sec.now():return
            newer=db.query(ResetChallenge.id).filter(ResetChallenge.phone_digest==ch.phone_digest,ResetChallenge.created_at>ch.created_at).first()
            if newer:return
            variants={number}
            if number.startswith('+254'):variants.update({number[1:],'0'+number[4:]})
            matches=db.query(User).filter(User.phone.in_(variants)).all()
            user=matches[0] if len(matches)==1 else None
            if not eligible(db,user):return
            try:
                sec.limit(db,'otp-minute:account:'+str(user.id),1,60)
                sec.limit(db,'otp-day:account:'+str(user.id),10,86400)
                sec.limit(db,'otp-global-day',500,86400)
            except HTTPException as exc:
                if exc.status_code==429:return
                raise
            db.query(ResetChallenge).filter(ResetChallenge.user_id==user.id,ResetChallenge.id!=ch.id,ResetChallenge.consumed_at.is_(None)).update({'consumed_at':sec.now()})
            ch.user_id=user.id;ch.account_digest=sec.account_digest(user)
            db.commit()
            # Shared helper logs only sanitized provider diagnostics.
            result=send_sms([sec.phone(user.phone)],f'Smithsons Logistics password reset code: {code}. Expires in 5 minutes. Never share this code.')
            # Lock only after the external call. A concurrent request/password or
            # phone change must never resurrect a consumed challenge.
            db.expire_all()
            ch=db.query(ResetChallenge).filter(ResetChallenge.id==challenge_id).with_for_update().one()
            if ch.consumed_at or ch.expires_at<=sec.now():return
            if isinstance(result,dict) and not result.get('error'):
                ch.delivered_at=sec.now()
                sec.audit(db,user.id,'password_reset_code_sent','user',user.id)
            else:
                ch.consumed_at=sec.now()
                sec.audit(db,user.id,'password_reset_delivery_failed','user',user.id)
            db.commit()
    except Exception:
        import logging
        logging.getLogger(__name__).warning('Password reset delivery could not be completed')


def locked_challenge(db, identity, browser):
    if identity.startswith("pv"):
        raise HTTPException(400, "Invalid or expired reset code. Request a new code.")
    from models import User
    candidate=db.get(ResetChallenge,identity)
    user=None
    if candidate and candidate.user_id:
        # NO KEY UPDATE serializes password changes without blocking FK key-share
        # locks needed when a concurrent login creates a trusted session.
        user=db.query(User).filter(User.id==candidate.user_id).with_for_update(key_share=True).first()
    ch=db.query(ResetChallenge).filter(ResetChallenge.id==identity).populate_existing().with_for_update().first()
    if not ch or not user or not eligible(db,user) or ch.consumed_at or ch.expires_at<=sec.now() or (ch.attempts>=5 and not ch.verified_at) or not ch.delivered_at or ch.account_digest!=sec.account_digest(user) or not hmac.compare_digest(ch.browser_digest,sec.digest('reset-browser:'+browser)):
        raise HTTPException(400,'Invalid or expired reset code. Request a new code.')
    return ch,user


def verify_code(db, identity, browser, code):
    ch,user=locked_challenge(db,identity,browser)
    if ch.verified_at:raise HTTPException(400,'Invalid or expired reset code. Request a new code.')
    ch.attempts+=1
    if not hmac.compare_digest(ch.code_digest,sec.digest('reset-code:'+ch.id+':'+code)):
        db.commit()
        raise HTTPException(400,'Invalid or expired reset code. Request a new code.')
    grant=secrets.token_urlsafe(48)
    ch.verified_at=sec.now();ch.grant_digest=sec.digest('reset-grant:'+grant)
    ch.code_digest=sec.digest('reset-invalidated:'+secrets.token_urlsafe(32))
    db.commit()
    return {'reset_token':grant,'expires_in':max(0,int((ch.expires_at-sec.now()).total_seconds()))}


def complete(db, identity, browser, grant, password):
    from routers.auth import get_password_hash,verify_password
    validate_password(password)
    ch,user=locked_challenge(db,identity,browser)
    if not ch.verified_at or not ch.grant_digest or not hmac.compare_digest(ch.grant_digest,sec.digest('reset-grant:'+grant)):
        raise HTTPException(400,'Invalid or expired reset code. Request a new code.')
    if verify_password(password,user.password_hash):
        raise HTTPException(400,'Choose a new password different from the current password.')
    user.password_hash=get_password_hash(password)
    # Always set a durable cutoff, independent of login OTP/data-protection flags.
    sec.revoke(db,user.id)
    sec.audit(db,user.id,'password_reset_completed','user',user.id,{'all_sessions_revoked':True})
    db.commit()

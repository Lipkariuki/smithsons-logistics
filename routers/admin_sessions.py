"""Pilot OTP and fixed-lifetime trusted sessions; all SMS uses the existing sender."""
import hmac
import secrets
from datetime import timedelta
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from database import get_db
from services import admin_security as sec

router = APIRouter(prefix='/auth', tags=['Authentication'])

class CodeInput(BaseModel):
    challenge_id: str = Field(min_length=32, max_length=64)
    code: str = Field(pattern=r'^\d{6}$')

class ResendInput(BaseModel):
    challenge_id: str = Field(min_length=32, max_length=64)


def issue_challenge(db, user, request, response):
    sec.check_origin(request)
    stamp = sec.now()
    sec.lock(db, 'challenge-user:' + str(user.id))
    previous = db.query(sec.Challenge).filter(sec.Challenge.user_id == user.id).order_by(sec.Challenge.created_at.desc()).first()
    if previous and (stamp - previous.created_at).total_seconds() < 60:
        raise HTTPException(429, 'Please wait 60 seconds before requesting another code.', headers={'Retry-After': '60'})
    _sms_limits(db, user.id, user.phone, request)
    # Invalidate previous challenges before issuing a replacement.
    db.query(sec.Challenge).filter(sec.Challenge.user_id == user.id, sec.Challenge.consumed_at.is_(None)).update({'consumed_at': stamp})
    challenge_id, browser = secrets.token_hex(24), secrets.token_urlsafe(32)
    code = f'{secrets.randbelow(1000000):06d}'
    challenge = sec.Challenge(id=challenge_id, user_id=user.id,
        phone_digest=sec.digest(sec.phone(user.phone)), code_digest=sec.digest(challenge_id + ':' + code),
        browser_digest=sec.digest(browser), account_digest=sec.account_digest(user),
        created_at=stamp, expires_at=stamp + timedelta(minutes=5), attempts=0)
    db.add(challenge)
    sec.audit(db, user.id, 'otp_requested', 'user', user.id)
    db.commit()  # reserve cooldown/daily limits before the external provider call
    _deliver(db, challenge, user.phone, code)
    response.set_cookie('smithsons_challenge', browser, max_age=300, **sec.cookies())
    return {'otp_required': True, 'challenge_id': challenge_id, 'expires_in': 300, 'resend_after': 60}


def _sms_limits(db, user_id, number, request):
    # Failed delivery counts too; do not retry a possibly accepted SMS without cooldown.
    ip = request.client.host if request.client else 'unknown'  # never trust arbitrary X-Forwarded-For
    for scope in ('account:' + str(user_id), 'phone:' + sec.digest(sec.phone(number))):
        sec.limit(db, 'otp-minute:' + scope, 1, 60)
        sec.limit(db, 'otp-day:' + scope, 10, 86400)
    sec.limit(db, 'otp-ip-hour:' + ip, 30, 3600)
    sec.limit(db, 'otp-ip-day:' + ip, 100, 86400)
    sec.limit(db, 'otp-global-day', 500, 86400)


def _deliver(db, challenge, number, code):
    from utils.sms import send_sms
    result = send_sms([number], f'Smithsons Logistics login code: {code}. Expires in 5 minutes. Do not share this code.')
    if not isinstance(result, dict) or result.get('error'):
        challenge.consumed_at = sec.now()
        db.commit()
        raise HTTPException(503, 'We could not send the login code. Please wait a minute and try again.')
    challenge.delivered_at = sec.now()
    db.commit()


def _challenge(db, request, identity):
    sec.check_origin(request)
    value = request.cookies.get('smithsons_challenge', '')
    challenge = db.query(sec.Challenge).filter(sec.Challenge.id == identity).with_for_update().first()
    if (not challenge or not value or challenge.consumed_at or not challenge.delivered_at
            or challenge.expires_at <= sec.now() or challenge.attempts >= 5
            or not hmac.compare_digest(challenge.browser_digest, sec.digest(value))):
        raise HTTPException(401, 'Invalid or expired code. Please sign in again.')
    from models import User
    user = db.get(User, challenge.user_id)
    if not user or not user.is_active or not sec.requires_otp(db, user) or challenge.account_digest != sec.account_digest(user):
        raise HTTPException(401, 'Invalid or expired code. Please sign in again.')
    return challenge, user


def _token(user, session):
    from routers.auth import create_access_token
    # Refresh never advances auth_time or the absolute ten-day expiry.
    stamp = sec.now()
    remaining = min(timedelta(minutes=10), session.expires_at - stamp)
    return {'access_token': create_access_token({'sub': str(user.id), 'role': user.role,
        'sid': session.id, 'auth_time': sec.epoch(session.verified_at)}, remaining),
        'token_type': 'bearer', 'trusted_session': True, 'expires_in': int(remaining.total_seconds())}


@router.post('/otp/verify')
def verify(payload: CodeInput, request: Request, response: Response, db: Session = Depends(get_db)):
    if not sec.otp_enabled():
        raise HTTPException(404, 'Not found')
    sec.check_origin(request)
    sec.limit(db, 'verify-ip:' + (request.client.host if request.client else 'unknown'), 60, 300)
    db.commit()  # invalid/missing challenges must still consume verification budget
    challenge, user = _challenge(db, request, payload.challenge_id)
    challenge.attempts += 1
    if not hmac.compare_digest(challenge.code_digest, sec.digest(challenge.id + ':' + payload.code)):
        db.commit()
        raise HTTPException(401, 'Invalid or expired code. Please try again.')
    stamp = sec.now()
    previous_credential = request.cookies.get(sec.session_cookie())
    if previous_credential:
        previous = db.query(sec.TrustedSession).filter(sec.TrustedSession.credential_digest == sec.digest(previous_credential)).with_for_update().first()
        if previous and previous.user_id == user.id:
            previous.revoked_at = stamp
    challenge.consumed_at = stamp
    credential = secrets.token_urlsafe(48)
    session = sec.TrustedSession(id=secrets.token_hex(24), user_id=user.id,
        credential_digest=sec.digest(credential), account_digest=sec.account_digest(user),
        created_at=stamp, verified_at=stamp, expires_at=stamp + timedelta(days=10))
    db.add(session)
    sec.audit(db, user.id, 'otp_verified', 'user', user.id)
    db.commit()
    response.set_cookie(sec.session_cookie(), credential, max_age=864000, **sec.cookies())
    response.delete_cookie('smithsons_challenge', **sec.cookies())
    response.headers['Cache-Control'] = 'no-store'
    return _token(user, session)


@router.post('/otp/resend')
def resend(payload: ResendInput, request: Request, response: Response, db: Session = Depends(get_db)):
    if not sec.otp_enabled():
        raise HTTPException(404, 'Not found')
    sec.check_origin(request)
    sec.limit(db, 'resend-ip:' + (request.client.host if request.client else 'unknown'), 30, 300)
    db.commit()
    candidate = db.get(sec.Challenge, payload.challenge_id)
    if candidate:
        sec.lock(db, 'challenge-user:' + str(candidate.user_id))
    challenge, user = _challenge(db, request, payload.challenge_id)
    # A fresh challenge invalidates the old code and binds a new browser nonce.
    return issue_challenge(db, user, request, response)


@router.post('/session')
def refresh(request: Request, response: Response, db: Session = Depends(get_db)):
    sec.check_origin(request)
    user, session = sec.session_user(db, request.cookies.get(sec.session_cookie()))
    sec.limit(db, 'session-refresh:' + session.id, 120, 900)
    db.commit()
    response.headers['Cache-Control'] = 'no-store'
    return _token(user, session)


@router.post('/logout', status_code=204)
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    sec.check_origin(request)
    credential = request.cookies.get(sec.session_cookie())
    if credential:
        try:
            user, session = sec.session_user(db, credential)
            session.revoked_at = sec.now()
            sec.audit(db, user.id, 'logout', 'session', session.id)
            db.commit()
        except HTTPException as exc:
            if exc.status_code != 401:
                raise
    response.delete_cookie(sec.session_cookie(), **sec.cookies())
    response.delete_cookie('smithsons_challenge', **sec.cookies())

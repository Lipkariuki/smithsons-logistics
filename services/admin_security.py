"""Database-backed pilot security. No SMS is sent except through utils.sms.

Separate metadata prevents the legacy create_all startup from silently applying
security migrations. Apply reviewed migrations 009 and 010 before this release.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
from contextvars import ContextVar

actor_context = ContextVar("security_actor", default=None)
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import Column, String, Integer, DateTime, Text, JSON, select, text
from sqlalchemy.orm import DeclarativeBase

class SecurityBase(DeclarativeBase):
    pass

class Challenge(SecurityBase):
    __tablename__ = 'auth_otp_challenges'
    id = Column(String, primary_key=True)
    user_id = Column(Integer, nullable=False, index=True)
    phone_digest = Column(String, nullable=False)
    code_digest = Column(String, nullable=False)
    browser_digest = Column(String, nullable=False)
    account_digest = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    attempts = Column(Integer, nullable=False, default=0)
    consumed_at = Column(DateTime)
    delivered_at = Column(DateTime)

class TrustedSession(SecurityBase):
    __tablename__ = 'auth_trusted_sessions'
    id = Column(String, primary_key=True)
    user_id = Column(Integer, nullable=False, index=True)
    credential_digest = Column(String, nullable=False, unique=True)
    account_digest = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False)
    verified_at = Column(DateTime, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    revoked_at = Column(DateTime)

class Bucket(SecurityBase):
    __tablename__ = 'security_rate_buckets'
    id = Column(String, primary_key=True)
    count = Column(Integer, nullable=False)
    expires_at = Column(DateTime, nullable=False, index=True)

class Audit(SecurityBase):
    __tablename__ = 'security_audit_events'
    id = Column(String, primary_key=True)
    actor_id = Column(Integer)
    action = Column(String, nullable=False)
    record_type = Column(String, nullable=False)
    record_id = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False)
    details = Column(JSON, nullable=False)

class Action(SecurityBase):
    __tablename__ = 'security_action_receipts'
    id = Column(String, primary_key=True)
    actor_id = Column(Integer, nullable=False)
    request_digest = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False)
    status = Column(Integer)
    response_json = Column(JSON)


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)

def epoch(stamp):
    return stamp.replace(tzinfo=timezone.utc).timestamp()

def enabled():
    return os.getenv('SECURITY_CONTROLS_ENABLED', 'false').lower() == 'true' or otp_enabled()

def otp_enabled():
    return os.getenv('ADMIN_SMS_OTP_ENABLED', 'false').lower() == 'true'

def phone(value):
    value = re.sub(r'[\s()-]', '', value or '')
    if re.fullmatch(r'0[17]\d{8}', value):
        return '+254' + value[1:]
    if re.fullmatch(r'254[17]\d{8}', value):
        return '+' + value
    return value

def pilot(user):
    if not otp_enabled() or user.role != 'admin':
        return False
    allowed = {phone(p) for p in os.getenv('ADMIN_SMS_OTP_PHONES', '').split(',') if p.strip()}
    return phone(user.phone) in allowed or os.getenv('ADMIN_SMS_OTP_ALL_ADMINS', 'false').lower() == 'true'

def requires_otp(db, user):
    if user.role != 'admin':
        return False
    if pilot(user):
        return True
    # Keep enrolled accounts protected when the pilot is paused or a phone is
    # corrected. SECURITY_CONTROLS_ENABLED stays on during safe rollback.
    return enabled() and db.query(Audit.id).filter(Audit.action == 'otp_verified',
        Audit.record_type == 'user', Audit.record_id == str(user.id)).first() is not None


def digest(value):
    # HMAC prevents offline six-digit brute force from a database-only disclosure.
    key = os.getenv('OTP_HMAC_KEY', '')
    if len(key) < 32:
        raise HTTPException(503, 'Login verification is not configured. Contact an administrator.')
    return hmac.new(key.encode(), value.encode(), hashlib.sha256).hexdigest()

def account_digest(user):
    return hashlib.sha256(json.dumps([user.password_hash, phone(user.phone), user.role, user.is_active]).encode()).hexdigest()

def lock(db, name):
    # Transaction lock across all Gunicorn workers, never a process-local limiter.
    if db.bind.dialect.name == 'postgresql':
        number = int.from_bytes(hashlib.sha256(name.encode()).digest()[:8], 'big', signed=True)
        db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': number})

def limit(db, name, maximum, seconds):
    stamp = now()
    window = int(epoch(stamp)) // seconds
    key = hashlib.sha256(f'{name}:{window}'.encode()).hexdigest()
    lock(db, 'bucket:' + key)
    bucket = db.get(Bucket, key)
    if bucket is None:
        bucket = Bucket(id=key, count=0, expires_at=stamp + timedelta(seconds=seconds))
        db.add(bucket)
    if bucket.count >= maximum:
        db.commit()  # preserve earlier rate reservations in the same request
        raise HTTPException(429, 'Too many requests. Please try again later.', headers={'Retry-After': str(seconds)})
    bucket.count += 1
    db.flush()

def audit(db, actor, action, kind, record_id, details=None):
    # Callers must whitelist before/after fields. Never pass request bodies.
    db.add(Audit(id=secrets.token_hex(16), actor_id=actor, action=action,
                 record_type=kind, record_id=str(record_id), created_at=now(), details=details or {}))

def bearer(request):
    parts = request.headers.get('authorization', '').split(None, 1)
    return parts[1] if len(parts) == 2 and parts[0].lower() == 'bearer' else ''


def check_origin(request):
    allowed = {x.strip() for x in os.getenv('SECURITY_FRONTEND_ORIGINS',
        'https://smithsons.co.ke,https://www.smithsons.co.ke,https://smithsons-logistics-frontend.onrender.com,http://localhost:5173').split(',')}
    if request.headers.get('origin') not in allowed or request.headers.get('x-smithsons-client') != 'web':
        raise HTTPException(403, 'Open the application in an authorized browser.')

def cookies():
    production = os.getenv('APP_ENV') == 'production'
    same_site = os.getenv('AUTH_COOKIE_SAMESITE', 'lax')
    if same_site not in {'lax', 'strict', 'none'} or (same_site == 'none' and not production):
        raise HTTPException(503, 'Session cookie configuration is invalid.')
    return dict(httponly=True, secure=production, samesite=same_site, path='/auth')

def session_cookie():
    return '__Secure-smithsons_session' if os.getenv('APP_ENV') == 'production' else 'smithsons_session'

def session_user(db, credential):
    if not credential or len(credential) > 256:
        raise HTTPException(401, 'Please sign in again.')
    session = db.query(TrustedSession).filter(TrustedSession.credential_digest == digest(credential)).with_for_update().first()
    return validate_session(db, session)

def validate_session(db, session):
    from models import User
    if not session or session.revoked_at or session.expires_at <= now():
        raise HTTPException(401, 'Please sign in again.')
    user = db.get(User, session.user_id)
    if not user or not user.is_active or not hmac.compare_digest(session.account_digest, account_digest(user)) or (user.auth_revoked_before and session.created_at <= user.auth_revoked_before):
        raise HTTPException(401, 'Please sign in again.')
    return user, session

def revoke(db, user_id):
    from models import User
    from services.password_reset import ResetChallenge
    user = db.get(User, user_id)
    if user:
        user.auth_revoked_before = now()
    db.query(ResetChallenge).filter(ResetChallenge.user_id == user_id, ResetChallenge.consumed_at.is_(None)).update({'consumed_at': now()})
    db.query(TrustedSession).filter(TrustedSession.user_id == user_id, TrustedSession.revoked_at.is_(None)).update({'revoked_at': now()})
    db.query(Challenge).filter(Challenge.user_id == user_id, Challenge.consumed_at.is_(None)).update({'consumed_at': now()})
    audit(db, user_id, 'authentication_revoked', 'user', user_id)

def require_recent(request, db, user):
    from jose import jwt, JWTError
    from routers.auth import SECRET_KEY, ALGORITHM
    try:
        claims = jwt.decode(bearer(request), SECRET_KEY, algorithms=[ALGORITHM])
        stamp = claims.get('auth_time', claims.get('iat', 0))
        if claims.get('sub') != str(user.id) or epoch(now()) - float(stamp) > 600:
            raise ValueError()
    except (JWTError, ValueError, TypeError):
        raise HTTPException(403, 'Please sign in again before changing account security.')
    if requires_otp(db, user) and not claims.get('sid'):
        raise HTTPException(403, 'Verify your login code before changing account security.')


def validate_configuration(engine):
    from services.password_reset import enabled as recovery_enabled, RecoveryPhone, ResetChallenge
    from sqlalchemy import inspect
    inspector = inspect(engine)
    recovery_tables = [RecoveryPhone.__tablename__, ResetChallenge.__tablename__]
    if any(not inspector.has_table(t) for t in recovery_tables) or 'auth_revoked_before' not in {c['name'] for c in inspector.get_columns('users')}:
        raise RuntimeError('Password recovery migration 010 must be applied before this release, even while recovery is disabled.')
    from services.recovery_bootstrap import enabled as bootstrap_enabled, BootstrapEnrollment
    from services.phone_verification import enabled as phone_verification_enabled
    if recovery_enabled() or bootstrap_enabled() or phone_verification_enabled():
        if not inspector.has_table(BootstrapEnrollment.__tablename__):
            raise RuntimeError('Recovery enrollment migration 011 is required before enabling recovery.')
        if not enabled():
            raise RuntimeError('Password recovery requires security controls.')
        digest('password-reset-configuration-check')
    if not enabled():
        return
    from sqlalchemy import inspect
    inspector = inspect(engine)
    required = [Challenge.__tablename__, TrustedSession.__tablename__, Bucket.__tablename__, Audit.__tablename__, Action.__tablename__]
    if any(not inspector.has_table(name) for name in required):
        raise RuntimeError('Security migration 009 must be applied before enabling security controls.')
    if 'is_deleted' not in {c['name'] for c in inspector.get_columns('fuel_expenses')}:
        raise RuntimeError('Fuel archival migration 009 is required.')
    cookies()
    if otp_enabled():
        digest('configuration-check')

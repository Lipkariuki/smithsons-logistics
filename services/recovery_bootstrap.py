"""One-time deployment-owner approved enrollment. No self-issued approvals/API.

Fresh administrator authentication proves account control; a purpose-bound SMS
code proves current phone control. This never resets passwords or issues JWTs.
"""
import hmac
import os
import re
import secrets
from datetime import timedelta
from fastapi import HTTPException
from sqlalchemy import Column, Integer, String, DateTime, Text
from services import admin_security as sec

OWNER_USER_ID = 1
OWNER_PHONE = "+254722760992"
PRODUCTION_SERVICE_ID = "srv-d1h510umcj7s73df8lo0"


class BootstrapEnrollment(sec.SecurityBase):
    __tablename__ = 'auth_recovery_bootstrap'
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, nullable=False)
    phone_digest = Column(String, nullable=False)
    account_digest = Column(String, nullable=False)
    approval_reference = Column(Text, nullable=False)
    approved_at = Column(DateTime, nullable=False)
    approval_expires_at = Column(DateTime, nullable=False)
    challenge_id = Column(String)
    browser_digest = Column(String)
    code_digest = Column(String)
    requested_at = Column(DateTime)
    expires_at = Column(DateTime)
    attempts = Column(Integer, nullable=False, default=0)
    delivered_at = Column(DateTime)
    verified_at = Column(DateTime)
    eligible_after = Column(DateTime)
    revoked_at = Column(DateTime)


def enabled():
    return os.getenv('RECOVERY_BOOTSTRAP_ENABLED', 'false').lower() == 'true'


def require_enabled():
    if not enabled():
        raise HTTPException(404, 'Not found')
    if not sec.enabled():
        raise HTTPException(503, 'Recovery enrollment is temporarily unavailable.')
    sec.digest('bootstrap-configuration')


def phone_digest(user):
    return sec.digest('recovery-phone:' + sec.phone(user.phone))


def unique_phone(db, user):
    from models import User
    number = sec.phone(user.phone)
    if not re.fullmatch(r'\+254[17]\d{8}', number):
        return False
    aliases = {number, number[1:], '0' + number[4:]}
    return db.query(User.id).filter(User.phone.in_(aliases)).count() == 1


def owner_matches(user):
    return bool(user and user.id == OWNER_USER_ID and user.is_active
                and user.role == 'admin' and sec.phone(user.phone) == OWNER_PHONE)


def deployment_access(db, owner_access_confirmed=False):
    """The CLI is restricted to the active Render backend's operator environment.

    Render Shell access is granted by the hosting account, not a Smithsons JWT.
    Runtime markers are safeguards against a wrong target, not a new identity
    provider or proof against an attacker who already controls the host/database.
    """
    url = db.bind.url
    if (os.getenv('APP_ENV') == 'test' and url.host in {'localhost', '127.0.0.1', '::1'}
            and (url.database or '').endswith('_test')):
        return {'method': 'local_test_operator'}
    from sqlalchemy.engine import make_url
    configured = os.getenv('DATABASE_URL')
    try:
        same_database = bool(configured and url.set(drivername='postgresql') == make_url(configured).set(drivername='postgresql'))
    except Exception:
        same_database = False
    commit = os.getenv('RENDER_GIT_COMMIT', '')
    if (not owner_access_confirmed or os.getenv('APP_ENV') != 'production'
            or os.getenv('RENDER') != 'true' or os.getenv('RENDER_SERVICE_ID') != PRODUCTION_SERVICE_ID
            or os.getenv('RENDER_SERVICE_NAME') != 'smithsons-logistics'
            or os.getenv('IS_PULL_REQUEST') == 'true' or not same_database
            or not re.fullmatch(r'[0-9a-f]{40}', commit)):
        raise HTTPException(403, 'Sole-owner approval requires confirmed authorized access to the active production Render backend and its configured database.')
    return {'method': 'authorized_render_shell', 'service_id': PRODUCTION_SERVICE_ID,
            'service_name': 'smithsons-logistics', 'release_commit': commit}


def prior_enrollment(db):
    from services.password_reset import RecoveryPhone
    # Retained proof or immutable audit history closes initial enrollment,
    # including a previously revoked proof. Expired bootstrap approvals are
    # rejected separately by the existing singleton row.
    return bool(db.query(RecoveryPhone.user_id).first() or db.query(sec.Audit.id).filter(
        sec.Audit.action.in_(['recovery_phone_enrolled', 'recovery_bootstrap_phone_verified', 'phone_verification_completed'])).first())


def approval_evidence(db, row):
    event = db.query(sec.Audit).filter(sec.Audit.action == 'recovery_bootstrap_approved',
        sec.Audit.record_type == 'user', sec.Audit.record_id == str(OWNER_USER_ID),
        sec.Audit.created_at >= row.approved_at).order_by(sec.Audit.created_at.desc()).first()
    details = event.details if event else {}
    methods = {'authorized_render_shell'}
    url = db.bind.url
    if os.getenv('APP_ENV') == 'test' and url.host in {'localhost', '127.0.0.1', '::1'} and (url.database or '').endswith('_test'):
        methods.add('local_test_operator')
    if (details.get('bootstrap_kind') == 'sole_owner_initial'
            and details.get('approved_at') == row.approved_at.isoformat()
            and details.get('deployment_access', {}).get('method') in methods):
        return details['deployment_access']
    return None


def approve(db, user, reference, *, owner_access_confirmed=False):
    """Operator-only sole-owner authorization; no independent reviewer asserted."""
    access = deployment_access(db, owner_access_confirmed)
    if not owner_matches(user) or not unique_phone(db, user):
        raise HTTPException(403, 'Sole-owner bootstrap is restricted to active administrator 1 and its existing registered owner phone.')
    if not reference or len(reference.strip()) < 8:
        raise HTTPException(400, 'A non-sensitive deployment-owner approval reference is required.')
    sec.lock(db, 'recovery-bootstrap-approval')
    if db.get(BootstrapEnrollment, 1) or prior_enrollment(db):
        raise HTTPException(409, 'Initial enrollment was already approved or recovery enrollment previously existed.')
    stamp = sec.now()
    db.add(BootstrapEnrollment(id=1, user_id=user.id, phone_digest=phone_digest(user),
        account_digest=sec.account_digest(user), approval_reference=reference.strip(),
        approved_at=stamp, approval_expires_at=stamp + timedelta(hours=48), attempts=0))
    sec.audit(db, None, 'recovery_bootstrap_approved', 'user', user.id,
              {'bootstrap_kind': 'sole_owner_initial', 'approved_at': stamp.isoformat(),
               'deployment_access': access, 'approval_window_hours': 48,
               'verification_steps_completed': [access['method']],
               'verification_steps_pending': ['recent_admin_authentication', 'registered_phone_sms_otp']})


def pending_matches(db, row, user):
    return bool(owner_matches(user) and row and row.user_id == OWNER_USER_ID
        and not row.revoked_at and not row.verified_at and row.approval_expires_at > sec.now()
        and hmac.compare_digest(row.phone_digest, phone_digest(user))
        and hmac.compare_digest(row.account_digest, sec.account_digest(user))
        and unique_phone(db, user) and not prior_enrollment(db) and approval_evidence(db, row))


def proof_eligible(db, user):
    row = db.get(BootstrapEnrollment, 1)
    return bool(owner_matches(user) and row and row.user_id == OWNER_USER_ID and not row.revoked_at and row.verified_at
        and row.eligible_after <= sec.now() and hmac.compare_digest(row.phone_digest, phone_digest(user))
        and approval_evidence(db, row))


def status(db, user):
    if not enabled():
        return {'available': False}
    row = db.get(BootstrapEnrollment, 1)
    if not owner_matches(user) or not row or row.user_id != OWNER_USER_ID or row.revoked_at or not approval_evidence(db, row):
        return {'available': False}
    if row.verified_at:
        return {'available': True, 'verified': True,
                'eligible_after': row.eligible_after.isoformat() + 'Z',
                'cooling_elapsed': row.eligible_after <= sec.now()}
    if not pending_matches(db, row, user):
        return {'available': False}
    return {'available': True, 'verified': False, 'phone_suffix': sec.phone(user.phone)[-4:]}


def locked(db, user):
    from models import User
    # Keep the same user -> challenge lock order as password reset.
    current = db.query(User).filter(User.id == user.id).populate_existing().with_for_update(key_share=True).one()
    row = db.query(BootstrapEnrollment).filter(BootstrapEnrollment.id == 1).with_for_update().first()
    if not pending_matches(db, row, current):
        raise HTTPException(403, 'No current initial recovery approval is available for this account.')
    return row, current


def request_code(db, user, request):
    from routers.admin_sessions import _sms_limits
    row, current = locked(db, user)
    stamp = sec.now()
    if row.requested_at and (stamp - row.requested_at).total_seconds() < 60:
        raise HTTPException(429, 'Please wait 60 seconds before requesting another code.', headers={'Retry-After': '60'})
    _sms_limits(db, current.id, sec.phone(current.phone), request)
    identity, browser = secrets.token_hex(24), secrets.token_urlsafe(32)
    code = f'{secrets.randbelow(1000000):06d}'
    row.challenge_id = identity
    row.browser_digest = sec.digest('bootstrap-browser:' + browser)
    row.code_digest = sec.digest('bootstrap-code:' + identity + ':' + code)
    row.requested_at = stamp
    row.expires_at = stamp + timedelta(minutes=5)
    row.delivered_at = None
    row.attempts = 0
    sec.audit(db, current.id, 'recovery_bootstrap_code_requested', 'user', current.id)
    db.commit()
    return {'challenge_id': identity, 'browser_token': browser, 'expires_in': 300, 'resend_after': 60}, (identity, code, current.id)


def deliver(identity, code, user_id, session_factory):
    from models import User
    from utils.sms import send_sms
    try:
        with session_factory() as db:
            user = db.get(User, user_id)
            row = db.get(BootstrapEnrollment, 1)
            if not user or not pending_matches(db, row, user) or row.challenge_id != identity or row.expires_at <= sec.now():
                return
            result = send_sms([sec.phone(user.phone)], f'Smithsons Logistics recovery phone verification code: {code}. Expires in 5 minutes. Never share this code.')
            db.expire_all()
            row, user = locked(db, user)
            if row.challenge_id != identity or row.expires_at <= sec.now():
                return
            if isinstance(result, dict) and not result.get('error'):
                row.delivered_at = sec.now()
                action = 'recovery_bootstrap_code_sent'
            else:
                row.code_digest = sec.digest('bootstrap-failed:' + secrets.token_urlsafe(32))
                action = 'recovery_bootstrap_delivery_failed'
            sec.audit(db, user.id, action, 'user', user.id)
            db.commit()
    except Exception:
        import logging
        logging.getLogger(__name__).warning('Recovery phone verification delivery could not be completed')


def verify(db, user, identity, browser, code):
    row, current = locked(db, user)
    if (row.challenge_id != identity or not row.delivered_at or row.expires_at <= sec.now()
            or row.attempts >= 5 or not hmac.compare_digest(row.browser_digest, sec.digest('bootstrap-browser:' + browser))):
        raise HTTPException(400, 'Invalid or expired phone verification code. Request a new code.')
    row.attempts += 1
    if not hmac.compare_digest(row.code_digest, sec.digest('bootstrap-code:' + identity + ':' + code)):
        db.commit()
        raise HTTPException(400, 'Invalid or expired phone verification code. Request a new code.')
    row.verified_at = sec.now()
    row.eligible_after = row.verified_at + timedelta(hours=24)
    row.code_digest = sec.digest('bootstrap-used:' + secrets.token_urlsafe(32))
    sec.audit(db, current.id, 'recovery_bootstrap_phone_verified', 'user', current.id,
              {'bootstrap_kind': 'sole_owner_initial',
               'verification_steps_completed': [approval_evidence(db, row)['method'], 'recent_admin_authentication', 'registered_phone_sms_otp'],
               'verified_at': row.verified_at.isoformat(), 'eligible_after': row.eligible_after.isoformat(),
               'cooling_period_hours': 24})
    db.commit()
    return {'message': 'Phone verified. Password recovery becomes available after the 24-hour cooling period.',
            'eligible_after': row.eligible_after.isoformat() + 'Z'}

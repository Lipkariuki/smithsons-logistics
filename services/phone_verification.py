"""Admin initiates; the authenticated recipient alone claims and verifies.

Purpose-prefixed challenges reuse the existing recovery challenge table. Audit
metadata binds the initiating administrator without exposing codes or browser
credentials to that administrator. No ordinary user record is changed.
"""
import hmac
import os
import re
from collections import Counter
import secrets
from datetime import timedelta
from fastapi import HTTPException
from services import admin_security as sec
from services.password_reset import RecoveryPhone, ResetChallenge
from services.recovery_bootstrap import BootstrapEnrollment, owner_matches, approval_evidence

PREFIX = 'pv'
_UNSET = object()


def enabled():
    return os.getenv('ADMIN_PHONE_VERIFICATION_ENABLED', 'false').lower() == 'true'


def require_enabled():
    if not enabled():
        raise HTTPException(404, 'Not found')
    if not sec.enabled():
        raise HTTPException(503, 'Phone verification is temporarily unavailable.')
    sec.digest('phone-verification-configuration')


def utc(value):
    return value.isoformat() + 'Z' if value else None


def unique_phone(db, user, counts=None):
    from models import User
    number = sec.phone(user.phone)
    if not re.fullmatch(r'\+254[17]\d{8}', number):
        return False
    if counts is None:
        counts = Counter(sec.phone(value) for (value,) in db.query(User.phone).all())
    return counts[number] == 1


def verified_proof(db, user, marker=_UNSET):
    if marker is _UNSET:
        marker = db.get(RecoveryPhone, user.id)
    digest = sec.digest('recovery-phone:' + sec.phone(user.phone))
    if marker and not marker.revoked_at and hmac.compare_digest(marker.phone_digest, digest):
        return marker.verified_at, marker.eligible_after
    if owner_matches(user):
        marker = db.get(BootstrapEnrollment, 1)
        if (marker and marker.user_id == user.id and marker.verified_at and not marker.revoked_at
                and hmac.compare_digest(marker.phone_digest, digest) and approval_evidence(db, marker)):
            return marker.verified_at, marker.eligible_after
    return None


def latest(db, user_id, lock=False):
    query = db.query(ResetChallenge).filter(ResetChallenge.user_id == user_id,
        ResetChallenge.id.startswith(PREFIX)).order_by(ResetChallenge.created_at.desc())
    return (query.with_for_update() if lock else query).first()


def origin_event(db, challenge):
    return db.query(sec.Audit).filter(sec.Audit.action == 'phone_verification_requested',
        sec.Audit.record_type == 'user', sec.Audit.record_id == str(challenge.user_id),
        sec.Audit.details['challenge_id'].as_string() == challenge.id).first()


def summary(db, user, *, recipient=False, marker=_UNSET, challenge=_UNSET, phone_counts=None):
    from services.password_reset import enabled as recovery_enabled
    result = {'user_id': user.id, 'enabled': enabled(), 'status': 'Not Verified',
              'phone_verified': False, 'can_send': False, 'reason': None}
    if not user.is_active:
        result['reason'] = 'This account is inactive.'
        return result
    proof = verified_proof(db, user, marker) if enabled() else None
    if proof:
        verified_at, eligible_after = proof
        cooling = eligible_after > sec.now()
        result.update(status='Cooling Period' if cooling else 'Recovery Ready' if recovery_enabled() else 'Verified',
            phone_verified=True, verified_at=utc(verified_at), eligible_after=utc(eligible_after))
        result['reason'] = 'Phone already verified.' if cooling or recovery_enabled() else 'Phone verified; password recovery is currently disabled.'
        return result
    if not enabled():
        result['reason'] = 'Phone verification is not enabled.'
        return result
    if not unique_phone(db, user, phone_counts):
        result['reason'] = 'A unique registered Kenyan mobile number is required.'
        return result
    if challenge is _UNSET:
        challenge = latest(db, user.id)
    now = sec.now()
    result['can_send'] = True
    if challenge:
        resend_at = challenge.created_at + timedelta(seconds=60)
        result.update(next_resend_at=utc(resend_at), can_send=now >= resend_at)
        if (not challenge.consumed_at and challenge.expires_at > now and challenge.attempts < 5
                and challenge.account_digest == sec.account_digest(user)):
            result.update(status='SMS Sent' if challenge.delivered_at else 'Sending',
                          sent_at=utc(challenge.delivered_at), expires_at=utc(challenge.expires_at))
            if recipient and challenge.delivered_at:
                result['challenge_id'] = challenge.id
        else:
            result['reason'] = 'Code expired or unavailable. An administrator can resend after the cooldown.'
    return result


def summaries(db, users, admin_id):
    from models import User
    if not enabled():
        return [summary(db, user) for user in users]
    ids = [user.id for user in users]
    markers = {row.user_id: row for row in db.query(RecoveryPhone).filter(RecoveryPhone.user_id.in_(ids)).all()}
    challenges = {row.user_id: row for row in db.query(ResetChallenge).filter(
        ResetChallenge.user_id.in_(ids), ResetChallenge.id.startswith(PREFIX)).order_by(
        ResetChallenge.user_id, ResetChallenge.created_at.desc()).distinct(ResetChallenge.user_id).all()}
    counts = Counter(sec.phone(value) for (value,) in db.query(User.phone).all())
    results = []
    for user in users:
        result = summary(db, user, marker=markers.get(user.id), challenge=challenges.get(user.id), phone_counts=counts)
        if user.id == admin_id and not result['phone_verified']:
            result.update(can_send=False, reason='Another administrator must initiate verification for your account.')
        results.append(result)
    return results


def initiate(db, admin, user_id, request):
    from models import User
    from routers.admin_sessions import _sms_limits
    user = db.query(User).filter(User.id == user_id).populate_existing().with_for_update(key_share=True).first()
    if not user:
        raise HTTPException(404, 'User not found')
    if not user.is_active or not unique_phone(db, user):
        raise HTTPException(409, 'Verification requires an active account and a unique registered Kenyan mobile number.')
    if verified_proof(db, user):
        raise HTTPException(409, 'This phone is already verified; its cooling period will not be restarted.')
    if user.id == admin.id:
        raise HTTPException(409, 'Ask another administrator to initiate your verification. Initial-owner bootstrap remains separate.')
    previous = latest(db, user.id, lock=True)
    stamp = sec.now()
    if previous and stamp < previous.created_at + timedelta(seconds=60):
        raise HTTPException(429, 'Please wait 60 seconds before resending.', headers={'Retry-After': '60'})
    sec.limit(db, 'phone-verification-admin-hour:' + str(admin.id), 30, 3600)
    _sms_limits(db, user.id, user.phone, request)
    db.query(ResetChallenge).filter(ResetChallenge.user_id == user.id,
        ResetChallenge.id.startswith(PREFIX), ResetChallenge.consumed_at.is_(None)).update({'consumed_at': stamp})
    identity = PREFIX + secrets.token_hex(23)
    code = f'{secrets.randbelow(1000000):06d}'
    db.add(ResetChallenge(id=identity, user_id=user.id,
        phone_digest=sec.digest('phone-verification:' + sec.phone(user.phone)),
        account_digest=sec.account_digest(user), created_at=stamp,
        expires_at=stamp + timedelta(minutes=5), attempts=0,
        browser_digest=sec.digest('phone-unclaimed:' + secrets.token_urlsafe(32)),
        code_digest=sec.digest('phone-code:' + identity + ':' + code)))
    sec.audit(db, admin.id, 'phone_verification_requested', 'user', user.id,
              {'challenge_id': identity, 'method': 'admin_initiated_recipient_sms'})
    db.commit()
    return {'message': 'Sending verification SMS. The user must enter the code in their own signed-in account.'}, (identity, code)


def initiating_admin(db, challenge):
    from models import User
    event = origin_event(db, challenge)
    admin = db.get(User, event.actor_id) if event and event.actor_id else None
    return admin if admin and admin.is_active and admin.role == 'admin' and admin.id != challenge.user_id else None


def valid(db, challenge, user):
    return bool(challenge and challenge.id.startswith(PREFIX) and challenge.user_id == user.id
        and user.is_active and not challenge.consumed_at and challenge.expires_at > sec.now()
        and challenge.attempts < 5 and challenge.account_digest == sec.account_digest(user)
        and hmac.compare_digest(challenge.phone_digest, sec.digest('phone-verification:' + sec.phone(user.phone)))
        and initiating_admin(db, challenge))


def deliver(identity, code, session_factory):
    from models import User
    from utils.sms import send_sms
    try:
        with session_factory() as db:
            challenge = db.get(ResetChallenge, identity)
            user = db.get(User, challenge.user_id) if challenge else None
            if not user or not valid(db, challenge, user):
                return
            result = send_sms([sec.phone(user.phone)], f'Smithsons Logistics phone verification code: {code}. Sign in to your own account to enter it. Expires in 5 minutes. Never share this code.')
            # Use the same user -> challenge order as verification/revocation.
            user = db.query(User).filter(User.id == user.id).populate_existing().with_for_update(key_share=True).one()
            challenge = db.query(ResetChallenge).filter(ResetChallenge.id == identity).populate_existing().with_for_update().one()
            if not valid(db, challenge, user):
                return
            admin = initiating_admin(db, challenge)
            if isinstance(result, dict) and not result.get('error'):
                challenge.delivered_at = sec.now()
                action = 'phone_verification_sms_sent'
            else:
                challenge.consumed_at = sec.now()
                action = 'phone_verification_delivery_failed'
            sec.audit(db, admin.id, action, 'user', user.id, {'challenge_id': identity})
            db.commit()
    except Exception:
        import logging
        logging.getLogger(__name__).warning('Phone verification delivery could not be completed')


def lock_own(db, actor, identity):
    from models import User
    # Reject cross-account requests without revealing challenge validity/details.
    candidate = db.get(ResetChallenge, identity)
    if not candidate or not identity.startswith(PREFIX) or candidate.user_id != actor.id:
        raise HTTPException(403, 'You can verify only your own registered phone.')
    user = db.query(User).filter(User.id == actor.id).populate_existing().with_for_update(key_share=True).one()
    challenge = db.query(ResetChallenge).filter(ResetChallenge.id == identity).populate_existing().with_for_update().one()
    if not valid(db, challenge, user) or not challenge.delivered_at:
        raise HTTPException(400, 'Invalid or expired phone verification code. Ask your administrator to resend.')
    return challenge, user


def claim(db, user, identity):
    challenge, user = lock_own(db, user, identity)
    browser = secrets.token_urlsafe(32)
    challenge.browser_digest = sec.digest('phone-browser:' + browser)
    db.commit()
    return {'challenge_id': identity, 'browser_token': browser,
            'expires_at': utc(challenge.expires_at)}


def verify(db, user, identity, browser, code):
    challenge, user = lock_own(db, user, identity)
    if not hmac.compare_digest(challenge.browser_digest, sec.digest('phone-browser:' + browser)):
        raise HTTPException(400, 'Open verification in your own signed-in session again.')
    challenge.attempts += 1
    if not hmac.compare_digest(challenge.code_digest, sec.digest('phone-code:' + identity + ':' + code)):
        db.commit()
        raise HTTPException(400, 'Invalid or expired phone verification code.')
    if verified_proof(db, user):
        raise HTTPException(409, 'Phone already verified; the existing verification is unchanged.')
    admin = initiating_admin(db, challenge)
    stamp = sec.now()
    marker = db.get(RecoveryPhone, user.id)
    values = dict(phone_digest=sec.digest('recovery-phone:' + sec.phone(user.phone)),
                  verified_at=stamp, eligible_after=stamp + timedelta(hours=24),
                  verified_by=admin.id, verification_reference='recipient-sms:' + identity, revoked_at=None)
    if marker:
        for key, value in values.items():
            setattr(marker, key, value)
    else:
        db.add(RecoveryPhone(user_id=user.id, **values))
    challenge.consumed_at = stamp
    sec.audit(db, user.id, 'phone_verification_completed', 'user', user.id,
              {'challenge_id': identity, 'initiated_by': admin.id,
               'method': 'authenticated_recipient_sms', 'verified_at': utc(stamp),
               'eligible_after': utc(values['eligible_after'])})
    db.commit()
    return {'message': 'Phone verified. The 24-hour recovery cooling period has started.',
            'verified_at': utc(stamp), 'eligible_after': utc(values['eligible_after'])}

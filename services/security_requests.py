"""Shared write reservations: retries replay results, uncertain commits fail closed.

The reservation is durable BEFORE the handler runs. If a worker dies after a
business commit, the reservation remains pending and requires audit review;
we never blindly execute the request a second time.
"""
import hashlib
import hmac
import json
import re
from datetime import timedelta
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from fastapi import HTTPException
from database import SessionLocal
from services import admin_security as sec

PROTECTED = ('/users', '/vehicles', '/orders', '/trips', '/expenses', '/commissions', '/driver/expenses', '/reports/send', '/dhl-reports', '/fleet')

class SecurityWrites(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if (not sec.enabled() or request.method not in {'POST','PUT','PATCH','DELETE'}
                or not any(request.url.path == p or request.url.path.startswith(p + '/') for p in PROTECTED)):
            return await call_next(request)
        # Authenticate before buffering uploads; anonymous requests must not
        # allocate workbook-sized request bodies or reach financial handlers.
        try:
            await run_in_threadpool(_authenticate, request)
        except HTTPException as exc:
            return JSONResponse({'detail': exc.detail}, status_code=exc.status_code, headers=exc.headers)
        length = request.headers.get('content-length', '')
        if length.isdigit() and int(length) > 21_000_000:
            return JSONResponse({'detail': 'Upload exceeds the request size limit.'}, status_code=413)
        body = await request.body()
        if len(body) > 21_000_000:
            return JSONResponse({'detail': 'Upload exceeds the request size limit.'}, status_code=413)
        try:
            actor, key, replay = await run_in_threadpool(_reserve, request, body)
        except HTTPException as exc:
            return JSONResponse({'detail': exc.detail}, status_code=exc.status_code, headers=exc.headers)
        if replay and replay[0] == 204:
            return Response(status_code=204, headers={'Idempotency-Replayed': 'true'})
        if replay:
            return JSONResponse(replay[1], status_code=replay[0], headers={'Idempotency-Replayed':'true'})
        # Reservation deliberately survives exceptions/timeouts.
        from services.business_protection import actor_context
        context = actor_context.set(actor)
        try:
            result = await call_next(request)
        finally:
            actor_context.reset(context)
        chunks = [chunk async for chunk in result.body_iterator]
        content = b''.join(chunks)
        await run_in_threadpool(_complete, actor, key, request.method, request.url.path, result.status_code, content)
        return Response(content, status_code=result.status_code, headers=dict(result.headers), media_type=result.media_type)


def _authenticate(request):
    from routers.auth import get_current_user
    token = sec.bearer(request)
    if not token:
        raise HTTPException(401, 'Please sign in again.')
    with SessionLocal() as db:
        get_current_user(token=token, db=db)


def _reserve(request, body):
    from routers.auth import get_current_user
    with SessionLocal() as db:
        token = sec.bearer(request)
        if not token:
            raise HTTPException(401, 'Please sign in again.')
        user = get_current_user(token=token, db=db)
        # Authorization is still enforced by the original handlers. No anonymous
        # or cross-user replay is possible: each reservation is actor scoped.
        sec.limit(db, 'writes-minute:' + str(user.id), 120, 60)
        if request.url.path == '/reports/send' or request.url.path.endswith('/sms') or request.url.path.startswith('/dhl-reports/payslips/') and request.url.path.endswith('/send'):
            sec.limit(db, 'notification-minute:' + str(user.id), 10, 60)
            sec.limit(db, 'notification-day:' + str(user.id), 300, 86400)
        if request.url.path.startswith('/users') and user.role != 'admin':
            raise HTTPException(403, 'Insufficient permissions')
        try:
            canonical = json.dumps(json.loads(body), sort_keys=True, separators=(',', ':')).encode()
        except (ValueError, UnicodeError):
            canonical = body
        from settings import jwt_secret
        fingerprint = hmac.new(jwt_secret().encode(), b'action:' + request.method.encode() + str(request.url.path).encode() + request.url.query.encode() + canonical, hashlib.sha256).hexdigest()
        supplied = request.headers.get('idempotency-key')
        if supplied and (len(supplied) > 128 or not re.fullmatch(r'[A-Za-z0-9_.:-]+', supplied)):
            raise HTTPException(400, 'Invalid idempotency key.')
        # Repeated identical financial submissions within 60s are duplicates even
        # when an older client does not provide an explicit key.
        identifier = supplied or fingerprint
        key = hashlib.sha256(f'{user.id}:{request.method}:{request.url.path}:{identifier}'.encode()).hexdigest()
        sec.lock(db, 'action:' + key)
        existing = db.get(sec.Action, key)
        if existing and not supplied and existing.created_at < sec.now() - timedelta(seconds=60) and existing.status is not None:
            # A later intentional identical submission may execute again.
            db.delete(existing)
            db.flush()
            existing = None
        if existing:
            if existing.request_digest != fingerprint:
                raise HTTPException(409, 'This action key was already used for different details.')
            if existing.status is None:
                raise HTTPException(409, 'This request is processing or needs review. Refresh before trying again.')
            replay = (existing.status, existing.response_json)
            db.commit()
            return user.id, key, replay
        db.add(sec.Action(id=key, actor_id=user.id, request_digest=fingerprint, created_at=sec.now()))
        db.commit()
        return user.id, key, None


def _complete(actor, key, method, path, status, body):
    with SessionLocal() as db:
        receipt = db.query(sec.Action).filter(sec.Action.id == key).with_for_update().one()
        # Do not retain arbitrary request or response bodies. User mutations
        # return no credentials; financial exports are never placed in receipts.
        try:
            payload = json.loads(body) if len(body) <= 1048576 else None
        except (ValueError, UnicodeError):
            payload = None
        if status == 204:
            receipt.status, receipt.response_json = 204, None
        elif status < 500 and isinstance(payload, (dict, list)):
            receipt.status, receipt.response_json = status, payload
        # Non-JSON responses stay non-replayable, avoiding duplicate side effects.
        if status < 400:
            sec.audit(db, actor, method.lower(), path.strip('/').split('/')[0],
                payload.get('id', path) if isinstance(payload, dict) else path, {'http_status': status})
        db.commit()

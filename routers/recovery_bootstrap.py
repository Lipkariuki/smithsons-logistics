"""Authenticated initial recovery verification; approvals have no HTTP route."""
from fastapi import APIRouter, Depends, Request, Response, BackgroundTasks, HTTPException
from sqlalchemy.orm import Session
from database import get_db, SessionLocal
from routers.auth import get_current_user
from routers.password_reset import VerifyInput
from services import admin_security as sec, recovery_bootstrap as bootstrap

router = APIRouter(prefix='/auth/recovery-enrollment', tags=['Account recovery'])


def administrator(user=Depends(get_current_user)):
    if user.role != 'admin':
        raise HTTPException(403, 'Administrator access required')
    return user


@router.get('/status')
def status(response: Response, db: Session = Depends(get_db), user=Depends(administrator)):
    response.headers['Cache-Control'] = 'no-store'
    return bootstrap.status(db, user)


@router.post('/request', status_code=202)
def request_code(request: Request, response: Response, tasks: BackgroundTasks,
                 db: Session = Depends(get_db), user=Depends(administrator)):
    bootstrap.require_enabled()
    sec.check_origin(request)
    sec.require_recent(request, db, user)
    result, delivery = bootstrap.request_code(db, user, request)
    tasks.add_task(bootstrap.deliver, *delivery, SessionLocal)
    response.headers['Cache-Control'] = 'no-store'
    return result


@router.post('/verify')
def verify(payload: VerifyInput, request: Request, response: Response,
           db: Session = Depends(get_db), user=Depends(administrator)):
    bootstrap.require_enabled()
    sec.check_origin(request)
    sec.require_recent(request, db, user)
    sec.limit(db, 'bootstrap-verify-ip:' + (request.client.host if request.client else 'unknown'), 60, 300)
    db.commit()
    response.headers['Cache-Control'] = 'no-store'
    return bootstrap.verify(db, user, payload.challenge_id, payload.browser_token, payload.code)

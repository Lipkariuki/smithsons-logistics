from fastapi import APIRouter, Depends, Request, Response, BackgroundTasks, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from database import get_db, SessionLocal
from models import User
from routers.auth import get_current_user, require_role
from services import admin_security as sec, phone_verification as phone

router = APIRouter(tags=['Phone verification'])


class ClaimInput(BaseModel):
    challenge_id: str = Field(pattern=r'^pv[0-9a-f]{46}$')


class VerifyInput(ClaimInput):
    browser_token: str = Field(min_length=32, max_length=128)
    code: str = Field(pattern=r'^[0-9]{6}$')


@router.get('/users/phone-verifications')
def statuses(response: Response, user_ids: str = Query(max_length=1000),
             db: Session = Depends(get_db), admin=Depends(require_role('admin'))):
    try:
        ids = list(dict.fromkeys(int(v) for v in user_ids.split(',')))
        if not ids or len(ids) > 100 or any(v <= 0 for v in ids):
            raise ValueError()
    except ValueError:
        raise HTTPException(400, 'Choose between 1 and 100 existing users.')
    response.headers['Cache-Control'] = 'no-store'
    users = db.query(User).filter(User.id.in_(ids)).all()
    return {'items': phone.summaries(db, users, admin.id)}


@router.post('/users/{user_id}/phone-verification', status_code=202)
def initiate(user_id: int, request: Request, response: Response, tasks: BackgroundTasks,
             db: Session = Depends(get_db), admin=Depends(require_role('admin'))):
    phone.require_enabled(); sec.check_origin(request); sec.require_recent(request, db, admin)
    result, delivery = phone.initiate(db, admin, user_id, request)
    tasks.add_task(phone.deliver, *delivery, SessionLocal)
    response.headers['Cache-Control'] = 'no-store'
    return result


@router.get('/auth/phone-verification/status')
def own_status(response: Response, db: Session = Depends(get_db), user=Depends(get_current_user)):
    response.headers['Cache-Control'] = 'no-store'
    return phone.summary(db, user, recipient=True)


@router.post('/auth/phone-verification/claim')
def claim(payload: ClaimInput, request: Request, response: Response,
          db: Session = Depends(get_db), user=Depends(get_current_user)):
    phone.require_enabled(); sec.check_origin(request)
    sec.limit(db, 'phone-claim:' + str(user.id), 30, 300); db.commit()
    response.headers['Cache-Control'] = 'no-store'
    return phone.claim(db, user, payload.challenge_id)


@router.post('/auth/phone-verification/verify')
def verify(payload: VerifyInput, request: Request, response: Response,
           db: Session = Depends(get_db), user=Depends(get_current_user)):
    phone.require_enabled(); sec.check_origin(request)
    sec.limit(db, 'phone-verify-ip:' + (request.client.host if request.client else 'unknown'), 60, 300); db.commit()
    response.headers['Cache-Control'] = 'no-store'
    return phone.verify(db, user, payload.challenge_id, payload.browser_token, payload.code)

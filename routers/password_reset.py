from fastapi import APIRouter,Depends,Request,Response,BackgroundTasks
from pydantic import BaseModel,Field
from sqlalchemy.orm import Session
from database import get_db,SessionLocal
from services import admin_security as sec,password_reset as reset

router=APIRouter(prefix='/auth/password-reset',tags=['Account recovery'])

class PhoneInput(BaseModel):
    phone:str=Field(min_length=1,max_length=40)
class VerifyInput(BaseModel):
    challenge_id:str=Field(min_length=48,max_length=48)
    browser_token:str=Field(min_length=32,max_length=128)
    code:str=Field(pattern=r'^\d{6}$')
class PasswordInput(BaseModel):
    challenge_id:str=Field(min_length=48,max_length=48)
    browser_token:str=Field(min_length=32,max_length=128)
    reset_token:str=Field(min_length=32,max_length=128)
    new_password:str=Field(min_length=1,max_length=128)

@router.post('/request',status_code=202)
def request_code(payload:PhoneInput,request:Request,response:Response,tasks:BackgroundTasks,db:Session=Depends(get_db)):
    reset.require_enabled();sec.check_origin(request)
    response.headers['Cache-Control']='no-store'
    result,delivery=reset.request_code(db,request,payload.phone)
    if delivery:tasks.add_task(reset.deliver,*delivery,SessionLocal)
    return result

@router.post('/verify')
def verify(payload:VerifyInput,request:Request,response:Response,db:Session=Depends(get_db)):
    reset.require_enabled();sec.check_origin(request)
    sec.limit(db,'reset-verify-ip:'+(request.client.host if request.client else 'unknown'),60,300);db.commit()
    response.headers['Cache-Control']='no-store'
    return reset.verify_code(db,payload.challenge_id,payload.browser_token,payload.code)

@router.post('/complete')
def complete(payload:PasswordInput,request:Request,response:Response,db:Session=Depends(get_db)):
    reset.require_enabled();sec.check_origin(request)
    sec.limit(db,'reset-complete-ip:'+(request.client.host if request.client else 'unknown'),30,300);db.commit()
    reset.complete(db,payload.challenge_id,payload.browser_token,payload.reset_token,payload.new_password)
    response.delete_cookie(sec.session_cookie(),**sec.cookies())
    response.delete_cookie('smithsons_challenge',**sec.cookies())
    response.headers['Cache-Control']='no-store'
    return {'message':'Password reset complete. Sign in with your new password.'}

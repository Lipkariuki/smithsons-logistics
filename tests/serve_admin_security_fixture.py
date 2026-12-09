"""Real local API for Chromium OTP tests. Provider is always mocked.

Refuses nonlocal URLs; synthetic users live only in a disposable schema.
No production configuration, accounts or messages are read or modified.
"""
import os
os.environ['DATABASE_URL'] = os.environ['SECURITY_TEST_URL']
os.environ['JWT_SECRET_KEY'] = 'synthetic-security-browser-signing-key-only'
os.environ['APP_ENV'] = 'test'
os.environ['SECURITY_CONTROLS_ENABLED'] = 'true'
reset_mode = os.getenv('PASSWORD_RESET_BROWSER_TEST') == 'true'
bootstrap_mode = os.getenv('RECOVERY_BOOTSTRAP_BROWSER_TEST') == 'true'
os.environ['RECOVERY_BOOTSTRAP_ENABLED'] = 'true' if bootstrap_mode else 'false'
os.environ['ADMIN_SMS_OTP_ENABLED'] = 'false' if reset_mode or bootstrap_mode else 'true'
os.environ['PASSWORD_RESET_ENABLED'] = 'true' if reset_mode else 'false'
os.environ['ADMIN_SMS_OTP_PHONES'] = '0722760992'
os.environ['OTP_HMAC_KEY'] = 'synthetic-browser-test-hmac-key-not-production'
os.environ['SECURITY_FRONTEND_ORIGINS'] = 'http://localhost:8069'
import re
import uuid
from pathlib import Path
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
import uvicorn
from database import Base, get_db
from models import User
from routers import auth, users, admin_sessions, security_audit, password_reset, recovery_bootstrap
from services.security_requests import SecurityWrites

url = make_url(os.environ['SECURITY_TEST_URL'])
if url.host not in {'localhost','127.0.0.1'} or not url.database.endswith('_test'):
    raise RuntimeError('Local disposable PostgreSQL only')
admin = create_engine(url)
schema = 'security_browser_' + uuid.uuid4().hex
with admin.begin() as c: c.execute(text(f'CREATE SCHEMA "{schema}"'))
engine = create_engine(url,connect_args={'options':f'-csearch_path={schema},public'},hide_parameters=True)
Base.metadata.create_all(engine)
with engine.begin() as c:
    c.exec_driver_sql(Path('migrations/009_admin_security.sql').read_text())
    c.exec_driver_sql(Path('migrations/010_password_reset.sql').read_text())
    c.exec_driver_sql(Path('migrations/011_recovery_bootstrap.sql').read_text())
Session = sessionmaker(engine)
with Session() as db:
    for ident,role,number in [(1,'admin','0722760992'),(2,'owner','0700000002'),(3,'driver','0700000003'),(4,'admin','0700000004')]:
        db.add(User(id=ident,name='Synthetic '+role,phone=number,password_hash=auth.get_password_hash('synthetic-browser-password'),role=role,is_active=True))
    db.commit()
    if bootstrap_mode:
        from services.recovery_bootstrap import approve
        approve(db,db.get(User,1),'Synthetic deployment owner approval for browser test');db.commit()
    if reset_mode:
        from services import password_reset as recovery
        from datetime import timedelta
        recovery.enroll(db,db.get(User,1),db.get(User,4),'Synthetic browser independent ownership check')
        db.commit()
        marker=db.get(recovery.RecoveryPhone,1)
        marker.verified_at-=timedelta(hours=25);marker.eligible_after-=timedelta(hours=25)
        db.commit()
app = FastAPI()
app.add_middleware(SecurityWrites)
app.add_middleware(CORSMiddleware,allow_origins=['http://localhost:8069'],allow_credentials=True,allow_methods=['*'],allow_headers=['*'])
def connection():
    with Session() as db:yield db
app.dependency_overrides[get_db]=connection
for router in [auth.router,users.router,admin_sessions.router,security_audit.router,password_reset.router,recovery_bootstrap.router]:app.include_router(router)
# Test-only helper contains no OTP and cannot be enabled in main.py.
messages=[]
def mocked_sms(numbers,message):
    messages.append(message)
    return {'SMSMessageData':{'Recipients':[{'statusCode':100}]}}
@app.get('/synthetic-check')
def check():return {'sms_count':len(messages)}
# Test runner reads the captured fake SMS in this process only through a local
# fixture endpoint. This app is never imported or mounted by production.
@app.get('/synthetic-code')
def fake_code():return {'code':re.search(r'code: (\d{6})',messages[-1]).group(1) if messages else None}
@app.get('/{path:path}')
def empty_business_fixture(path:str):return []
try:
    with patch('routers.recovery_bootstrap.SessionLocal',Session),patch('routers.password_reset.SessionLocal',Session),patch('services.security_requests.SessionLocal',Session),patch('utils.sms.send_sms',side_effect=mocked_sms):
        uvicorn.run(app,host='127.0.0.1',port=8073,log_level='warning')
finally:
    engine.dispose()
    with admin.begin() as c:c.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    admin.dispose()

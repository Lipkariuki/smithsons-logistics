"""Synthetic local PostgreSQL only. All SMS mocked; never imports main startup."""
import os
os.environ.setdefault('DATABASE_URL', 'postgresql+psycopg://postgres:local-reliability-only@127.0.0.1:55491/smithsons_reliability_test')
os.environ.setdefault('JWT_SECRET_KEY', 'synthetic-security-test-signing-key-only')
os.environ.setdefault('APP_ENV', 'test')
import json
import re
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from sqlalchemy import create_engine, text, func
from sqlalchemy.orm import sessionmaker
from sqlalchemy.engine import make_url
from fastapi import FastAPI
from fastapi.testclient import TestClient
from database import Base, get_db
from models import User, Vehicle, Order, Trip, FuelExpense, Expense
from routers import auth, admin_sessions, users, trips, expenses
from utils.sms import send_sms as real_send_sms
from services import admin_security as sec
from services.security_requests import SecurityWrites
import services.business_protection

URL = os.getenv('SECURITY_TEST_URL')

@unittest.skipUnless(URL, 'Set SECURITY_TEST_URL to a disposable local test database')
class AdminSecurityTests(unittest.TestCase):
    def setUp(self):
        url = make_url(URL)
        if url.host not in {'127.0.0.1','localhost'} or not url.database.endswith('_test'):
            raise RuntimeError('Refusing a nonlocal or non-test target')
        self.env = patch.dict(os.environ, {'SECURITY_CONTROLS_ENABLED':'true','ADMIN_SMS_OTP_ENABLED':'true',
            'ADMIN_SMS_OTP_PHONES':'0722760992','OTP_HMAC_KEY':'synthetic-otp-hmac-key-for-local-tests-only',
            'SECURITY_FRONTEND_ORIGINS':'http://localhost:5173', 'APP_ENV':'test'})
        self.env.start()
        self.admin = create_engine(url)
        self.schema = 'security_test_' + uuid.uuid4().hex
        with self.admin.begin() as c: c.execute(text(f'CREATE SCHEMA "{self.schema}"'))
        self.engine = create_engine(url, connect_args={'options': f'-csearch_path={self.schema},public'}, hide_parameters=True)
        Base.metadata.create_all(self.engine)
        sql = Path('migrations/009_admin_security.sql').read_text()
        with self.engine.begin() as c:
            c.exec_driver_sql(sql)
            c.exec_driver_sql(sql)  # migration rerun must be harmless
            c.exec_driver_sql(Path('migrations/010_password_reset.sql').read_text())
            c.exec_driver_sql(Path('migrations/011_recovery_bootstrap.sql').read_text())
        self.Session = sessionmaker(self.engine, expire_on_commit=False)
        with self.Session() as db:
            for ident, role, number in [(1,'admin','0722760992'),(2,'admin','0700000002'),(3,'owner','0700000003'),(4,'driver','0700000004')]:
                db.add(User(id=ident,name='Synthetic ' + role,phone=number,role=role,is_active=True,password_hash=auth.get_password_hash('test-password')))
            db.flush()
            db.add(Vehicle(id=1,plate_number='SYN001',owner_id=3))
            db.add(Order(id=1, order_number='SYN-001', driver_id=4))
            db.flush(); db.add(Trip(id=1,vehicle_id=1,driver_id=4,order_id=1)); db.flush()
            db.add(FuelExpense(id=1,trip_id=1,amount=100,litres=1,price_per_litre=100,fuel_type='diesel'))
            db.add(Expense(id=1,trip_id=1,amount=50,description='Synthetic'))
            db.commit()
            db.execute(text("SELECT setval(pg_get_serial_sequence('users','id'), 4)"))
            db.execute(text("SELECT setval(pg_get_serial_sequence('expenses','id'), 1)"));db.commit()
        def connection():
            with self.Session() as db: yield db
        self.app = FastAPI()
        self.app.dependency_overrides[get_db] = connection
        for router in [auth.router, admin_sessions.router, users.router, trips.router, expenses.router]: self.app.include_router(router)
        self.app.add_middleware(SecurityWrites)
        self.session_patch = patch('services.security_requests.SessionLocal', self.Session); self.session_patch.start()
        self.sms = patch('utils.sms.send_sms', return_value={'SMSMessageData':{'Recipients':[{'statusCode':100}]}}).start()
        self.client = TestClient(self.app, base_url='http://testserver', headers={'Origin':'http://localhost:5173','X-Smithsons-Client':'web'})
        self.token = auth.create_access_token({'sub':'2','role':'admin','auth_time':sec.epoch(sec.now())})
        self.headers = {'Authorization':'Bearer ' + self.token}
    def tearDown(self):
        self.client.close()
        patch.stopall()
        self.env.stop()
        self.engine.dispose()
        with self.admin.begin() as c:c.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))
        self.admin.dispose()
    def login(self, number='0722760992', client=None):
        return (client or self.client).post('/login', data={'username':number,'password':'test-password'})
    def challenge(self):
        response=self.login(); self.assertEqual(response.status_code,200,response.text)
        self.assertNotIn('access_token',response.json())
        code=re.search(r'code: (\d{6})', self.sms.call_args.args[1]).group(1)
        return response.json()['challenge_id'],code
    def verify(self, ident, code, client=None):
        return (client or self.client).post('/auth/otp/verify',json={'challenge_id':ident,'code':code})
    def test_phone_aliases_and_legacy_roles(self):
        with patch.dict(os.environ,{'ADMIN_SMS_OTP_ENABLED':'false'}):
            for number in ['0722760992','254722760992','+254722760992','0700000003','0700000004']:
                r=self.login(number);self.assertEqual(r.status_code,200,r.text);self.assertIn('access_token',r.json())
    def test_no_privileged_token_before_otp_and_hash_only(self):
        ident,code=self.challenge()
        with self.Session() as db:
            ch=db.get(sec.Challenge,ident);self.assertNotEqual(ch.code_digest,code);self.assertEqual(ch.attempts,0)
            self.assertEqual((ch.expires_at-ch.created_at).total_seconds(),300)
        legacy=auth.create_access_token({'sub':'1','role':'admin'})
        self.assertEqual(self.client.get('/users/me',headers={'Authorization':'Bearer '+legacy}).status_code,401)
    def test_verify_refresh_logout_and_replay(self):
        ident,code=self.challenge();r=self.verify(ident,code);self.assertEqual(r.status_code,200,r.text)
        token=r.json()['access_token'];self.assertTrue(r.json()['trusted_session'])
        self.assertIn('HttpOnly',r.headers['set-cookie'])
        self.assertEqual(self.client.get('/users/me',headers={'Authorization':'Bearer '+token}).status_code,200)
        self.assertEqual(self.verify(ident,code).status_code,401)
        self.assertEqual(self.client.post('/auth/session').status_code,200)
        self.assertEqual(self.client.post('/auth/login',data={'username':'0722760992','password':'test-password'}).status_code,200);self.assertEqual(self.sms.call_count,1)
        self.assertEqual(self.client.post('/auth/logout').status_code,204)
        self.assertEqual(self.client.post('/auth/session').status_code,401)
        self.assertEqual(self.client.get('/users/me',headers={'Authorization':'Bearer '+token}).status_code,401)
    def test_wrong_code_five_attempts(self):
        ident,code=self.challenge();wrong='111111' if code!='111111' else '222222'
        for _ in range(5): self.assertEqual(self.verify(ident,wrong).status_code,401)
        self.assertEqual(self.verify(ident,code).status_code,401)
        with self.Session() as db:self.assertEqual(db.get(sec.Challenge,ident).attempts,5)
    def test_expired_code(self):
        ident,code=self.challenge()
        with self.Session() as db:
            ch=db.get(sec.Challenge,ident);ch.created_at-=timedelta(minutes=6);ch.expires_at-=timedelta(minutes=6);db.commit()
        self.assertEqual(self.verify(ident,code).status_code,401)
    def test_second_browser_cannot_verify_first_challenge(self):
        ident,code=self.challenge()
        with TestClient(self.app,headers={'Origin':'http://localhost:5173','X-Smithsons-Client':'web'}) as second:
            self.assertEqual(self.verify(ident,code,second).status_code,401)
    def test_concurrent_verification_is_single_use(self):
        ident,code=self.challenge()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:self.verify(ident,code).status_code,range(2)))
        self.assertEqual(sorted(results),[200,401])
        with self.Session() as db:self.assertEqual(db.query(sec.TrustedSession).count(),1)
    def test_provider_failure_never_bypasses(self):
        self.sms.return_value={'error':'synthetic provider failure'}
        self.assertEqual(self.login().status_code,503)
        with self.Session() as db:
            self.assertEqual(db.query(sec.TrustedSession).count(),0)
            self.assertIsNotNone(db.query(sec.Challenge).one().consumed_at)
    def test_resend_cooldown_and_old_code_invalidated(self):
        ident,code=self.challenge()
        self.assertEqual(self.client.post('/auth/otp/resend',json={'challenge_id':ident}).status_code,429)
        with self.Session() as db:
            ch=db.get(sec.Challenge,ident);ch.created_at-=timedelta(seconds=61);ch.expires_at-=timedelta(seconds=61)
            db.query(sec.Bucket).delete();db.commit()
        r=self.client.post('/auth/otp/resend',json={'challenge_id':ident});self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(self.verify(ident,code).status_code,401)
    def test_session_absolute_expiry_and_no_extension(self):
        ident,code=self.challenge();self.verify(ident,code)
        with self.Session() as db: before=db.query(sec.TrustedSession).one().expires_at
        self.client.post('/auth/session')
        with self.Session() as db:
            session=db.query(sec.TrustedSession).one();self.assertEqual(session.expires_at,before)
            session.created_at-=timedelta(days=11);session.verified_at-=timedelta(days=11);session.expires_at-=timedelta(days=11);db.commit()
        self.assertEqual(self.client.post('/auth/session').status_code,401)
    def test_disabled_and_password_changed_revoke(self):
        ident,code=self.challenge();self.verify(ident,code)
        with self.Session() as db:
            user=db.get(User,1);user.password_hash=auth.get_password_hash('changed-synthetic');db.commit()
        self.assertEqual(self.client.post('/auth/session').status_code,401)
        with self.Session() as db:db.get(User,1).is_active=False;db.commit()
        self.assertEqual(self.login().status_code,401)
    def test_cors_csrf_and_cookie_flags(self):
        self.assertEqual(self.client.post('/auth/session',headers={'Origin':'https://evil.example'}).status_code,403)
        with patch.dict(os.environ,{'APP_ENV':'production'}):
            self.assertTrue(sec.cookies()['secure']);self.assertTrue(sec.cookies()['httponly'])
            self.assertEqual(sec.cookies()['samesite'],'lax')
    def test_shared_limits_daily_and_login(self):
        for _ in range(10):
            with self.Session() as db:sec.limit(db,'synthetic-day',10,86400);db.commit()
        with self.Session() as db:
            with self.assertRaises(Exception) as ctx:sec.limit(db,'synthetic-day',10,86400)
            self.assertEqual(ctx.exception.status_code,429)
        for _ in range(20):
            r=self.client.post('/login',data={'username':'0799999999','password':'wrong'});self.assertEqual(r.status_code,401)
        self.assertEqual(self.client.post('/login',data={'username':'0799999999','password':'wrong'}).status_code,429)
    def test_user_admin_controls_and_alias_duplicates(self):
        self.assertEqual(self.client.put('/users/2',json={'is_active':False},headers=self.headers).status_code,409)
        with self.Session() as db:db.get(User,1).is_active=False;db.commit()
        self.assertEqual(self.client.put('/users/2',json={'role':'owner'},headers=self.headers).status_code,409)
        self.assertEqual(self.client.post('/users/',json={'name':'duplicate','phone':'+254722760992','password':'x'},headers=self.headers).status_code,400)
    def test_recent_auth_required(self):
        old=auth.create_access_token({'sub':'2','role':'admin','auth_time':sec.epoch(sec.now()-timedelta(minutes=11))})
        self.assertEqual(self.client.put('/users/3',json={'phone':'0700000005'},headers={'Authorization':'Bearer '+old}).status_code,403)
    def test_duplicate_creation_once_and_payload_conflict(self):
        payload={'name':'New owner','phone':'0700000005','password':'synthetic-password','role':'owner'}
        headers={**self.headers,'Idempotency-Key':'synthetic-create'}
        first=self.client.post('/users/',json=payload,headers=headers);self.assertEqual(first.status_code,200,first.text)
        second=self.client.post('/users/',json=payload,headers=headers);self.assertEqual(second.json()['id'],first.json()['id'])
        self.assertEqual(second.headers['idempotency-replayed'],'true')
        payload['phone']='0700000006';self.assertEqual(self.client.post('/users/',json=payload,headers=headers).status_code,409)
        with self.Session() as db:self.assertEqual(db.query(User).filter(User.phone=='+254700000005').count(),1)
    def test_fuel_archive_restore_preserves_amount_and_excludes_sum(self):
        response=self.client.delete('/trips/1/fuel?reason=Duplicate%20entry',headers=self.headers);self.assertEqual(response.status_code,204,response.text)
        with self.Session() as db:
            self.assertEqual(db.query(FuelExpense).count(),0)
            self.assertIsNone(db.query(func.sum(FuelExpense.amount)).scalar())
            retained=db.query(FuelExpense).execution_options(include_archived=True).one();self.assertEqual(retained.amount,100)
            with patch.dict(os.environ,{'SECURITY_CONTROLS_ENABLED':'false','ADMIN_SMS_OTP_ENABLED':'false'}):
                self.assertEqual(db.query(FuelExpense).count(),0)
        response=self.client.post('/trips/1/fuel/restore?reason=Reviewed%20original',headers=self.headers);self.assertEqual(response.status_code,200,response.text)
        with self.Session() as db:self.assertEqual(db.query(FuelExpense).one().amount,100)
    def test_expense_soft_delete_restore_and_immutable_audit(self):
        r=self.client.delete('/expenses/1?reason=Duplicate',headers=self.headers);self.assertEqual(r.status_code,200,r.text)
        with self.Session() as db:self.assertTrue(db.get(Expense,1).is_deleted)
        r=self.client.post('/expenses/1/restore?reason=Reviewed',headers=self.headers);self.assertEqual(r.status_code,200,r.text)
        with self.Session() as db:
            self.assertFalse(db.get(Expense,1).is_deleted)
            with self.assertRaises(Exception):db.execute(text('DELETE FROM security_audit_events'))
    def test_role_permissions_and_unauthenticated(self):
        for role,uid in [('owner',3),('driver',4)]:
            token=auth.create_access_token({'sub':str(uid),'role':role})
            self.assertEqual(self.client.get('/users/',headers={'Authorization':'Bearer '+token}).status_code,403)
            self.assertEqual(self.client.put('/users/2',json={'role':'owner'},headers={'Authorization':'Bearer '+token}).status_code,403)
        self.assertEqual(self.client.get('/users/').status_code,401)
        self.assertEqual(self.client.post('/users/',json={}).status_code,401)
    def test_existing_data_and_migration_idempotency(self):
        with self.Session() as db:
            self.assertEqual(db.query(User).count(),4);self.assertEqual(db.query(Order).count(),1)
            self.assertEqual(db.query(Trip).count(),1);self.assertEqual(db.query(Vehicle).count(),1)
            self.assertEqual(db.get(FuelExpense,1).amount,100)
    def test_enrolled_account_stays_protected_when_pilot_paused(self):
        ident,code=self.challenge();self.assertEqual(self.verify(ident,code).status_code,200)
        with patch.dict(os.environ,{'ADMIN_SMS_OTP_ENABLED':'false'}):
            self.assertEqual(self.login().status_code,503)
            legacy=auth.create_access_token({'sub':'1','role':'admin'})
            self.assertEqual(self.client.get('/users/me',headers={'Authorization':'Bearer '+legacy}).status_code,401)
            self.assertEqual(self.client.post('/auth/session').status_code,200)
    def test_account_change_revokes_existing_session_and_keeps_enrollment(self):
        ident,code=self.challenge();r=self.verify(ident,code);token=r.json()['access_token']
        r=self.client.put('/users/1',json={'phone':'0700000008'},headers=self.headers)
        self.assertEqual(r.status_code,409,r.text)  # independent verification required
        with self.Session() as db:
            db.get(User,1).phone='+254700000008';db.commit()  # synthetic operator change
        self.assertEqual(self.client.post('/auth/session').status_code,401)
        self.assertEqual(self.client.get('/users/me',headers={'Authorization':'Bearer '+token}).status_code,401)
        with self.Session() as db:self.assertTrue(sec.requires_otp(db,db.get(User,1)))
    def test_concurrent_duplicate_is_reserved_once(self):
        import time
        @self.app.post('/orders/synthetic-slow')
        def write():
            time.sleep(.2)
            with self.Session() as db:
                db.add(Expense(trip_id=1,amount=7,description='Synthetic duplicate test'));db.commit()
            return {'id':123}
        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses=list(pool.map(lambda _:self.client.post('/orders/synthetic-slow',json={},headers={**self.headers,'Idempotency-Key':'concurrent'}).status_code,range(2)))
        self.assertEqual(sorted(statuses),[200,409])
        with self.Session() as db:self.assertEqual(db.query(Expense).filter(Expense.description=='Synthetic duplicate test').count(),1)
    def test_uncertain_handler_failure_never_reexecutes(self):
        from fastapi import HTTPException
        @self.app.post('/orders/synthetic-failure')
        def write():
            with self.Session() as db:
                db.add(Expense(trip_id=1,amount=7,description='Synthetic uncertain commit'));db.commit()
            raise HTTPException(500,'Synthetic post-commit error')
        r=self.client.post('/orders/synthetic-failure',json={},headers=self.headers);self.assertEqual(r.status_code,500)
        r=self.client.post('/orders/synthetic-failure',json={},headers=self.headers);self.assertEqual(r.status_code,409)
        with self.Session() as db:self.assertEqual(db.query(Expense).filter(Expense.description=='Synthetic uncertain commit').count(),1)
    def test_concurrent_admin_deactivations_leave_an_admin(self):
        # Same actor is not allowed to deactivate itself. A concurrent pair cannot remove both.
        other=auth.create_access_token({'sub':'1','role':'admin','auth_time':sec.epoch(sec.now())})
        with patch.dict(os.environ,{'ADMIN_SMS_OTP_ENABLED':'false'}):
            with ThreadPoolExecutor(max_workers=2) as pool:
                tasks=[pool.submit(self.client.put,'/users/1',json={'is_active':False},headers=self.headers),
                       pool.submit(self.client.put,'/users/2',json={'is_active':False},headers={'Authorization':'Bearer '+other})]
                statuses=[f.result().status_code for f in tasks]
            self.assertLessEqual(statuses.count(200),1)
        with self.Session() as db:self.assertGreaterEqual(db.query(User).filter(User.role=='admin',User.is_active.is_(True)).count(),1)
    def test_sms_budget_and_invalid_challenge_attempts_persist(self):
        with self.Session() as db:
            for i in range(10):sec.limit(db,'otp-day:account:1',10,86400)
            db.commit()
        self.assertEqual(self.login().status_code,429);self.assertEqual(self.sms.call_count,0)
        for _ in range(60):
            r=self.verify('0'*48,'111111');self.assertEqual(r.status_code,401)
        self.assertEqual(self.verify('0'*48,'111111').status_code,429)
    def test_existing_sms_sender_has_request_scoped_abuse_limits(self):
        from unittest.mock import Mock
        from utils import sms
        client=Mock();client.send.return_value={'SMSMessageData':{'Recipients':[{'statusCode':100}]}}
        context=sec.actor_context.set(2)
        try:
            with patch('database.SessionLocal',self.Session),patch('utils.sms.get_sms_client',return_value=client):
                for _ in range(10):self.assertNotIn('error',real_send_sms(['0700000005'],'Synthetic notification'))
                self.assertEqual(real_send_sms(['0700000005'],'Synthetic notification')['code'],'rate_limited')
            self.assertEqual(client.send.call_count,10)
        finally:
            sec.actor_context.reset(context)
    def test_migration_from_legacy_fuel_schema_preserves_business_records(self):
        sql=Path('migrations/009_admin_security.sql').read_text()
        with self.engine.begin() as c:
            before={name:c.execute(text(f'SELECT count(*) FROM {name}')).scalar() for name in ['users','orders','trips','vehicles','expenses','commissions','fuel_expenses']}
            original=c.execute(text('SELECT id,trip_id,amount,litres,price_per_litre FROM fuel_expenses')).all()
            # Restore ONLY this disposable fixture to the pre-009 fuel schema.
            c.execute(text('ALTER TABLE fuel_expenses DROP COLUMN is_deleted'))
            c.exec_driver_sql(sql)
            self.assertEqual(original,c.execute(text('SELECT id,trip_id,amount,litres,price_per_litre FROM fuel_expenses')).all())
            self.assertFalse(c.execute(text('SELECT is_deleted FROM fuel_expenses WHERE id=1')).scalar())
            after={name:c.execute(text(f'SELECT count(*) FROM {name}')).scalar() for name in before}
            self.assertEqual(before,after)

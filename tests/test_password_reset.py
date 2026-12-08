"""Recovery tests use synthetic accounts in disposable local PostgreSQL. SMS mocked."""
import os,unittest,re,io,json
import test_admin_security as fixture
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from sqlalchemy import text
from fastapi import HTTPException
from routers import password_reset as api
from services import password_reset as reset,admin_security as sec
from models import User
from routers import auth

@unittest.skipUnless(fixture.URL,'Explicit local disposable SECURITY_TEST_URL required')
class PasswordResetTests(fixture.AdminSecurityTests):
    # Inherit setup only; don't repeat the entire 009 suite through inheritance.
    def setUp(self):
        super().setUp()
        os.environ['PASSWORD_RESET_ENABLED']='true'
        os.environ['ADMIN_SMS_OTP_ENABLED']='false'
        self.app.include_router(api.router)
        patch('routers.password_reset.SessionLocal',self.Session).start()
        self.base='/auth/password-reset'
    def enroll(self,user_id=1):
        with self.Session() as db:
            reset.enroll(db,db.get(User,user_id),db.get(User,2),'SYNTHETIC independent identity review')
            db.commit()
            marker=db.get(reset.RecoveryPhone,user_id)
            marker.verified_at-=timedelta(hours=25);marker.eligible_after-=timedelta(hours=25);db.commit()
    def request_reset(self,number='0722760992',client=None):
        r=(client or self.client).post(self.base+'/request',json={'phone':number});self.assertEqual(r.status_code,202,r.text)
        return r.json()
    def code(self):return re.search(r'code: (\d{6})',self.sms.call_args.args[1]).group(1)
    def verify_reset(self,data,code=None,client=None):
        return (client or self.client).post(self.base+'/verify',json={'challenge_id':data['challenge_id'],'browser_token':data['browser_token'],'code':code or self.code()})
    def grant(self):
        self.enroll();data=self.request_reset();r=self.verify_reset(data);self.assertEqual(r.status_code,200,r.text)
        return data,r.json()['reset_token']
    def complete_reset(self,data,grant,password='A fresh transport passphrase 2026!',client=None):
        return (client or self.client).post(self.base+'/complete',json={'challenge_id':data['challenge_id'],'browser_token':data['browser_token'],'reset_token':grant,'new_password':password})
    def test_full_flow_and_fresh_login_only(self):
        data,grant=self.grant();self.assertNotIn('access_token',data)
        r=self.complete_reset(data,grant);self.assertEqual(r.status_code,200,r.text)
        self.assertNotIn('access_token',r.json());self.assertIn('no-store',r.headers['cache-control'])
        self.assertEqual(self.client.post('/login',data={'username':'0722760992','password':'test-password'}).status_code,401)
        login=self.client.post('/login',data={'username':'0722760992','password':'A fresh transport passphrase 2026!'})
        self.assertEqual(login.status_code,200,login.text)
        self.assertEqual(self.client.get('/users/me',headers={'Authorization':'Bearer '+login.json()['access_token']}).status_code,200)
    def test_unknown_unverified_inactive_have_same_generic_shape(self):
        self.enroll()
        responses=[self.request_reset('0722760992'),self.request_reset('0799999999'),self.request_reset('0700000003')]
        with self.Session() as db:db.get(User,4).is_active=False;db.commit()
        responses.append(self.request_reset('0700000004'))
        self.assertEqual(len({r['message'] for r in responses}),1)
        for r in responses:self.assertEqual(set(r),{'message','challenge_id','browser_token','expires_in','resend_after'})
        self.assertEqual(self.sms.call_count,1)
    def test_phone_cooling_period_and_self_enrollment_denied(self):
        with self.Session() as db:
            with self.assertRaises(HTTPException):reset.enroll(db,db.get(User,1),db.get(User,1),'Synthetic self approval')
            reset.enroll(db,db.get(User,1),db.get(User,2),'Synthetic independent review');db.commit()
        self.request_reset();self.sms.assert_not_called()
    def test_aliases_match_account_and_share_cooldown(self):
        self.enroll();self.request_reset('+254722760992')
        self.assertEqual(self.client.post(self.base+'/request',json={'phone':'254722760992'}).status_code,429)
        self.assertEqual(self.client.post(self.base+'/request',json={'phone':'0722760992'}).status_code,429)
        self.assertEqual(self.sms.call_count,1)
    def test_wrong_codes_stop_after_five(self):
        self.enroll();data=self.request_reset();correct=self.code();wrong='111111' if correct!='111111' else '222222'
        for _ in range(5):self.assertEqual(self.verify_reset(data,wrong).status_code,400)
        self.assertEqual(self.verify_reset(data,correct).status_code,400)
        with self.Session() as db:self.assertEqual(db.get(reset.ResetChallenge,data['challenge_id']).attempts,5)
    def test_fifth_attempt_may_succeed_once(self):
        self.enroll();data=self.request_reset();correct=self.code();wrong='111111' if correct!='111111' else '222222'
        for _ in range(4):self.assertEqual(self.verify_reset(data,wrong).status_code,400)
        verified=self.verify_reset(data,correct);self.assertEqual(verified.status_code,200,verified.text)
        self.assertEqual(self.complete_reset(data,verified.json()['reset_token']).status_code,200)
    def test_expired_code_and_expired_grant(self):
        data,grant=self.grant()
        with self.Session() as db:
            ch=db.get(reset.ResetChallenge,data['challenge_id']);ch.created_at-=timedelta(minutes=6);ch.expires_at-=timedelta(minutes=6);db.commit()
        self.assertEqual(self.verify_reset(data,'123456').status_code,400)
        self.assertEqual(self.complete_reset(data,grant).status_code,400)
    def test_code_and_grant_are_one_time(self):
        data,grant=self.grant();self.assertEqual(self.verify_reset(data).status_code,400)
        self.assertEqual(self.complete_reset(data,grant).status_code,200)
        self.assertEqual(self.complete_reset(data,grant).status_code,400)
    def test_wrong_browser_or_grant_cannot_reset(self):
        data,grant=self.grant();copy=dict(data);copy['browser_token']='x'*43
        self.assertEqual(self.complete_reset(copy,grant).status_code,400)
        self.assertEqual(self.complete_reset(data,'x'*64).status_code,400)
        self.assertEqual(self.complete_reset(data,grant).status_code,200)
    def test_reset_cannot_be_completed_with_code_without_grant(self):
        self.enroll();data=self.request_reset()
        self.assertEqual(self.complete_reset(data,'x'*64).status_code,400)
    def test_login_and_reset_codes_are_not_interchangeable(self):
        self.enroll()
        with patch.dict(os.environ,{'ADMIN_SMS_OTP_ENABLED':'true'}):
            ident,login_code=super().challenge()
        # Age only the local test cooldown budgets so both purposes can be exercised.
        with self.Session() as db:db.query(sec.Bucket).delete();db.commit()
        data=self.request_reset();reset_code=self.code()
        self.assertEqual(self.verify_reset({'challenge_id':ident,'browser_token':data['browser_token']},login_code).status_code,400)
        with patch.dict(os.environ,{'ADMIN_SMS_OTP_ENABLED':'true'}):self.assertEqual(super().verify(data['challenge_id'],reset_code).status_code,401)
        self.assertEqual(self.verify_reset(data,reset_code).status_code,200)
    def test_provider_failure_is_generic_and_cannot_bypass(self):
        self.enroll();self.sms.return_value={'error':'Synthetic provider failure'}
        data=self.request_reset();self.assertEqual(data['message'],reset.GENERIC)
        self.assertEqual(self.verify_reset(data,'123456').status_code,400)
    def test_duplicate_concurrent_requests_send_at_most_once(self):
        self.enroll()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:self.client.post(self.base+'/request',json={'phone':'0722760992'}).status_code,range(2)))
        self.assertEqual(sorted(results),[202,429]);self.assertEqual(self.sms.call_count,1)
    def test_concurrent_verification_only_one_grant(self):
        self.enroll();data=self.request_reset();code=self.code()
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(lambda _:self.verify_reset(data,code).status_code,range(2)))
        self.assertEqual(sorted(results),[200,400])
    def test_concurrent_completion_only_one_password_change(self):
        data,grant=self.grant()
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(lambda _:self.complete_reset(data,grant).status_code,range(2)))
        self.assertEqual(sorted(results),[200,400])
        with self.Session() as db:self.assertEqual(db.query(sec.Audit).filter(sec.Audit.action=='password_reset_completed').count(),1)
    def test_revokes_short_jwt_even_when_flags_later_disabled(self):
        old=auth.create_access_token({'sub':'1','role':'admin'})
        data,grant=self.grant();self.assertEqual(self.complete_reset(data,grant).status_code,200)
        with patch.dict(os.environ,{'SECURITY_CONTROLS_ENABLED':'false','ADMIN_SMS_OTP_ENABLED':'false','PASSWORD_RESET_ENABLED':'false'}):
            self.assertEqual(self.client.get('/users/me',headers={'Authorization':'Bearer '+old}).status_code,401)
    def test_revokes_trusted_sessions_and_all_challenges(self):
        self.enroll()
        with patch.dict(os.environ,{'ADMIN_SMS_OTP_ENABLED':'true'}):
            ident,code=super().challenge();verified=super().verify(ident,code);self.assertEqual(verified.status_code,200,verified.text)
        token=verified.json()['access_token']
        with self.Session() as db:db.query(sec.Bucket).delete();db.commit()
        data=self.request_reset();r=self.verify_reset(data);self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(self.complete_reset(data,r.json()['reset_token']).status_code,200)
        self.assertEqual(self.client.post('/auth/session').status_code,401)
        self.assertEqual(self.client.get('/users/me',headers={'Authorization':'Bearer '+token}).status_code,401)
        with self.Session() as db:
            self.assertEqual(db.query(sec.TrustedSession).filter(sec.TrustedSession.revoked_at.is_(None)).count(),0)
            self.assertEqual(db.query(sec.Challenge).filter(sec.Challenge.consumed_at.is_(None)).count(),0)
            self.assertEqual(db.query(reset.ResetChallenge).filter(reset.ResetChallenge.consumed_at.is_(None),reset.ResetChallenge.user_id==1).count(),0)
    def test_unverified_phone_change_cannot_become_recovery(self):
        self.enroll()
        r=self.client.put('/users/1',json={'phone':'0700000008'},headers=self.headers);self.assertEqual(r.status_code,409,r.text)
        with self.Session() as db:db.get(User,1).phone='+254700000008';db.commit()
        self.request_reset('0700000008');self.sms.assert_not_called()
        with self.Session() as db:self.assertIsNotNone(db.get(reset.RecoveryPhone,1).revoked_at)
    def test_strength_rules_and_password_reuse(self):
        data,grant=self.grant()
        for password in ['short','aaaaaaaaaaaa','password1234','é'*40]:
            self.assertEqual(self.complete_reset(data,grant,password).status_code,400)
        self.assertEqual(self.complete_reset(data,grant,'A fresh transport passphrase 2026!').status_code,200)
    def test_audit_contains_no_password_code_or_grant(self):
        data,grant=self.grant();code=self.code();password='A fresh transport passphrase 2026!'
        self.complete_reset(data,grant,password)
        with self.Session() as db:
            contents=json.dumps([r.details for r in db.query(sec.Audit).all()])
            for secret in [password,code,grant,data['browser_token']]:self.assertNotIn(secret,contents)
            user=db.get(User,1);self.assertTrue(auth.verify_password(password,user.password_hash));self.assertNotEqual(user.password_hash,password)
    def test_feature_independent_of_login_otp_and_can_be_disabled(self):
        self.assertFalse(sec.otp_enabled());data,grant=self.grant();self.assertEqual(self.complete_reset(data,grant).status_code,200)
        with patch.dict(os.environ,{'PASSWORD_RESET_ENABLED':'false'}):self.assertEqual(self.client.post(self.base+'/request',json={'phone':'0722760992'}).status_code,404)
    def test_csrf_and_shared_phone_daily_limit(self):
        self.assertEqual(self.client.post(self.base+'/request',json={'phone':'0722760992'},headers={'Origin':'https://evil.example'}).status_code,403)
        with self.Session() as db:
            sec.limit(db,'otp-day:phone:'+sec.digest('+254722760992'),1,86400);db.commit()
            bucket=db.query(sec.Bucket).filter(sec.Bucket.count==1).first();bucket.count=10;db.commit()
        self.assertEqual(self.client.post(self.base+'/request',json={'phone':'0722760992'}).status_code,429)
    def test_response_sent_before_any_provider_work(self):
        import asyncio
        self.enroll()
        events=[]
        body=json.dumps({'phone':'0722760992'}).encode()
        async def receive():return {'type':'http.request','body':body,'more_body':False}
        async def send(message):events.append(message)
        sent_before_provider=[]
        def provider(*args):
            sent_before_provider.append(any(e['type']=='http.response.body' and not e.get('more_body',False) for e in events))
            return {'SMSMessageData':{'Recipients':[{'statusCode':100}]}}
        self.sms.side_effect=provider
        scope={'type':'http','asgi':{'version':'3.0','spec_version':'2.4'},'http_version':'1.1',
            'method':'POST','scheme':'http','path':self.base+'/request','raw_path':(self.base+'/request').encode(),
            'query_string':b'', 'root_path':'','server':('testserver',80),'client':('testclient',50000),
            'headers':[(b'host',b'testserver'),(b'content-type',b'application/json'),(b'origin',b'http://localhost:5173'),(b'x-smithsons-client',b'web')]}
        asyncio.run(self.app(scope,receive,send))
        self.assertEqual(events[0]['status'],202);self.sms.assert_called_once();self.assertEqual(sent_before_provider,[True])
    def test_startup_requires_migration_even_before_feature_activation(self):
        sec.validate_configuration(self.engine)
        with self.engine.begin() as c:c.exec_driver_sql('DROP TABLE auth_recovery_phones')
        with patch.dict(os.environ,{'PASSWORD_RESET_ENABLED':'false'}):
            with self.assertRaisesRegex(RuntimeError,'migration 010'):sec.validate_configuration(self.engine)
    def test_bulk_bootstrap_cannot_seed_shared_passwords(self):
        import ast
        tree=ast.parse(Path('import_data.py').read_text())
        self.assertNotIn('seed_dummy_drivers',Path('import_data.py').read_text())
        for node in ast.walk(tree):
            if isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute) and node.func.attr=='hash':
                self.assertFalse(any(isinstance(a,ast.Constant) and isinstance(a.value,str) for a in node.args))
        self.assertFalse(hasattr(__import__('create_users'),'create_drivers'))
    def test_original_accounts_and_business_records_preserved_by_migration(self):
        with self.Session() as db:
            before=[(u.id,u.phone,u.password_hash,u.role,u.is_active) for u in db.query(User).order_by(User.id)]
            db.execute(text(Path('migrations/010_password_reset.sql').read_text()));db.commit()
            after=[(u.id,u.phone,u.password_hash,u.role,u.is_active) for u in db.query(User).order_by(User.id)]
            self.assertEqual(before,after);self.assertEqual(db.query(reset.RecoveryPhone).count(),0)

for name in dir(fixture.AdminSecurityTests):
    if name.startswith('test_') and name not in PasswordResetTests.__dict__:setattr(PasswordResetTests,name,None)
from pathlib import Path

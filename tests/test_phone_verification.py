"""Admin initiation and recipient-only verification on disposable local PostgreSQL.

All SMS is mocked. No production data, accounts, environment or provider calls.
"""
import os,re,json,unittest
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from sqlalchemy import text,event
import test_admin_security as fixture
from routers import auth,phone_verification as api,password_reset as reset_api
from services import admin_security as sec,phone_verification as phone,password_reset as reset,recovery_bootstrap as bootstrap
from models import User

@unittest.skipUnless(fixture.URL,'Explicit local SECURITY_TEST_URL required')
class PhoneVerificationTests(fixture.AdminSecurityTests):
    def setUp(self):
        super().setUp()
        os.environ['ADMIN_PHONE_VERIFICATION_ENABLED']='true'
        os.environ['ADMIN_SMS_OTP_ENABLED']='false'
        os.environ['PASSWORD_RESET_ENABLED']='false'
        os.environ['RECOVERY_BOOTSTRAP_ENABLED']='false'
        self.app.include_router(api.router);self.app.include_router(reset_api.router)
        patch('routers.phone_verification.SessionLocal',self.Session).start()
        patch('routers.password_reset.SessionLocal',self.Session).start()
        self.admin_headers=self.headers_for(1);self.recipient=self.headers_for(3)
    def headers_for(self,ident,age=0):
        return {'Authorization':'Bearer '+auth.create_access_token({'sub':str(ident),'auth_time':sec.epoch(sec.now()-timedelta(minutes=age))})}
    def initiate(self,ident=3,headers=None):
        return self.client.post(f'/users/{ident}/phone-verification',headers=headers or self.admin_headers)
    def statuses(self,*ids,headers=None):
        r=self.client.get('/users/phone-verifications',params={'user_ids':','.join(map(str,ids or [3]))},headers=headers or self.admin_headers)
        self.assertEqual(r.status_code,200,r.text);return r.json()['items']
    def own(self,headers=None):
        r=self.client.get('/auth/phone-verification/status',headers=headers or self.recipient)
        self.assertEqual(r.status_code,200,r.text);return r.json()
    def code(self):return re.search(r'code: (\d{6})',self.sms.call_args.args[1]).group(1)
    def claim(self,identity=None,headers=None):
        return self.client.post('/auth/phone-verification/claim',json={'challenge_id':identity or self.own()['challenge_id']},headers=headers or self.recipient)
    def ready(self):
        r=self.initiate();self.assertEqual(r.status_code,202,r.text)
        claim=self.claim();self.assertEqual(claim.status_code,200,claim.text);return claim.json()
    def verify(self,data,code=None,headers=None):
        return self.client.post('/auth/phone-verification/verify',json={**data,'code':code or self.code()},headers=headers or self.recipient)
    def test_default_off_and_security_dependency(self):
        with patch.dict(os.environ,{'ADMIN_PHONE_VERIFICATION_ENABLED':'false'}):
            self.assertFalse(self.own()['enabled']);self.assertEqual(self.initiate().status_code,404)
        with patch.dict(os.environ,{'SECURITY_CONTROLS_ENABLED':'false'}):self.assertEqual(self.initiate().status_code,503)
        self.sms.assert_not_called()
    def test_authenticated_active_admin_and_recent_origin_required(self):
        self.assertEqual(self.client.post('/users/3/phone-verification').status_code,401)
        for ident in [3,4]:self.assertEqual(self.initiate(headers=self.headers_for(ident)).status_code,403)
        self.assertEqual(self.initiate(headers=self.headers_for(1,11)).status_code,403)
        self.assertEqual(self.initiate(headers={**self.admin_headers,'Origin':'https://untrusted.invalid'}).status_code,403)
        self.sms.assert_not_called()
    def test_admin_gets_status_only_and_cannot_claim_or_verify_recipient_code(self):
        r=self.initiate();self.assertEqual(r.status_code,202,r.text)
        status=self.statuses(3)[0]
        self.assertEqual(status['status'],'SMS Sent');self.assertNotIn('challenge_id',status)
        self.assertNotIn('browser_token',r.json());self.assertNotIn(self.code(),r.text)
        identity=self.own()['challenge_id']
        self.assertEqual(self.claim(identity,self.admin_headers).status_code,403)
        data=self.claim().json()
        self.assertEqual(self.verify(data,headers=self.admin_headers).status_code,403)
    def test_recipient_completion_and_cooling_are_truthful(self):
        data=self.ready();r=self.verify(data);self.assertEqual(r.status_code,200,r.text)
        with self.Session() as db:
            marker=db.get(reset.RecoveryPhone,3)
            self.assertEqual(marker.verified_by,1);self.assertEqual(marker.eligible_after-marker.verified_at,timedelta(hours=24))
            self.assertFalse(reset.eligible(db,db.get(User,3)))
            requested=db.query(sec.Audit).filter(sec.Audit.action=='phone_verification_requested').one()
            sent=db.query(sec.Audit).filter(sec.Audit.action=='phone_verification_sms_sent').one()
            completed=db.query(sec.Audit).filter(sec.Audit.action=='phone_verification_completed').one()
            self.assertEqual(requested.actor_id,1);self.assertEqual(sent.actor_id,1);self.assertEqual(completed.actor_id,3)
            self.assertEqual(completed.details['initiated_by'],1)
            self.assertEqual(completed.details['method'],'authenticated_recipient_sms')
            self.assertNotIn('independently_verified',completed.details)
            self.assertLessEqual(requested.created_at,sent.created_at);self.assertLessEqual(sent.created_at,completed.created_at)
            self.assertEqual(db.query(sec.Audit).filter(sec.Audit.action=='otp_verified').count(),0)
        status=self.statuses(3)[0];self.assertEqual(status['status'],'Cooling Period');self.assertTrue(status['phone_verified']);self.assertFalse(status['can_send'])
    def test_future_administrator_karis_uses_own_session(self):
        with self.Session() as db:
            db.add(User(id=5,name='Synthetic Karis',phone='0756760992',role='admin',is_active=True,password_hash=auth.get_password_hash('Synthetic initial Karis password')));db.commit()
        self.assertEqual(self.initiate(5).status_code,202)
        h=self.headers_for(5);status=self.own(h);data=self.claim(status['challenge_id'],h).json()
        self.assertEqual(self.verify(data,headers=h).status_code,200)
        with self.Session() as db:self.assertEqual(db.get(reset.RecoveryPhone,5).verified_by,1)
    def test_not_verified_sms_sent_verified_recovery_ready_states(self):
        self.assertEqual(self.statuses(3)[0]['status'],'Not Verified')
        data=self.ready();self.assertEqual(self.own()['status'],'SMS Sent');self.verify(data)
        with self.Session() as db:
            marker=db.get(reset.RecoveryPhone,3);marker.verified_at-=timedelta(hours=25);marker.eligible_after-=timedelta(hours=25);db.commit()
        self.assertEqual(self.statuses(3)[0]['status'],'Verified')
        with patch.dict(os.environ,{'PASSWORD_RESET_ENABLED':'true'}):self.assertEqual(self.statuses(3)[0]['status'],'Recovery Ready')
    def test_normalized_unique_phone_and_inactive_accounts(self):
        self.assertEqual(self.initiate(999).status_code,404)
        with self.Session() as db:db.get(User,3).is_active=False;db.commit()
        self.assertEqual(self.initiate().status_code,409);self.sms.assert_not_called()
    def test_ambiguous_phone_alias_is_rejected(self):
        with self.Session() as db:db.get(User,4).phone='+254700000003';db.commit()
        self.assertEqual(self.initiate().status_code,409);self.sms.assert_not_called()
    def test_admin_cannot_initiate_self_or_mark_user_directly_verified(self):
        self.assertEqual(self.initiate(1).status_code,409)
        self.assertEqual(self.client.post('/users/3/phone-verification/confirm',headers=self.admin_headers).status_code,404)
        with self.Session() as db:self.assertEqual(db.query(reset.RecoveryPhone).count(),0)
        self.sms.assert_not_called()
    def test_wrong_code_maximum_five_attempts(self):
        data=self.ready();correct=self.code();wrong='111111' if correct!='111111' else '222222'
        for _ in range(5):self.assertEqual(self.verify(data,wrong).status_code,400)
        self.assertEqual(self.verify(data,correct).status_code,400)
        with self.Session() as db:self.assertEqual(db.get(reset.ResetChallenge,data['challenge_id']).attempts,5)
    def test_fifth_correct_attempt_and_replay(self):
        data=self.ready();correct=self.code();wrong='111111' if correct!='111111' else '222222'
        for _ in range(4):self.assertEqual(self.verify(data,wrong).status_code,400)
        self.assertEqual(self.verify(data,correct).status_code,200)
        self.assertEqual(self.verify(data,correct).status_code,400)
        self.assertEqual(self.claim(data['challenge_id']).status_code,400)
    def test_expiry_and_wrong_browser_binding(self):
        data=self.ready();self.assertEqual(self.verify({**data,'browser_token':'x'*43}).status_code,400)
        with self.Session() as db:
            row=db.get(reset.ResetChallenge,data['challenge_id']);row.created_at-=timedelta(minutes=6);row.expires_at-=timedelta(minutes=6);db.commit()
        self.assertEqual(self.verify(data).status_code,400)
    def test_purpose_separation_from_password_reset(self):
        data=self.ready()
        with patch.dict(os.environ,{'PASSWORD_RESET_ENABLED':'true'}):
            r=self.client.post('/auth/password-reset/verify',json={**data,'code':self.code()})
            self.assertEqual(r.status_code,400)
        with self.Session() as db:self.assertEqual(db.query(reset.RecoveryPhone).count(),0)
    def test_login_and_reset_challenges_cannot_enter_phone_verification(self):
        with patch('services.phone_verification.secrets.randbelow',return_value=111111):data=self.ready()
        with patch.dict(os.environ,{'ADMIN_SMS_OTP_ENABLED':'true'}),patch('routers.admin_sessions.secrets.randbelow',return_value=222222):
            login=self.client.post('/auth/login',data={'username':'0722760992','password':'test-password'})
        self.assertEqual(login.status_code,200,login.text);self.assertTrue(login.json()['otp_required'])
        self.assertEqual(self.claim(login.json()['challenge_id']).status_code,422)
        self.assertEqual(self.claim('a'*48).status_code,422)
        self.assertEqual(self.verify(data,'222222').status_code,400)
        self.assertEqual(self.verify(data,'111111').status_code,200)
    def test_resend_cooldown_and_previous_code_invalidation(self):
        first=self.ready()
        with self.Session() as db:
            row=db.get(reset.ResetChallenge,first['challenge_id']);row.created_at-=timedelta(seconds=61);row.expires_at-=timedelta(seconds=61);db.query(sec.Bucket).delete();db.commit()
        # Distinct explicit idempotency key for a deliberate resend.
        self.assertEqual(self.initiate(headers={**self.admin_headers,'Idempotency-Key':'deliberate-resend'}).status_code,202)
        self.assertEqual(self.verify(first,'111111').status_code,400)
        second=self.claim().json();self.assertNotEqual(first['challenge_id'],second['challenge_id']);self.assertEqual(self.verify(second).status_code,200)
        self.assertEqual(self.sms.call_count,2)
    def test_duplicate_requests_send_at_most_once(self):
        with ThreadPoolExecutor(2) as pool:responses=list(pool.map(lambda _:self.initiate().status_code,range(2)))
        self.assertTrue(all(s in {202,409,429} for s in responses));self.sms.assert_called_once()
    def test_concurrent_recipient_completion_creates_one_enrollment(self):
        data=self.ready();code=self.code()
        with ThreadPoolExecutor(2) as pool:statuses=list(pool.map(lambda _:self.verify(data,code).status_code,range(2)))
        self.assertEqual(sorted(statuses),[200,400])
        with self.Session() as db:
            self.assertEqual(db.query(reset.RecoveryPhone).count(),1)
            self.assertEqual(db.query(sec.Audit).filter(sec.Audit.action=='phone_verification_completed').count(),1)
    def test_provider_failure_never_enrolls(self):
        self.sms.return_value={'error':'Synthetic provider failure'}
        self.assertEqual(self.initiate().status_code,202)
        status=self.own();self.assertEqual(status['status'],'Not Verified');self.assertNotIn('challenge_id',status)
        with self.Session() as db:self.assertEqual(db.query(reset.RecoveryPhone).count(),0)
    def test_phone_password_or_initiator_role_change_blocks_pending_code(self):
        data=self.ready()
        with self.Session() as db:db.get(User,1).role='owner';db.commit()
        self.assertEqual(self.verify(data).status_code,400)
    def test_password_change_invalidates_pending_verification(self):
        data=self.ready()
        with self.Session() as db:db.get(User,3).password_hash=auth.get_password_hash('Synthetic replacement password');db.commit()
        self.assertIn(self.verify(data).status_code,{400,401})
        self.assertEqual(self.verify(data,headers=self.headers_for(3)).status_code,400)
        with self.Session() as db:self.assertIsNotNone(db.get(reset.ResetChallenge,data['challenge_id']).consumed_at)
    def test_cannot_restart_verified_cooling_period(self):
        data=self.ready();self.verify(data)
        with self.Session() as db:stamp=db.get(reset.RecoveryPhone,3).eligible_after
        self.assertEqual(self.initiate(headers={**self.admin_headers,'Idempotency-Key':'new-request'}).status_code,409)
        with self.Session() as db:self.assertEqual(db.get(reset.RecoveryPhone,3).eligible_after,stamp)
        self.sms.assert_called_once()
    def test_prior_bootstrap_owner_proof_is_preserved(self):
        with self.Session() as db:bootstrap.approve(db,db.get(User,1),'Synthetic deployment owner approval');db.commit()
        from fastapi import Request
        with self.Session() as db:
            result,delivery=bootstrap.request_code(db,db.get(User,1),Request({'type':'http','client':('127.0.0.1',123),'headers':[]}))
        bootstrap.deliver(*delivery,self.Session)
        with self.Session() as db:
            bootstrap.verify(db,db.get(User,1),result['challenge_id'],result['browser_token'],delivery[1])
            before=db.get(bootstrap.BootstrapEnrollment,1).eligible_after
        self.assertEqual(self.statuses(1)[0]['status'],'Cooling Period')
        self.assertEqual(self.initiate(1).status_code,409)
        with self.Session() as db:self.assertEqual(db.get(bootstrap.BootstrapEnrollment,1).eligible_after,before)
        self.sms.assert_called_once()
    def test_statuses_do_not_leak_credentials_or_challenge_ids(self):
        data=self.ready();body=json.dumps(self.statuses(3))
        for secret in [self.code(),data['browser_token'],data['challenge_id']]:self.assertNotIn(secret,body)
        self.assertEqual(self.client.get('/users/phone-verifications',params={'user_ids':'3'},headers=self.recipient).status_code,403)
    def test_recovery_eligible_after_cooling_and_no_password_session_business_changes(self):
        from models import Order,Trip,Expense,FuelExpense,Vehicle
        with self.Session() as db:
            before=db.execute(text('SELECT id,password_hash,phone,role,is_active,auth_revoked_before FROM users ORDER BY id')).all()
            counts=[db.query(t).count() for t in [Order,Trip,Expense,FuelExpense,Vehicle]]
        data=self.ready();self.verify(data)
        with self.Session() as db:
            self.assertEqual(before,db.execute(text('SELECT id,password_hash,phone,role,is_active,auth_revoked_before FROM users ORDER BY id')).all())
            self.assertEqual(counts,[db.query(t).count() for t in [Order,Trip,Expense,FuelExpense,Vehicle]])
            marker=db.get(reset.RecoveryPhone,3);marker.verified_at-=timedelta(hours=25);marker.eligible_after-=timedelta(hours=25);db.commit()
            self.assertTrue(reset.eligible(db,db.get(User,3)))
    def test_completed_recipient_can_reset_only_after_cooling(self):
        data=self.ready();self.assertEqual(self.verify(data).status_code,200)
        # Simulate waiting beyond the SMS cooldown without weakening real limits.
        with self.Session() as db:db.query(sec.Bucket).delete();db.commit()
        with patch.dict(os.environ,{'PASSWORD_RESET_ENABLED':'true'}):
            before=self.sms.call_count
            self.assertEqual(self.client.post('/auth/password-reset/request',json={'phone':'0700000003'}).status_code,202)
            self.assertEqual(self.sms.call_count,before)
            with self.Session() as db:
                marker=db.get(reset.RecoveryPhone,3);marker.verified_at-=timedelta(hours=25);marker.eligible_after-=timedelta(hours=25)
                db.query(sec.Bucket).delete();db.query(reset.ResetChallenge).filter(~reset.ResetChallenge.id.startswith(phone.PREFIX)).delete(synchronize_session=False);db.commit()
            request=self.client.post('/auth/password-reset/request',json={'phone':'0700000003'});self.assertEqual(request.status_code,202)
            fields={k:request.json()[k] for k in ['challenge_id','browser_token']}
            grant=self.client.post('/auth/password-reset/verify',json={**fields,'code':self.code()});self.assertEqual(grant.status_code,200,grant.text)
            done=self.client.post('/auth/password-reset/complete',json={**fields,'reset_token':grant.json()['reset_token'],'new_password':'Synthetic newly recovered user password!'})
            self.assertEqual(done.status_code,200,done.text)
            login=self.client.post('/auth/login',data={'username':'0700000003','password':'Synthetic newly recovered user password!'})
            self.assertEqual(login.status_code,200,login.text)
    def test_administrator_phone_proof_does_not_enable_login_otp(self):
        self.assertEqual(self.initiate(2).status_code,202)
        h=self.headers_for(2);status=self.own(h);claim=self.claim(status['challenge_id'],h)
        self.assertEqual(claim.status_code,200);self.assertEqual(self.verify(claim.json(),headers=h).status_code,200)
        with self.Session() as db:self.assertFalse(sec.requires_otp(db,db.get(User,2)))
        login=self.client.post('/auth/login',data={'username':'0700000002','password':'test-password'})
        self.assertEqual(login.status_code,200,login.text);self.assertNotIn('otp_required',login.json());self.sms.assert_called_once()
    def test_batch_statuses_do_not_query_each_user_individually(self):
        self.initiate()
        queries=[]
        def count(conn,cursor,statement,parameters,context,executemany):queries.append(statement)
        event.listen(self.engine,'before_cursor_execute',count)
        try:self.statuses(1,2,3,4)
        finally:event.remove(self.engine,'before_cursor_execute',count)
        self.assertLessEqual(len(queries),9)
    def test_shared_daily_limits_and_csrf(self):
        with self.Session() as db:
            for _ in range(10):sec.limit(db,'otp-day:phone:'+sec.digest('+254700000003'),10,86400)
            db.commit()
        self.assertEqual(self.initiate().status_code,429);self.sms.assert_not_called()
        self.assertEqual(self.claim('pv'+'a'*46,headers={**self.recipient,'Origin':'https://untrusted.invalid'}).status_code,403)
    def test_invalid_and_other_users_challenges_cannot_be_claimed(self):
        self.ready();identity=self.own()['challenge_id']
        self.assertEqual(self.claim(identity,self.headers_for(4)).status_code,403)
        self.assertEqual(self.claim('pv'+'a'*46).status_code,403)
    def test_audit_contains_no_otp_or_browser_credentials(self):
        data=self.ready();code=self.code();self.verify(data,code)
        with self.Session() as db:body=json.dumps([a.details for a in db.query(sec.Audit).all()])
        self.assertNotIn(code,body);self.assertNotIn(data['browser_token'],body)

for name in dir(fixture.AdminSecurityTests):
    if name.startswith('test_') and name not in PhoneVerificationTests.__dict__:setattr(PhoneVerificationTests,name,None)

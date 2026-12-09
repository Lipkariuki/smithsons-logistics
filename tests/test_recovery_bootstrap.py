"""Synthetic disposable PostgreSQL; every provider send is mocked."""
import os,re,unittest
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from pathlib import Path
from sqlalchemy import text
import test_admin_security as fixture
from models import User
from routers import auth,recovery_bootstrap as api,password_reset as reset_api
from services import admin_security as sec,recovery_bootstrap as bootstrap,password_reset as reset

@unittest.skipUnless(fixture.URL,'Explicit local SECURITY_TEST_URL required')
class BootstrapTests(fixture.AdminSecurityTests):
    def setUp(self):
        super().setUp()
        os.environ['ADMIN_SMS_OTP_ENABLED']='false'
        os.environ['PASSWORD_RESET_ENABLED']='false'
        os.environ['RECOVERY_BOOTSTRAP_ENABLED']='true'
        self.app.include_router(api.router);self.app.include_router(reset_api.router)
        patch('routers.recovery_bootstrap.SessionLocal',self.Session).start()
        patch('routers.password_reset.SessionLocal',self.Session).start()
        self.base='/auth/recovery-enrollment'
        self.pilot_headers=self.headers_for(1)
    def headers_for(self,ident,age=0):
        return {'Authorization':'Bearer '+auth.create_access_token({'sub':str(ident),'role':'admin','auth_time':sec.epoch(sec.now()-timedelta(minutes=age))})}
    def approve(self):
        with self.Session() as db:
            bootstrap.approve(db,db.get(User,1),'SYNTHETIC deployment owner authorization');db.commit()
    def request_code(self):
        r=self.client.post(self.base+'/request',headers=self.pilot_headers)
        self.assertEqual(r.status_code,202,r.text);return r.json()
    def code(self):return re.search(r'code: (\d{6})',self.sms.call_args.args[1]).group(1)
    def verify_code(self,data,code=None,headers=None):
        return self.client.post(self.base+'/verify',headers=headers or self.pilot_headers,json={**{k:data[k] for k in ['challenge_id','browser_token']},'code':code or self.code()})
    def verified(self):
        self.approve();data=self.request_code();r=self.verify_code(data);self.assertEqual(r.status_code,200,r.text);return data
    def test_default_off_and_optional_status(self):
        with patch.dict(os.environ,{'RECOVERY_BOOTSTRAP_ENABLED':'false'}):
            self.assertEqual(self.client.get(self.base+'/status',headers=self.pilot_headers).json(),{'available':False})
            self.assertEqual(self.client.post(self.base+'/request',headers=self.pilot_headers).status_code,404)
        self.sms.assert_not_called()
    def test_requires_operator_approval_no_public_approval_route(self):
        self.assertEqual(self.client.post(self.base+'/request',headers=self.pilot_headers).status_code,403)
        self.assertEqual(self.client.post(self.base+'/approve',headers=self.pilot_headers).status_code,404)
        self.sms.assert_not_called()
    def test_only_one_initial_account_can_be_approved(self):
        self.approve()
        with self.Session() as db:
            with self.assertRaises(Exception):bootstrap.approve(db,db.get(User,2),'Synthetic second approval')
        self.assertEqual(self.client.get(self.base+'/status',headers=self.headers_for(2)).json(),{'available':False})
        self.assertEqual(self.client.post(self.base+'/request',headers=self.headers_for(2)).status_code,403)
    def test_existing_independent_enrollment_closes_bootstrap(self):
        with self.Session() as db:
            reset.enroll(db,db.get(User,2),db.get(User,1),'Synthetic independent ownership check');db.commit()
            with self.assertRaises(Exception):bootstrap.approve(db,db.get(User,1),'Synthetic initial approval')
    def test_login_recent_auth_role_and_origin_required(self):
        self.approve()
        self.assertEqual(self.client.post(self.base+'/request').status_code,401)
        for ident in [3,4]:self.assertEqual(self.client.post(self.base+'/request',headers=self.headers_for(ident)).status_code,403)
        self.assertEqual(self.client.post(self.base+'/request',headers=self.headers_for(1,11)).status_code,403)
        self.assertEqual(self.client.post(self.base+'/request',headers={**self.pilot_headers,'Origin':'https://untrusted.invalid'}).status_code,403)
        self.sms.assert_not_called()
    def test_approval_is_not_phone_verification(self):
        self.approve()
        with self.Session() as db:
            row=db.get(bootstrap.BootstrapEnrollment,1)
            self.assertIsNone(row.verified_at);self.assertIsNone(row.eligible_after)
            self.assertFalse(reset.eligible(db,db.get(User,1)))
            self.assertEqual(db.query(reset.RecoveryPhone).count(),0)
        self.sms.assert_not_called()
    def test_full_verification_cooling_and_password_preservation(self):
        with self.Session() as db:before=db.get(User,1).password_hash
        self.verified()
        with self.Session() as db:
            row=db.get(bootstrap.BootstrapEnrollment,1)
            self.assertEqual(row.eligible_after-row.verified_at,timedelta(hours=24))
            self.assertFalse(reset.eligible(db,db.get(User,1)))
            self.assertEqual(db.get(User,1).password_hash,before)
            self.assertFalse(sec.requires_otp(db,db.get(User,1)))
            self.assertEqual(db.query(reset.RecoveryPhone).count(),0)
        self.assertFalse(reset.enabled());self.assertFalse(sec.otp_enabled())
    def test_expired_approval_cannot_send(self):
        self.approve()
        with self.Session() as db:
            row=db.get(bootstrap.BootstrapEnrollment,1);row.approved_at-=timedelta(days=3);row.approval_expires_at-=timedelta(days=3);db.commit()
        self.assertEqual(self.client.post(self.base+'/request',headers=self.pilot_headers).status_code,403);self.sms.assert_not_called()
    def test_expired_code_and_browser_binding(self):
        self.approve();data=self.request_code()
        wrong={**data,'browser_token':'x'*43}
        self.assertEqual(self.verify_code(wrong).status_code,400)
        with self.Session() as db:
            row=db.get(bootstrap.BootstrapEnrollment,1);row.requested_at-=timedelta(minutes=6);row.expires_at-=timedelta(minutes=6);db.commit()
        self.assertEqual(self.verify_code(data).status_code,400)
    def test_maximum_five_wrong_attempts(self):
        self.approve();data=self.request_code();correct=self.code();wrong='111111' if correct!='111111' else '222222'
        for _ in range(5):self.assertEqual(self.verify_code(data,wrong).status_code,400)
        self.assertEqual(self.verify_code(data,correct).status_code,400)
        with self.Session() as db:self.assertEqual(db.get(bootstrap.BootstrapEnrollment,1).attempts,5)
    def test_fifth_correct_attempt_and_single_use(self):
        self.approve();data=self.request_code();correct=self.code();wrong='111111' if correct!='111111' else '222222'
        for _ in range(4):self.assertEqual(self.verify_code(data,wrong).status_code,400)
        self.assertEqual(self.verify_code(data,correct).status_code,200)
        self.assertEqual(self.verify_code(data,correct).status_code,403)
        self.assertEqual(self.client.post(self.base+'/request',headers=self.pilot_headers).status_code,403)
    def test_provider_failure_does_not_verify(self):
        self.approve();self.sms.return_value={'error':'Synthetic failure'};data=self.request_code()
        self.assertEqual(self.verify_code(data).status_code,400)
        with self.Session() as db:self.assertIsNone(db.get(bootstrap.BootstrapEnrollment,1).verified_at)
    def test_shared_phone_budget_and_strict_cooldown(self):
        self.approve();self.request_code()
        self.assertEqual(self.client.post(self.base+'/request',headers=self.pilot_headers).status_code,429)
        self.assertEqual(self.sms.call_count,1)
    def test_resend_invalidates_previous_challenge(self):
        self.approve()
        with patch('services.recovery_bootstrap.secrets.randbelow',return_value=111111):first=self.request_code()
        with self.Session() as db:
            row=db.get(bootstrap.BootstrapEnrollment,1);row.requested_at-=timedelta(seconds=61);row.expires_at-=timedelta(seconds=61)
            db.query(sec.Bucket).delete();db.commit()
        with patch('services.recovery_bootstrap.secrets.randbelow',return_value=222222):second=self.request_code()
        self.assertNotEqual(first['challenge_id'],second['challenge_id'])
        self.assertEqual(self.verify_code(first,'111111').status_code,400)
        self.assertEqual(self.verify_code(second,'222222').status_code,200)
    def test_verified_phone_change_and_change_back_do_not_revive_proof(self):
        self.verified()
        with self.Session() as db:
            db.execute(text("UPDATE users SET phone='0700000099' WHERE id=1"));db.commit()
            db.execute(text("UPDATE users SET phone='0722760992' WHERE id=1"));db.commit()
            row=db.get(bootstrap.BootstrapEnrollment,1)
            self.assertIsNotNone(row.revoked_at);self.assertFalse(reset.eligible(db,db.get(User,1)))
    def test_startup_requires_bootstrap_schema_only_when_enabling_recovery(self):
        sec.validate_configuration(self.engine)
        with self.engine.begin() as c:c.exec_driver_sql('DROP TABLE auth_recovery_bootstrap')
        with self.assertRaisesRegex(RuntimeError,'migration 011'):sec.validate_configuration(self.engine)
        with patch.dict(os.environ,{'RECOVERY_BOOTSTRAP_ENABLED':'false','PASSWORD_RESET_ENABLED':'false'}):sec.validate_configuration(self.engine)
    def test_shared_daily_budget_blocks_delivery(self):
        self.approve()
        with self.Session() as db:
            for _ in range(10):sec.limit(db,'otp-day:phone:'+sec.digest('+254722760992'),10,86400)
            db.commit()
        self.assertEqual(self.client.post(self.base+'/request',headers=self.pilot_headers).status_code,429)
        self.sms.assert_not_called()
    def test_concurrent_requests_send_once(self):
        self.approve()
        with ThreadPoolExecutor(2) as pool:statuses=list(pool.map(lambda _:self.client.post(self.base+'/request',headers=self.pilot_headers).status_code,range(2)))
        self.assertEqual(sorted(statuses),[202,429]);self.assertEqual(self.sms.call_count,1)
    def test_concurrent_verification_has_one_success(self):
        self.approve();data=self.request_code();code=self.code()
        with ThreadPoolExecutor(2) as pool:statuses=list(pool.map(lambda _:self.verify_code(data,code).status_code,range(2)))
        self.assertEqual(sorted(statuses),[200,403])
        with self.Session() as db:self.assertEqual(db.query(sec.Audit).filter(sec.Audit.action=='recovery_bootstrap_phone_verified').count(),1)
    def test_reset_codes_cannot_use_bootstrap_challenge(self):
        self.approve();data=self.request_code()
        with patch.dict(os.environ,{'PASSWORD_RESET_ENABLED':'true'}):
            r=self.client.post('/auth/password-reset/verify',json={**{k:data[k] for k in ['challenge_id','browser_token']},'code':self.code()})
        self.assertEqual(r.status_code,400)
    def test_direct_phone_and_preverification_password_changes_revoke(self):
        self.approve();data=self.request_code()
        with self.Session() as db:
            db.execute(text("UPDATE users SET phone='0700000099' WHERE id=1"));db.commit()
            self.assertIsNotNone(db.get(bootstrap.BootstrapEnrollment,1).revoked_at)
        self.assertEqual(self.verify_code(data).status_code,401) # old JWT revoked
    def test_password_change_before_proof_revokes_approval(self):
        self.approve()
        with self.Session() as db:
            db.get(User,1).password_hash=auth.get_password_hash('Synthetic newly changed password');db.commit()
            self.assertIsNotNone(db.get(bootstrap.BootstrapEnrollment,1).revoked_at)
    def test_mature_proof_supports_reset_without_reenabling_bootstrap(self):
        self.verified()
        with self.Session() as db:
            row=db.get(bootstrap.BootstrapEnrollment,1);row.verified_at-=timedelta(hours=25);row.eligible_after-=timedelta(hours=25);db.commit()
            self.assertTrue(reset.eligible(db,db.get(User,1)))
            # Clear only synthetic test rate reservations so we can test the next phase immediately.
            db.query(sec.Bucket).delete();db.commit()
        with patch.dict(os.environ,{'PASSWORD_RESET_ENABLED':'true','RECOVERY_BOOTSTRAP_ENABLED':'false'}):
            r=self.client.post('/auth/password-reset/request',json={'phone':'0722760992'});self.assertEqual(r.status_code,202)
            data=r.json();v=self.client.post('/auth/password-reset/verify',json={**{k:data[k] for k in ['challenge_id','browser_token']},'code':self.code()});self.assertEqual(v.status_code,200,v.text)
            done=self.client.post('/auth/password-reset/complete',json={**{k:data[k] for k in ['challenge_id','browser_token']},'reset_token':v.json()['reset_token'],'new_password':'Synthetic fresh recovery passphrase!'})
            self.assertEqual(done.status_code,200,done.text)
        with self.Session() as db:self.assertTrue(reset.eligible(db,db.get(User,1)))
    def test_migration_rerun_preserves_existing_records_and_independent_constraint(self):
        with self.Session() as db:
            before=db.execute(text('SELECT id,password_hash,phone,role,is_active FROM users ORDER BY id')).all()
            db.execute(text(Path('migrations/011_recovery_bootstrap.sql').read_text()));db.commit()
            self.assertEqual(before,db.execute(text('SELECT id,password_hash,phone,role,is_active FROM users ORDER BY id')).all())
            with self.assertRaises(Exception):reset.enroll(db,db.get(User,1),db.get(User,1),'Synthetic self review')
    def test_database_enforces_code_expiry_and_cooling(self):
        from sqlalchemy.exc import IntegrityError
        self.approve();self.request_code()
        with self.Session() as db:
            row=db.get(bootstrap.BootstrapEnrollment,1);row.expires_at=None
            with self.assertRaises(IntegrityError):db.commit()
            db.rollback()
            row=db.get(bootstrap.BootstrapEnrollment,1);row.verified_at=sec.now();row.eligible_after=None
            with self.assertRaises(IntegrityError):db.commit()
            db.rollback()
            row=db.get(bootstrap.BootstrapEnrollment,1);row.verified_at=sec.now();row.eligible_after=row.verified_at+timedelta(hours=23)
            with self.assertRaises(IntegrityError):db.commit()
            db.rollback()
    def test_existing_runner_applies_locally_and_preserves_accounts(self):
        import psycopg
        import sys
        from scripts import migrate_recovery_bootstrap as runner
        raw=self.engine.url.set(drivername='postgresql').render_as_string(hide_password=False)
        connect=psycopg.connect
        def scoped(*args,**kwargs):return connect(*args,options='-c search_path='+self.schema+',public',**kwargs)
        with self.Session() as db:before=db.execute(text('SELECT id,password_hash,phone,role,is_active FROM users ORDER BY id')).all()
        with patch.dict(os.environ,{'RECOVERY_BOOTSTRAP_MIGRATION_URL':raw}),patch.object(sys,'argv',['runner','--apply']),patch.object(runner.psycopg,'connect',side_effect=scoped):runner.main()
        with self.Session() as db:self.assertEqual(before,db.execute(text('SELECT id,password_hash,phone,role,is_active FROM users ORDER BY id')).all())
    def production_markers(self):
        return {'APP_ENV':'production','RENDER':'true','RENDER_SERVICE_ID':bootstrap.PRODUCTION_SERVICE_ID,
                'RENDER_SERVICE_NAME':'smithsons-logistics','IS_PULL_REQUEST':'false','RENDER_GIT_COMMIT':'a'*40,
                'DATABASE_URL':self.engine.url.render_as_string(hide_password=False)}
    def test_owner_id_restriction_before_any_approval(self):
        from fastapi import HTTPException
        with self.Session() as db:
            with self.assertRaises(HTTPException) as failure:bootstrap.approve(db,db.get(User,2),'Synthetic operator confirmation')
            self.assertEqual(failure.exception.status_code,403)
            self.assertEqual(db.query(bootstrap.BootstrapEnrollment).count(),0)
        self.sms.assert_not_called()
    def test_registered_owner_phone_must_match(self):
        from fastapi import HTTPException
        with self.Session() as db:
            db.get(User,1).phone='0700000099';db.commit()
            with self.assertRaises(HTTPException) as failure:bootstrap.approve(db,db.get(User,1),'Synthetic operator confirmation')
            self.assertEqual(failure.exception.status_code,403)
            self.assertEqual(db.query(bootstrap.BootstrapEnrollment).count(),0)
    def test_normalized_owner_phone_formats(self):
        for number in ['0722760992','254722760992','+254722760992']:
            self.assertTrue(bootstrap.owner_matches(type('Owner',(),{'id':1,'role':'admin','is_active':True,'phone':number})()))
    def test_revoked_independent_enrollment_blocks_initial_approval(self):
        from fastapi import HTTPException
        with self.Session() as db:
            reset.enroll(db,db.get(User,1),db.get(User,2),'Synthetic past independent enrollment');db.commit()
            db.get(reset.RecoveryPhone,1).revoked_at=sec.now();db.commit()
            with self.assertRaises(HTTPException) as failure:bootstrap.approve(db,db.get(User,1),'Synthetic later owner approval')
            self.assertEqual(failure.exception.status_code,409)
    def test_completed_enrollment_audit_history_blocks_even_without_marker(self):
        from fastapi import HTTPException
        with self.Session() as db:
            sec.audit(db,1,'recovery_phone_enrolled','user',1,{'synthetic':True});db.commit()
            with self.assertRaises(HTTPException) as failure:bootstrap.approve(db,db.get(User,1),'Synthetic later owner approval')
            self.assertEqual(failure.exception.status_code,409)
    def test_expired_revoked_bootstrap_cannot_be_reapproved(self):
        from fastapi import HTTPException
        self.approve()
        with self.Session() as db:
            row=db.get(bootstrap.BootstrapEnrollment,1);row.approved_at-=timedelta(days=3);row.approval_expires_at-=timedelta(days=3);row.revoked_at=sec.now();db.commit()
            with self.assertRaises(HTTPException) as failure:bootstrap.approve(db,db.get(User,1),'Synthetic later owner approval')
            self.assertEqual(failure.exception.status_code,409)
    def test_concurrent_owner_approvals_create_one_row_and_audit(self):
        from fastapi import HTTPException
        def attempt(_):
            with self.Session() as db:
                try:bootstrap.approve(db,db.get(User,1),'Synthetic concurrent owner approval');db.commit();return 201
                except HTTPException as exc:db.rollback();return exc.status_code
        with ThreadPoolExecutor(2) as pool:statuses=list(pool.map(attempt,range(2)))
        self.assertEqual(sorted(statuses),[201,409])
        with self.Session() as db:
            self.assertEqual(db.query(bootstrap.BootstrapEnrollment).count(),1)
            self.assertEqual(db.query(sec.Audit).filter(sec.Audit.action=='recovery_bootstrap_approved').count(),1)
    def test_previous_generic_approval_cannot_claim_sole_owner_verification(self):
        from fastapi import HTTPException
        with self.Session() as db:
            user=db.get(User,1);stamp=sec.now()
            db.add(bootstrap.BootstrapEnrollment(id=1,user_id=1,phone_digest=bootstrap.phone_digest(user),account_digest=sec.account_digest(user),approval_reference='Synthetic legacy generic approval',approved_at=stamp,approval_expires_at=stamp+timedelta(hours=48),attempts=0))
            sec.audit(db,None,'recovery_bootstrap_approved','user',1,{'method':'deployment_owner_approval'});db.commit()
        self.assertEqual(self.client.get(self.base+'/status',headers=self.pilot_headers).json(),{'available':False})
        self.assertEqual(self.client.post(self.base+'/request',headers=self.pilot_headers).status_code,403)
        self.sms.assert_not_called()
    def test_later_independent_enrollment_blocks_pending_bootstrap(self):
        self.approve()
        with self.Session() as db:
            reset.enroll(db,db.get(User,2),db.get(User,1),'Synthetic completed other enrollment');db.commit()
        self.assertEqual(self.client.post(self.base+'/request',headers=self.pilot_headers).status_code,403)
        self.sms.assert_not_called()
    def test_deployment_context_checks_explicit_owner_authorization_and_target(self):
        from fastapi import HTTPException
        with self.Session() as db,patch.dict(os.environ,self.production_markers()):
            with self.assertRaises(HTTPException):bootstrap.deployment_access(db)
            access=bootstrap.deployment_access(db,True)
            self.assertEqual(access['method'],'authorized_render_shell')
            for key,value in [('RENDER','false'),('RENDER_SERVICE_ID','srv-unused'),('RENDER_SERVICE_NAME','smithsons-logistics-1'),('IS_PULL_REQUEST','true'),('RENDER_GIT_COMMIT',''),('DATABASE_URL','postgresql://synthetic:synthetic@127.0.0.1:1/wrong_test')]:
                with self.subTest(key=key),patch.dict(os.environ,{key:value}):
                    with self.assertRaises(HTTPException):bootstrap.deployment_access(db,True)
    def test_local_testing_provenance_never_authorizes_production(self):
        self.approve()
        with self.Session() as db,patch.dict(os.environ,self.production_markers()):
            self.assertFalse(bootstrap.pending_matches(db,db.get(bootstrap.BootstrapEnrollment,1),db.get(User,1)))
    def test_approval_audit_records_only_completed_deployment_control(self):
        with self.Session() as db,patch.dict(os.environ,self.production_markers()):
            bootstrap.approve(db,db.get(User,1),'Synthetic authorized Render owner operation',owner_access_confirmed=True);db.commit()
            event=db.query(sec.Audit).filter(sec.Audit.action=='recovery_bootstrap_approved').one()
            self.assertIsNone(event.actor_id);self.assertIsNotNone(event.created_at)
            self.assertEqual(event.details['bootstrap_kind'],'sole_owner_initial')
            self.assertEqual(event.details['verification_steps_completed'],['authorized_render_shell'])
            self.assertEqual(event.details['verification_steps_pending'],['recent_admin_authentication','registered_phone_sms_otp'])
            self.assertEqual(event.details['deployment_access']['service_id'],bootstrap.PRODUCTION_SERVICE_ID)
            self.assertIsNone(db.get(bootstrap.BootstrapEnrollment,1).verified_at)
            self.assertIsNone(db.get(bootstrap.BootstrapEnrollment,1).eligible_after)
        self.sms.assert_not_called()
    def test_verification_audit_records_actual_steps_and_cooling_timestamps(self):
        self.verified()
        with self.Session() as db:
            row=db.get(bootstrap.BootstrapEnrollment,1)
            event=db.query(sec.Audit).filter(sec.Audit.action=='recovery_bootstrap_phone_verified').one()
            self.assertEqual(event.details['bootstrap_kind'],'sole_owner_initial')
            self.assertEqual(event.details['verification_steps_completed'],['local_test_operator','recent_admin_authentication','registered_phone_sms_otp'])
            self.assertEqual(event.details['verified_at'],row.verified_at.isoformat())
            self.assertEqual(event.details['eligible_after'],row.eligible_after.isoformat())
            self.assertEqual(row.eligible_after-row.verified_at,timedelta(hours=24))
    def test_approval_and_verification_preserve_existing_users_sessions_and_business_data(self):
        from models import Order,Trip,Vehicle,Expense,FuelExpense
        with self.Session() as db:
            before=db.execute(text('SELECT id,password_hash,phone,role,is_active,auth_revoked_before FROM users ORDER BY id')).all()
            stamp=sec.now();db.add(sec.TrustedSession(id='synthetic-existing-trusted-session',user_id=1,credential_digest=sec.digest('synthetic-existing-credential'),account_digest=sec.account_digest(db.get(User,1)),created_at=stamp,verified_at=stamp,expires_at=stamp+timedelta(days=10)));db.commit()
            counts=[db.query(t).count() for t in [Order,Trip,Vehicle,Expense,FuelExpense]]
        self.verified()
        with self.Session() as db:
            self.assertEqual(before,db.execute(text('SELECT id,password_hash,phone,role,is_active,auth_revoked_before FROM users ORDER BY id')).all())
            self.assertEqual(counts,[db.query(t).count() for t in [Order,Trip,Vehicle,Expense,FuelExpense]])
            self.assertIsNone(db.get(sec.TrustedSession,'synthetic-existing-trusted-session').revoked_at)
            self.assertEqual(db.query(sec.Audit).filter(sec.Audit.action=='authentication_revoked').count(),0)
    def test_cli_rejects_other_user_before_database_access(self):
        import sys
        from scripts import approve_recovery_bootstrap as cli
        with patch.dict(os.environ,{'RECOVERY_ENROLLMENT_URL':self.engine.url.render_as_string(hide_password=False)}),patch.object(sys,'argv',['cli','--apply','--user-id','2','--reference','Synthetic request']),patch.object(cli,'create_engine') as engine:
            with self.assertRaises(SystemExit):cli.main()
            engine.assert_not_called()
    def test_cli_requires_production_access_before_approval(self):
        import sys
        from fastapi import HTTPException
        from scripts import approve_recovery_bootstrap as cli
        with patch.dict(os.environ,self.production_markers()),patch.dict(os.environ,{'RECOVERY_ENROLLMENT_URL':self.engine.url.render_as_string(hide_password=False)}),patch.object(sys,'argv',['cli','--apply','--user-id','1','--reference','Synthetic owner approval']),patch.object(cli,'create_engine',return_value=self.engine):
            with self.assertRaises(HTTPException):cli.main()
        with self.Session() as db:self.assertEqual(db.query(bootstrap.BootstrapEnrollment).count(),0)
    def test_cli_confirmed_production_operation_records_only_authorization(self):
        import sys
        from scripts import approve_recovery_bootstrap as cli
        with patch.dict(os.environ,self.production_markers()),patch.dict(os.environ,{'RECOVERY_ENROLLMENT_URL':self.engine.url.render_as_string(hide_password=False)}),patch.object(sys,'argv',['cli','--apply','--confirm-production-owner-access','--user-id','1','--reference','Synthetic owner approval']),patch.object(cli,'create_engine',return_value=self.engine):cli.main()
        with self.Session() as db:
            row=db.get(bootstrap.BootstrapEnrollment,1);self.assertEqual(row.user_id,1);self.assertIsNone(row.verified_at)
        self.sms.assert_not_called()
    def test_secret_free_audit_and_no_login_enrollment(self):
        self.approve();data=self.request_code();code=self.code();self.assertEqual(self.verify_code(data).status_code,200)
        with self.Session() as db:
            import json
            output=json.dumps([a.details for a in db.query(sec.Audit).all()])
            self.assertNotIn(code,output);self.assertNotIn(data['browser_token'],output)
            self.assertEqual(db.query(sec.Audit).filter(sec.Audit.action=='otp_verified').count(),0)

for name in dir(fixture.AdminSecurityTests):
    if name.startswith('test_') and name not in BootstrapTests.__dict__:setattr(BootstrapTests,name,None)

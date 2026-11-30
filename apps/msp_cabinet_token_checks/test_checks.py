import base64
import ast
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
import sys
from unittest.mock import patch
tempfile.tempdir = str(Path.home()/'.hermes/cache/scratch')
def no_network(event, args):
    if event in ('socket.connect','socket.bind','socket.getaddrinfo'):
        raise AssertionError('Offline tests forbid network')
sys.addaudithook(no_network)

from token_checks import probe, CABINETS, RULE

NOW = datetime(2026, 11, 30, 6, tzinfo=timezone.utc)
def jwt(exp):
    return 'fixture.' + base64.urlsafe_b64encode(json.dumps({'exp':exp}).encode()).decode().rstrip('=') + '.fixture'

class ProbeTests(unittest.TestCase):
    def test_wb_live_acceptance_and_local_expiry_are_separate(self):
        calls=[]
        def send(market, cred):
            calls.append(market)
            return 200, {'Status':'OK'}
        result=probe('wb_dmitrieva', {'token':jwt(1800000000)}, NOW, send)
        self.assertEqual(result['auth'], 'ACCEPTED')
        self.assertEqual(result['expires_at'], '2027-01-15T08:00:00+00:00')
        self.assertEqual(result['expiry_source'], 'wb_jwt_exp_unverified_signature')
        self.assertEqual(calls, ['wb'])
        self.assertNotIn('fixture', json.dumps(result))

    def test_ozon_roles_is_a_read_with_explicit_expiry(self):
        r=probe('ozon_laser_master', {'api_key':'fixture-secret','client_id':'17'}, NOW, lambda *_:(200,{'roles':[], 'expires_at':'2027-01-15T08:00:00Z'}))
        self.assertEqual(r['auth'],'ACCEPTED')
        self.assertEqual(r['expires_at'],'2027-01-15T08:00:00+00:00')

    def test_failures_never_echo_key_or_claim_expiry_cause(self):
        for code in (401,403,429,500):
            r=probe(CABINETS[0], {'token':jwt(1800000000)},NOW,lambda *_:(code,{'error':'fixture-secret'}))
            self.assertNotEqual(r['auth'],'ACCEPTED')
            self.assertNotIn('fixture',json.dumps(r))
            self.assertEqual(r['code'],'HTTP_'+str(code))

    def test_unknown_ozon_expiry_is_not_infinite(self):
        r=probe('ozon_laser_master',{'api_key':'key','client_id':'17'}, NOW,lambda *_:(200,{'roles':[]}))
        self.assertIsNone(r['expires_at'])

    def test_bad_json_and_exceptions_do_not_become_green(self):
        def fail(*_):raise RuntimeError('fixture-secret')
        for send in (fail,lambda *_:(200,{'error':'fixture-secret'})):
            r=probe(CABINETS[0],{'token':'key'},NOW,send)
            self.assertEqual(r['auth'],'UNKNOWN')
            self.assertNotIn('fixture',json.dumps(r))

    def test_render_six_scoped_cabinets_with_expiry(self):
        from token_checks import render
        rows=[probe(c,{'token':jwt(1800000000),'api_key':'key','client_id':'17'},NOW,lambda m,_:(200,{'Status':'OK'} if m=='wb' else {'roles':[], 'expires_at':'2027-01-15T08:00:00Z'})) for c in CABINETS]
        doc={'rule':RULE,'day':NOW.date().isoformat(),'checked_at':NOW.isoformat(),'items':rows}
        text=render(doc,NOW)
        self.assertEqual(text.count('✅'),6)
        self.assertIn('15.01.2027',text)
        self.assertIn('09:00 МСК',text)
        self.assertNotIn('fixture',text)

class RuntimeTests(unittest.TestCase):
    def test_service_uses_native_identity_and_retains_sandbox(self):
        text=(Path(__file__).parent/'service').read_text()
        self.assertIn('User=hermes\n',text)
        self.assertNotIn('/usr/bin/setpriv',text)
        self.assertIn('ExecStart=!/usr/bin/python3 -I -B /usr/local/lib/msp-cabinet-token-checks/runtime.py collect',text)
        self.assertIn('ExecStartPost=!/usr/bin/python3 -I -B /usr/local/lib/msp-cabinet-token-checks/runtime.py settle',text)
        self.assertIn('NoNewPrivileges=true',text)
        self.assertIn('ProtectSystem=strict',text)
        self.assertIn('ProtectHome=read-only',text)

    def test_identity_probe_rejects_wrong_role_before_writing(self):
        import identity_probe
        with patch.object(identity_probe.os,'geteuid',return_value=1001):
            with self.assertRaises(PermissionError):identity_probe.evidence('root')

    def test_native_repair_refuses_nonroot(self):
        import native_user_upgrade as repair
        with patch.object(repair.os,'geteuid',return_value=1001):
            with self.assertRaises(PermissionError):repair.main()

    def test_native_probe_error_publishes_only_safe_identity_fields(self):
        import native_user_upgrade as repair,subprocess
        logs=b'{"status":"IDENTITY_CHECK_FAILED","reason":"UID_MISMATCH","euid":0,"egid":0,"secret":"fixture-secret"}\n'
        with tempfile.TemporaryDirectory() as directory,patch.object(repair,'STATE',Path(directory)):
            with patch.object(repair.subprocess,'run',side_effect=[subprocess.CompletedProcess([],1,b'',b'fixture-secret'),subprocess.CompletedProcess([],0,logs,b'')]):
                with self.assertRaises(RuntimeError):repair.run(['/usr/bin/false'],'IDENTITY_PROBE')
            path=Path(directory)/'native-user-errors.json'
            self.assertTrue(path.exists())
            self.assertNotIn('fixture-secret',path.read_text())
            self.assertEqual(json.loads(path.read_text())['identity_errors'][0]['reason'],'UID_MISMATCH')

    def native_repair_fixture(self, fail_probe=False):
        import native_user_upgrade as repair
        from runtime import fingerprint
        import contextlib
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);state=root/'state';lib=root/'lib';user=root/'user';here=root/'snapshot';units=root/'units'
            for p in (state,lib,user,here,units,state/'private',state/'public'):p.mkdir()
            old=b'original fixture unit';unit=units/'tokens.service';unit.write_bytes(old)
            candidate=b'candidate fixture unit';(here/'candidate.service').write_bytes(candidate)
            for n in ('native_user_upgrade.py','identity_probe.py','identity.service'):(here/n).write_bytes(b'fixture')
            (here/'MANIFEST.json').write_text(json.dumps({n:repair.sha((here/n).read_bytes()) for n in repair.FILES}))
            manifest={}
            for n in ('runtime.py','token_checks.py','transport.json','observer.json'):
                (lib/n).write_bytes(b'fixture');manifest[n]=repair.sha(b'fixture')
            (state/'installation.json').write_text(json.dumps({'manifest':manifest,'status':'WAITING'}))
            day=datetime.now().astimezone().date().isoformat()
            from runtime import MSK
            now=datetime.now(MSK);day=now.date().isoformat()
            doc={'day':day,'checked_at':now.isoformat(),'rule':RULE,'items':[]}
            (state/'public'/(day+'.json')).write_text(json.dumps(doc))
            (state/'private'/(day+'.json')).write_text(json.dumps({'day':day,'stage':'COMPLETE'}))
            ledger=user/(day+'.json');ledger.write_text(json.dumps({'status':'SENT','content_readback':True,'signature':fingerprint(doc),'message_id':1230}))
            before=ledger.read_bytes();calls=[]
            def run(argv,label):
                calls.append(label)
                if label=='IDENTITY_PROBE':
                    self.assertEqual(unit.read_bytes(),old)
                    if fail_probe:raise RuntimeError('IDENTITY_PROBE_EXIT_1')
                if label=='VERIFY_TIMER_ENABLED':return 'enabled'
                if label=='VERIFY_TIMER_ACTIVE':return 'active'
                return ''
            def show(_):return {'ActiveState':'inactive','Result':'success','ExecMainStatus':'0','InvocationID':'fixture'}
            mapping=dict(HERE=here,STATE=state,LIB=lib,USER=user,UNIT=unit,PROBE_UNIT=units/'probe.service',BACKUP=state/'backup',RECEIPT=state/'receipt.json',OLD_UNIT=repair.sha(old))
            with contextlib.ExitStack() as stack:
                for n,v in mapping.items():stack.enter_context(patch.object(repair,n,v))
                stack.enter_context(patch.object(repair.os,'geteuid',return_value=0))
                stack.enter_context(patch.object(repair,'raw',side_effect=lambda p,uid=0:Path(p).read_bytes()))
                stack.enter_context(patch.object(repair,'show',side_effect=show))
                stack.enter_context(patch.object(repair,'run',side_effect=run))
                stack.enter_context(patch.object(repair,'identities',return_value={'fixture':True}))
                stack.enter_context(patch.object(sys,'path',list(sys.path)))
                if fail_probe:
                    with self.assertRaises(RuntimeError):repair.main()
                    self.assertEqual(unit.read_bytes(),old)
                    self.assertNotIn('CACHED_NATIVE_PIPELINE',calls)
                else:
                    with patch('builtins.print'):repair.main()
                    self.assertEqual(unit.read_bytes(),candidate)
                    self.assertIn('CACHED_NATIVE_PIPELINE',calls)
                    self.assertEqual(json.loads((state/'receipt.json').read_text())['status'],'NATIVE_USER_PIPELINE_VERIFIED_NO_REPLAY')
            self.assertEqual(ledger.read_bytes(),before)

    def test_native_repair_transaction_preserves_sent_ledger(self):self.native_repair_fixture()

    def test_native_probe_failure_never_changes_production_unit(self):self.native_repair_fixture(fail_probe=True)

    def test_installer_supplies_required_task_status(self):
        import install
        tree=ast.parse(Path(install.__file__).read_text())
        commands=[]
        for node in ast.walk(tree):
            if isinstance(node,ast.List):
                literals=[x.value for x in node.elts if isinstance(x,ast.Constant) and isinstance(x.value,str)]
                if '/home/hermes/workspace/task-visibility/task.py' in literals:commands.append(literals)
        self.assertEqual(len(commands),1)
        self.assertIn('--status',commands[0])

    def test_child_failure_retains_safe_stage_without_output(self):
        import install
        import subprocess
        result=subprocess.CompletedProcess(['/usr/bin/false'],2,b'fixture-secret',b'fixture-secret')
        with patch.object(install.subprocess,'run',return_value=result):
            with self.assertRaises(install.ChildFailure) as caught:
                install.run(['/usr/bin/false'],stage='REGISTER_TASK')
        self.assertEqual(caught.exception.stage,'REGISTER_TASK')
        self.assertEqual(caught.exception.returncode,2)
        self.assertNotIn('fixture-secret',str(caught.exception))

    def test_unit_syntax_failure_is_not_mislabeled_as_delivery(self):
        import install,subprocess
        result=subprocess.CompletedProcess([],1,b'',b'')
        with patch.object(install.subprocess,'run',return_value=result):
            with self.assertRaises(install.ChildFailure) as caught:
                install.run(['/usr/bin/systemd-analyze','verify','example.service'])
        self.assertEqual(caught.exception.stage,'UNIT_SYNTAX')

    def test_report_preserves_actual_server_error_code(self):
        from runtime import collect
        from token_checks import render
        with tempfile.TemporaryDirectory() as directory:
            doc=collect(Path(directory),lambda:{c:{'token':'key','api_key':'key','client_id':'17'} for c in CABINETS},NOW,lambda *_:(503,None))
            self.assertEqual(render(doc,NOW).count('HTTP503'),6)
    def test_interrupted_collection_never_replays_a_provider_call(self):
        from runtime import collect, atomic
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            rows=[dict(cabinet=c,auth='NOT_CHECKED',code='INTERRUPTED',expires_at=None,expiry_source=None,http_status=None,checked_at=NOW.isoformat()) for c in CABINETS]
            atomic(root/'private/2026-11-30.json',dict(rule=RULE,day='2026-11-30',checked_at=NOW.isoformat(),stage='STARTED',items=rows,in_flight_cabinet=CABINETS[0]))
            result=collect(root,lambda:self.fail('No key reread'),NOW,lambda *_:self.fail('No replay'))
            self.assertTrue(all(r['code']=='INTERRUPTED' for r in result['items']))

    def test_invalid_credentials_make_no_http_requests(self):
        for cred in ({},{'token':'a\nb'},{'api_key':'x','client_id':'not-id'}):
            for c in CABINETS:
                self.assertEqual(probe(c,cred,NOW,lambda *_:self.fail('No invalid request'))['auth'],'NOT_CHECKED')

    def test_collector_cli_refuses_nonroot_before_secret_read(self):
        import runtime
        with patch.object(runtime.os,'geteuid',return_value=1001),patch.object(runtime.sys,'argv',['runtime.py','collect']),patch.object(runtime,'trusted',side_effect=AssertionError('No secret read')):
            with self.assertRaises(PermissionError):runtime.main()

    def test_installer_refuses_nonroot_before_any_change(self):
        import install
        with patch.object(install.os,'geteuid',return_value=1001):
            with self.assertRaises(PermissionError):install.main()

    def test_installer_preserves_existing_or_partial_state(self):
        from install import refuse_existing
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/'existing';p.write_text('preserve')
            with self.assertRaises(ValueError):refuse_existing((p,))
            self.assertEqual(p.read_text(),'preserve')

    def test_missing_or_invalid_expiry_is_never_invented(self):
        from token_checks import wb_expiry,oz_expiry
        for val in (True,-1,0,10**100):self.assertIsNone(wb_expiry(jwt(val)))
        for val in (None,'','2027-01-01','unlimited',0):self.assertIsNone(oz_expiry(val))

    def test_http_200_without_expected_schema_is_not_success(self):
        for c in CABINETS:
            row=probe(c,{'token':'x','api_key':'x','client_id':'17'},NOW,lambda *_:(200,'<html>login</html>'))
            self.assertEqual(row['auth'],'UNKNOWN')

    def test_near_expiry_and_unknown_expiry_warn_without_false_rejection(self):
        from runtime import collect
        from token_checks import render
        from datetime import timedelta
        creds={c:{'token':jwt(int((NOW+timedelta(days=2)).timestamp())),'api_key':'key','client_id':'17'} for c in CABINETS}
        with tempfile.TemporaryDirectory() as directory:
            doc=collect(Path(directory),lambda:creds,NOW,lambda m,_:(200,{'Status':'OK'} if m=='wb' else {'roles':[]}))
            text=render(doc,NOW)
            self.assertEqual(text.count('⚠️'),6)
            self.assertIn('осталось 2 дн.',text)
            self.assertIn('срок не установлен',text)

    def test_collector_does_not_return_raw_response_fields(self):
        r=probe('ozon_dmitrieva',{'api_key':'fixture-secret','client_id':'17'},NOW,lambda *_:(200,{'roles':[{'name':'fixture-secret','methods':['fixture-secret']}], 'expires_at':None,'unexpected':'fixture-secret'}))
        self.assertNotIn('fixture-secret',json.dumps(r))

    def test_redirect_and_unknown_endpoints_are_blocked(self):
        from runtime import NoRedirect,request
        with self.assertRaises(ValueError):NoRedirect().redirect_request(None,None,302,None,None,'https://example.org')
        with self.assertRaises(ValueError):request('other',{'token':'x'})

    def test_stale_report_and_wrong_cabinet_are_rejected(self):
        from runtime import collect
        from token_checks import render
        from datetime import timedelta
        with tempfile.TemporaryDirectory() as directory:
            doc=collect(Path(directory),lambda:{},NOW,lambda *_:None)
            with self.assertRaises(ValueError):render(doc,NOW+timedelta(days=1))
            doc['items'][-1]['cabinet']=CABINETS[0]
            with self.assertRaises(ValueError):render(doc,NOW)

    def test_delivery_claim_readback_and_daily_dedup(self):
        from runtime import collect, deliver, CHAT, THREAD
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            doc=collect(root,lambda:{},NOW,lambda *_:self.fail('No call without credentials'))
            calls=[]
            def api(method,payload):
                calls.append(method)
                ledger=json.loads((root/'delivery/2026-11-30.json').read_text())
                self.assertIn(ledger['status'],('SENDING','ACCEPTED'))
                return {'message_id':32,'chat':{'id':CHAT},'message_thread_id':THREAD,'text':payload['text']}
            self.assertEqual(deliver(root/'delivery',doc,NOW,api),'SENT')
            self.assertEqual(deliver(root/'delivery',doc,NOW,api),'SENT')
            self.assertEqual(calls,['sendMessage','editMessageText'])

    def test_uncertain_telegram_send_is_never_repeated(self):
        from runtime import collect, deliver
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);doc=collect(root,lambda:{},NOW,lambda *_:None);calls=[]
            def api(*_):calls.append(1);raise TimeoutError('fixture-secret')
            self.assertEqual(deliver(root/'delivery',doc,NOW,api),'UNCERTAIN')
            self.assertEqual(deliver(root/'delivery',doc,NOW,api),'UNCERTAIN')
            self.assertEqual(calls,[1])
            self.assertNotIn('fixture-secret',(root/'delivery/2026-11-30.json').read_text())

    def test_collect_persists_before_transport_and_replay_makes_no_calls(self):
        from runtime import collect
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);calls=[]
            credentials={c:{'token':jwt(1800000000),'api_key':'fixture-secret','client_id':'17'} for c in CABINETS}
            def send(m,c):
                self.assertTrue((root/'private/2026-11-30.json').exists());calls.append(m)
                return 200,{'Status':'OK'} if m=='wb' else {'roles':[],'expires_at':'2027-01-15T08:00:00Z'}
            first=collect(root,lambda:credentials,NOW,send)
            second=collect(root,lambda:credentials,NOW,send)
            self.assertEqual(first,second);self.assertEqual(len(calls),6)
            self.assertNotIn('fixture-secret',json.dumps(first))
            self.assertEqual(len(first['items']),6)

if __name__=='__main__':unittest.main()

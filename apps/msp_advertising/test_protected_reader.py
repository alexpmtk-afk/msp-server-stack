"""Hermetic protected-reader contracts. All provider responses are synthetic."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from test_diagnostics import load as sdk_load, flat

ROOT=Path(__file__).parent

def load(name):
    p=ROOT/(name+'.py')
    if not p.exists():return None
    spec=importlib.util.spec_from_file_location('test_'+name,p)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m

def request(op='diagnose'):
    return dict(op=op,day='2026-12-05',cabinet='wb_laser_master',campaign_id=21,start='2026-12-04',end='2026-12-04')

class Protected(unittest.TestCase):
    def setUp(self):
        self.m=load('protected_reader')
        self.assertIsNotNone(self.m,'Protected, independently authorized read broker is missing')
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.clock_value=datetime.fromisoformat('2026-12-05T12:00:00+03:00')
        self.calls=[];self.tokens=[];self.sdk=sdk_load()
        base=self.sdk.HTTPSReadTransport
        outer=self
        class Transport(base):
            def __call__(s,plan):
                s.budget_claim(plan);s.token_provider(plan['cabinet']);outer.calls.append(plan['operation'])
                return outer.response(plan)
        self.sdk.HTTPSReadTransport=Transport
        self.broker=self.m.Broker(Path(self.temp.name),self.sdk,self.token,clock=lambda:self.clock_value,sleep=self.sleep,release='test-release')
    def token(self,cabinet):self.tokens.append(cabinet);return 'SYNTHETIC_OFFLINE_ONLY'
    def sleep(self,seconds):self.clock_value+=timedelta(seconds=seconds)
    def response(self,plan):
        if plan['operation']=='campaign':return {'adverts':[dict(advertId=21,status=9,currency='RUB',settings=dict(paymentType='cpc',placements=['search']),nms=[dict(nmId=123)])],'next':''}
        if plan['operation']=='statistics':return {'rows':[flat()]}
        if plan['operation']=='clusters':return {'items':[dict(advertId=21,nmId=123,dailyStats=[])]}
        if plan['operation']=='costs':return [dict(advertId=21,updSum=100),dict(advertId=999,updSum=200)]
        raise AssertionError('Forbidden provider route')
    def test_denies_wrong_peer_before_any_read(self):
        for uid in (0,1002):
            with self.assertRaises(PermissionError):self.broker.handle({'op':'health'},peer_uid=uid)
        self.assertEqual(self.tokens,[]);self.assertEqual(self.calls,[])
    def test_exact_schema_blocks_mutations_paths_urls_booleans_and_future(self):
        cases=[dict(request(),op=op) for op in ('pause','resume','budget','exec','delete','readfile')]
        cases += [dict(request(),url='https://invalid'),dict(request(),path='/etc/shadow'),dict(request(),campaign_id=True),dict(request(),cabinet='oz_laser'),dict(request(),end='2026-12-05'),dict(request(),day='2026-12-04'),dict(request(),start='2026-10-01')]
        for r in cases:
            with self.subTest(r=r),self.assertRaises((ValueError,PermissionError)):self.broker.handle(r,peer_uid=1001)
        self.assertEqual(self.tokens,[]);self.assertEqual(self.calls,[])
    def test_health_is_local_no_credentials_no_provider(self):
        self.assertEqual(self.broker.handle({'op':'health'},peer_uid=1001)['status'],'READY')
        self.assertEqual(self.tokens,[]);self.assertEqual(self.calls,[])
    def test_completed_scope_is_cached_across_instances_without_replay(self):
        result=self.broker.handle(request(),peer_uid=1001)
        self.assertEqual(self.calls,['campaign','statistics','clusters','costs'])
        self.assertEqual(result['analysis']['cost_history']['rows'],[dict(advertId=21,updSum=100)])
        self.assertFalse(result['analysis']['cost_history']['reconciled_with_statistics'])
        second=self.m.Broker(Path(self.temp.name),self.sdk,self.token,clock=lambda:self.clock_value,sleep=self.sleep,release='test-release')
        cached=second.handle(request(),peer_uid=1001)
        self.assertTrue(cached['reused']);self.assertEqual(len(self.calls),4)
        self.assertEqual(cached['observed_at'],result['observed_at'])
        self.assertEqual(len(list(Path(self.temp.name).glob('cases/*/evidence-*.json'))),4)
    def test_failed_or_uncertain_case_never_reenters_sender(self):
        self.response=lambda p:(_ for _ in ()).throw(TimeoutError('SYNTHETIC_PRIVATE_DETAIL'))
        result=self.broker.handle(request(),peer_uid=1001)
        self.assertEqual(result['status'],'STOPPED_NO_REPLAY')
        again=self.broker.handle(request(),peer_uid=1001)
        self.assertTrue(again['reused']);self.assertEqual(len(self.calls),1)
        self.assertNotIn('SYNTHETIC_PRIVATE_DETAIL',json.dumps(result))
    def test_429_persists_retry_after_without_automatic_retry(self):
        self.response=lambda p:(_ for _ in ()).throw(self.sdk.ReadFailure(429,180))
        result=self.broker.handle(request(),peer_uid=1001)
        self.assertEqual(result['http_status'],429)
        quota=json.loads((Path(self.temp.name)/'quota.json').read_text())
        self.assertGreaterEqual(quota['next_by_cabinet']['wb_laser_master'],self.clock_value.timestamp()+180)
        self.assertEqual(len(self.calls),1)
    def test_all_requests_share_durable_budget_reserved_before_credentials(self):
        def checked_token(cabinet):
            quota=json.loads((Path(self.temp.name)/'quota.json').read_text())
            self.assertGreaterEqual(quota['counts_by_day']['2026-12-05'],1)
            self.assertTrue(list(Path(self.temp.name).glob('cases/*/progress.json')))
            return self.token(cabinet)
        self.broker.token_provider=checked_token
        self.broker.handle(request('probe'),peer_uid=1001)
        self.broker.handle(request(),peer_uid=1001)
        self.assertGreaterEqual(self.clock_value.hour,12)
        self.assertEqual(json.loads((Path(self.temp.name)/'quota.json').read_text())['counts_by_day']['2026-12-05'],5)
    def test_nonroot_main_refuses_before_socket_or_credentials(self):
        with patch.object(self.m.os,'geteuid',return_value=1001):
            self.assertEqual(self.m.main(),2)
        self.assertEqual(self.calls,[]);self.assertEqual(self.tokens,[])

    def test_missing_days_are_partial_not_measured_zero(self):
        original=self.response
        def response(plan):
            if plan['operation']=='clusters':return {'items':[dict(advertId=21,nmId=123,dailyStats=[dict(date='2026-12-04',stat=dict(normQuery='SYNTHETIC',spend=100,clicks=10,atbs=1,orders=1,views=100))])]}
            return original(plan)
        self.response=response
        value=self.broker.handle(dict(request(),start='2026-12-01'),peer_uid=1001)
        self.assertEqual(value['status'],'PARTIAL')
        self.assertEqual(value['analysis']['day_coverage']['missing_direct_days'],['2026-12-01','2026-12-02','2026-12-03'])

    def test_quota_exhaustion_and_unknown_case_never_load_credentials(self):
        self.m.atomic(Path(self.temp.name)/'quota.json',dict(counts_by_day={'2026-12-05':60},next_by_cabinet={},imported={}))
        result=self.broker.handle(request(),peer_uid=1001)
        self.assertEqual(result['status'],'STOPPED_NO_REPLAY');self.assertEqual(self.tokens,[])
        changed=dict(request(),campaign_id=22);folder=self.broker.folder(changed);folder.mkdir()
        self.assertEqual(self.broker.handle(changed,peer_uid=1001)['status'],'UNCERTAIN')
        self.assertEqual(self.tokens,[])

class Client(unittest.TestCase):
    def test_enablement_requires_pinned_root_runtime_acceptance(self):
        m=load('protected_client');self.assertTrue(hasattr(m,'installation'),'Root acceptance gate is missing')
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);(root/'integration.json').write_text(json.dumps(dict(enabled=True,protocol=1,mutations_allowed=False,reader_release='r')))
            with patch.object(m,'installation',return_value=None):self.assertIsNone(m.configured(root))
            with patch.object(m,'installation',return_value=dict(status='PARTIAL_NO_REPLAY',release='r')):
                with self.assertRaises(PermissionError):m.configured(root)
            with patch.object(m,'installation',return_value=dict(status='PROTECTED_READER_READY',release='wrong')):
                with self.assertRaises(PermissionError):m.configured(root)
            with patch.object(m,'installation',return_value=dict(status='PROTECTED_READER_READY',release='r')):self.assertIsInstance(m.configured(root),m.Client)
    def test_client_exists_and_uses_no_token_or_HTTPS(self):
        m=load('protected_client');self.assertIsNotNone(m,'Unprivileged fixed-socket client is missing')
        self.assertEqual(m.SOCKET,'/run/msp-wb-advertising-reader.sock')
        self.assertFalse(hasattr(m,'load_token'))
    def test_reply_identity_release_and_no_secret_source_are_checked(self):
        m=load('protected_client');self.assertIsNotNone(m)
        value=dict(protocol=1,release='r',status='COMPLETE',scope=request(),source='WB_DIRECT',source_verified_live=True,mutations=0,observed_at='2026-12-05T12:00:00+03:00')
        self.assertEqual(m.validate_reply(value,request(),'r'),value)
        for invalid in (dict(value,release='wrong'),dict(value,scope=dict(request(),campaign_id=22)),dict(value,mutations=1),dict(value,source='SYNTHETIC_OFFLINE')):
            with self.assertRaises(ValueError):m.validate_reply(invalid,request(),'r')

if __name__=='__main__':unittest.main()

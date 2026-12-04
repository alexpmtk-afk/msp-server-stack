"""Hermetic token recovery regressions: no credentials or provider requests."""
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import socket
import time
import urllib.error
import sys
import tempfile
import unittest
from unittest.mock import patch

BASE = Path(__file__).resolve().parent
SOURCE = Path(os.environ.get('TOKEN_RECOVERY_SOURCE', str(BASE / 'candidate')))
sys.path.insert(0, str(SOURCE))
checks = __import__('token_checks')
spec = importlib.util.spec_from_file_location('token_recovery_runtime_test', SOURCE / 'runtime.py')
assert spec and spec.loader
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)
NOW = datetime(2026, 12, 4, 3, tzinfo=timezone.utc)


class Clock:
    def __init__(self): self.elapsed = 0; self.waits = []
    def now(self): return NOW + timedelta(seconds=self.elapsed)
    def sleep(self, seconds): self.waits.append(seconds); self.elapsed += seconds


def credentials():
    return {c: {'token': 'fixture', 'client_id': '17', 'api_key': 'fixture'} for c in checks.CABINETS}


def accepted(market):
    return 200, {'Status': 'OK'} if market == 'wb' else {'roles': [], 'expires_at': '2026-12-07T11:00:00Z'}


class Recovery(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR'))
        self.root = Path(self.temp.name)
        self.network = patch.object(socket.socket, 'connect', side_effect=AssertionError('NETWORK FORBIDDEN'))
        self.network.start()
    def tearDown(self): self.network.stop(); self.temp.cleanup()

    def test_todays_rate_limit_is_recovered_before_report(self):
        calls = []
        attempts = 0
        clock = Clock()
        def send(market, cred):
            nonlocal attempts
            calls.append(market)
            if market == 'ozon':
                attempts += 1
                if attempts == 2: return 429, None
            return accepted(market)
        # Old collector has no recovery; shim only keeps this test red on the
        # actual missing behavior, not on a newly introduced function argument.
        options = {} if os.environ.get('TOKEN_RECOVERY_BASELINE') else {'sleep': clock.sleep, 'clock': clock.now}
        doc = runtime.collect(self.root, credentials, NOW, send, **options)
        row = next(r for r in doc['items'] if r['cabinet'] == 'ozon_laser_master')
        self.assertEqual(row['auth'], 'ACCEPTED', 'Known rate-limit response must be retried before final report')
        self.assertEqual(calls.count('wb'), 3, 'Successful keys must not be rechecked')
        self.assertEqual(calls.count('ozon'), 4)
        self.assertTrue(any(x >= 60 for x in clock.waits))
        self.assertEqual([x['code'] for x in row['attempt_history']], ['HTTP_429', 'OK'])
        before = len(calls)
        runtime.collect(self.root, credentials, NOW, send, **options)
        self.assertEqual(len(calls), before, 'Completed day must remain nonreplayable')

    def test_user_report_has_no_raw_http_codes(self):
        rows = [checks.probe(c, credentials()[c], NOW, lambda *_: (429, None)) for c in checks.CABINETS]
        text = checks.render({'rule': checks.RULE, 'day': '2026-12-04', 'checked_at': NOW.isoformat(), 'items': rows}, NOW)
        self.assertNotIn('HTTP', text)
        self.assertIn('проверка не подтверждена', text)
        self.assertNotIn('ключ недействителен', text)

    def test_auth_rejections_are_not_retried_or_called_expired(self):
        clock = Clock(); calls = []
        def send(market, cred): calls.append(market); return 401, None
        doc = runtime.collect(self.root, credentials, NOW, send, sleep=clock.sleep, clock=clock.now)
        self.assertEqual(len(calls), len(checks.CABINETS))
        self.assertTrue(all(r['auth'] == 'REJECTED' and r['attempt_count'] == 1 for r in doc['items']))
        text = checks.render(doc, clock.now())
        self.assertNotIn('HTTP', text)
        self.assertNotIn('истёк', text)

    def test_retry_after_is_respected_not_truncated_to_budget(self):
        clock = Clock(); calls = []
        def send(market, cred):
            calls.append(market)
            return (429, None, {'retry_after': '600'}) if market == 'ozon' else accepted(market)
        doc = runtime.collect(self.root, credentials, NOW, send, sleep=clock.sleep, clock=clock.now)
        self.assertEqual(calls.count('ozon'), 1)
        self.assertLess(clock.elapsed, 240)
        self.assertTrue(any(r.get('recovery_exhausted') for r in doc['items']))

    def test_transient_retries_are_bounded_by_attempts_and_time(self):
        clock = Clock(); calls = []
        doc = runtime.collect(self.root, credentials, NOW, lambda m, c: (calls.append(m) or (503, None)), sleep=clock.sleep, clock=clock.now)
        self.assertLessEqual(len(calls), 3 * len(checks.CABINETS))
        self.assertTrue(all(r.get('attempt_count', 0) <= 3 for r in doc['items']))
        self.assertLessEqual(clock.elapsed, 240)
        self.assertTrue(all(r['auth'] != 'ACCEPTED' for r in doc['items']))

    def test_provider_pause_is_shared_between_ozon_cabinets(self):
        clock = Clock(); starts = []
        def send(market, cred):
            if market == 'ozon':
                starts.append(clock.elapsed)
                if len(starts) == 1: return 429, None, {'retry_after': '90'}
            return accepted(market)
        runtime.collect(self.root, credentials, NOW, send, sleep=clock.sleep, clock=clock.now)
        self.assertGreaterEqual(starts[1] - starts[0], 90)

    def test_intent_is_durable_before_sender_and_crash_is_not_replayed(self):
        clock = Clock(); calls = []
        def crash(market, cred):
            state = json.loads((self.root / 'private/2026-12-04.json').read_text())
            row = next(r for r in state['items'] if r['cabinet'] == state['in_flight_cabinet'])
            self.assertEqual(row['attempt_count'], 1)
            self.assertEqual(row['attempt_history'][-1]['state'], 'STARTED')
            calls.append(market)
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            runtime.collect(self.root, credentials, NOW, crash, sleep=clock.sleep, clock=clock.now)
        doc = runtime.collect(self.root, lambda: self.fail('No secret reread on uncertain restart'), NOW, lambda *_: self.fail('No provider replay'), sleep=clock.sleep, clock=clock.now)
        self.assertEqual(calls, ['wb'])
        self.assertTrue(all(r['auth'] != 'ACCEPTED' for r in doc['items']))

    def test_internal_evidence_does_not_expose_exception_or_credentials(self):
        clock = Clock()
        def fail(market, cred): raise checks.ProbeFailure('DNS_ERROR')
        doc = runtime.collect(self.root, credentials, NOW, fail, sleep=clock.sleep, clock=clock.now)
        text = json.dumps(doc)
        self.assertNotIn('fixture', text)
        self.assertNotIn('client_id', text)
        self.assertNotIn('api_key', text)
        self.assertIn('DNS_ERROR', text)

    def test_retry_after_supports_http_date_and_rejects_bad_values(self):
        self.assertGreaterEqual(checks.retry_after('Fri, 04 Dec 2026 03:02:00 GMT', NOW), 120)
        self.assertEqual(checks.retry_after('90', NOW), 90)
        for value in (None, '', 'not-a-date', '-1', 'x' * 129):
            self.assertIsNone(checks.retry_after(value, NOW))

    def test_tls_failure_is_not_hammered(self):
        clock = Clock(); calls = []
        def fail(market, cred):
            calls.append(market); raise checks.ProbeFailure('TLS_CERTIFICATE_ERROR')
        doc = runtime.collect(self.root, credentials, NOW, fail, sleep=clock.sleep, clock=clock.now)
        self.assertEqual(len(calls), len(checks.CABINETS))
        self.assertTrue(all(r['code'] == 'TLS_CERTIFICATE_ERROR' for r in doc['items']))

    def test_oversleep_does_not_enter_transport_after_deadline(self):
        clock = Clock(); starts = []
        def oversleep(seconds): clock.elapsed += seconds + 300
        def send(market, cred): starts.append(clock.elapsed); return accepted(market)
        runtime.collect(self.root, credentials, NOW, send, sleep=oversleep, clock=clock.now)
        self.assertTrue(all(t <= 224 for t in starts), starts)

    def test_existing_sent_ledger_prevents_any_second_message(self):
        clock = Clock()
        doc = runtime.collect(self.root, credentials, NOW, accepted_sender, sleep=clock.sleep, clock=clock.now)
        user = self.root / 'user'; user.mkdir()
        saved = {'status': 'SENT', 'message_id': 123, 'text': 'original'}
        (user / '2026-12-04.json').write_text(json.dumps(saved))
        before = (user / '2026-12-04.json').read_bytes()
        self.assertEqual(runtime.deliver(user, doc, clock.now(), lambda *_: self.fail('No Telegram replay')), 'SENT')
        self.assertEqual((user / '2026-12-04.json').read_bytes(), before)

    def test_slow_response_has_a_hard_whole_request_deadline(self):
        class SlowResponse:
            status=200;headers={}
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self,*args):time.sleep(2);return b'{"Status":"OK"}'
        with patch.object(runtime.urllib.request,'build_opener') as opener:
            opener.return_value.open.return_value=SlowResponse()
            start=time.monotonic()
            with self.assertRaises(checks.ProbeFailure) as raised:
                runtime.request('wb',{'token':'fixture'},timeout=0.05)
            self.assertEqual(raised.exception.code,'REQUEST_OUTCOME_UNKNOWN')
            self.assertLess(time.monotonic()-start,0.5)

    def test_response_read_timeout_is_not_replayed(self):
        class TimeoutResponse:
            status=200;headers={}
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self,*args):raise TimeoutError('secret response read details')
        clock=Clock()
        with patch.object(runtime.urllib.request,'build_opener') as opener:
            opener.return_value.open.return_value=TimeoutResponse()
            doc=runtime.collect(self.root,credentials,NOW,runtime.request,sleep=clock.sleep,clock=clock.now)
        self.assertTrue(all(r['attempt_count']==1 for r in doc['items']))
        self.assertTrue(all(r['code']=='REQUEST_OUTCOME_UNKNOWN' for r in doc['items']))
        self.assertNotIn('secret',json.dumps(doc))

    def test_crash_during_retry_marks_the_latest_attempt_interrupted(self):
        clock=Clock();calls=0
        def send(market,cred):
            nonlocal calls
            calls+=1
            if calls>len(checks.CABINETS):raise KeyboardInterrupt()
            return 503,None
        with self.assertRaises(KeyboardInterrupt):
            runtime.collect(self.root,credentials,NOW,send,sleep=clock.sleep,clock=clock.now)
        doc=runtime.collect(self.root,lambda:self.fail('No secret reread'),NOW,lambda *_:self.fail('No replay'))
        interrupted=[r for r in doc['items'] if r['attempt_history'][-1]['state']=='INTERRUPTED']
        self.assertEqual(len(interrupted),1)
        self.assertEqual(interrupted[0]['code'],'INTERRUPTED')
        self.assertEqual(interrupted[0]['auth'],'UNKNOWN')
        self.assertEqual(interrupted[0]['attempt_history'][0]['code'],'HTTP_503')

    def test_bounded_request_preserves_success_and_expiry(self):
        class Response:
            status=200;headers={}
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self,*args):return b'{"roles":[],"expires_at":"2027-01-15T08:00:00Z"}'
        with patch.object(runtime.urllib.request,'build_opener') as opener:
            opener.return_value.open.return_value=Response()
            row=checks.probe('ozon_dmitrieva',credentials()['ozon_dmitrieva'],NOW,runtime.request)
        self.assertEqual(row['auth'],'ACCEPTED')
        self.assertEqual(row['expires_at'],'2027-01-15T08:00:00+00:00')

    def test_only_confirmed_pre_send_dns_failure_is_retried(self):
        clock=Clock()
        with patch.object(runtime.urllib.request,'build_opener') as opener:
            opener.return_value.open.side_effect=urllib.error.URLError(socket.gaierror(-2,'fixture'))
            doc=runtime.collect(self.root,credentials,NOW,runtime.request,sleep=clock.sleep,clock=clock.now)
        self.assertTrue(all(r['attempt_count']==3 for r in doc['items']))
        self.assertTrue(all(r['code']=='DNS_ERROR' for r in doc['items']))


def accepted_sender(market, cred): return accepted(market)


if __name__ == '__main__': unittest.main()

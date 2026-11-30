import json
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import runtime


class Reader:
    def __init__(self): self.calls = 0
    def initialize(self):
        self.calls += 1
        raise RuntimeError('QRsite HTTP 401')
    def tools(self): raise AssertionError('not authorized')
    def read(self, *args): raise AssertionError('no calls')


class RuntimeTests(unittest.TestCase):
    def result(self):
        return {'day': '2026-11-30', 'started_at_msk': '30.11.2026 06:30:00 МСК',
                'finished_at_msk': '2026-11-30T06:30:04+03:00',
                'connection': {'status': 'AUTH_401'}, 'sections': [{'title': 'x', 'status': 'NOT_CHECKED'}],
                'catalog_status': 'FRESH_DOCUMENTATION', 'delivery': {'status': 'NOT_REQUESTED'}}

    def test_accepted_send_is_not_replayed(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.result()
            result['delivery'] = {'status': 'ACCEPTED', 'message_id': 8}
            calls = []
            runtime.send_once(Path(tmp) / 'r.json', result, send=lambda x: calls.append(x))
            self.assertEqual(calls, [])

    def test_uncertain_send_is_not_replayed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'r.json'
            result = self.result()
            calls = []
            def send(text):
                self.assertEqual(json.loads(path.read_text())['delivery']['status'], 'SENDING')
                calls.append(text)
                raise TimeoutError('not known whether delivered')
            runtime.send_once(path, result, send=send)
            runtime.send_once(path, result, send=send)
            self.assertEqual(len(calls), 1)
            self.assertEqual(result['delivery']['status'], 'UNCERTAIN')

    def test_failed_write_ahead_prevents_send(self):
        calls = []
        with patch.object(runtime, 'atomic', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                runtime.send_once(Path('/unused'), self.result(), send=lambda text: calls.append(text))
        self.assertEqual(calls, [])

    def test_success_requires_readback_and_exact_chat(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.result()
            runtime.send_once(Path(tmp) / 'r.json', result,
                              send=lambda text: {'success': True, 'chat_id': runtime.CHAT, 'message_id': '8'},
                              readback=lambda mid, text: True)
            self.assertEqual(result['delivery']['status'], 'SENT')
            bad = self.result()
            runtime.send_once(Path(tmp) / 'b.json', bad,
                              send=lambda text: {'success': True, 'chat_id': '42', 'message_id': '9'},
                              readback=lambda *args: True)
            self.assertEqual(bad['delivery']['status'], 'UNCERTAIN')

    def test_repeat_run_has_no_network_or_second_notice(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(runtime, 'ROOT', Path(tmp)):
            reader = Reader()
            result = runtime.run('test', reader=reader, catalog=['Остатки 1С'])
            runtime.run('test', reader=reader, catalog=['Остатки 1С'])
            self.assertEqual(reader.calls, 1)
            self.assertEqual(result['connection']['status'], 'AUTH_401')
            self.assertTrue(runtime.verify('test'))

    def test_growing_catalog_is_delivered_without_truncation_in_verified_parts(self):
        result = self.result()
        result['connection']['status'] = 'OK'
        result['sections'] = [{'title': 'Подблок ' + str(i) + ' ' + 'я' * 60, 'status': 'READ_OK'}
                              for i in range(100)]
        sent = []
        def send(text):
            self.assertLessEqual(len(text), 3900)
            sent.append(text)
            return {'success': True, 'chat_id': runtime.CHAT, 'message_id': len(sent)}
        with tempfile.TemporaryDirectory() as tmp:
            runtime.send_once(Path(tmp) / 'r.json', result, send=send, readback=lambda *args: True)
        self.assertEqual(result['delivery']['status'], 'SENT')
        self.assertGreater(len(sent), 1)
        self.assertEqual('\n'.join(sent), runtime.report_text(result))

    def test_no_write_method_reaches_existing_client(self):
        reader = runtime.ReadOnlyMCP()
        for name in ('wb_campaign_pause', 'marketplaces_prices_update', 'orgobot_price_decide',
                     'marketplaces_stock_exception_remove', 'marketplaces_dimensions_update'):
            with self.assertRaises(ValueError): reader.read(name, {})

    def test_uncertain_second_page_stops_and_never_replays_first(self):
        result = self.result()
        result['sections'] = [{'title': 'Подблок ' + str(i) + ' ' + 'я' * 60, 'status': 'READ_OK'}
                              for i in range(100)]
        calls = []
        def send(text):
            calls.append(text)
            if len(calls) == 2:
                raise TimeoutError('Unknown external outcome')
            return {'success': True, 'chat_id': runtime.CHAT, 'message_id': 7}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'r.json'
            runtime.send_once(path, result, send=send, readback=lambda *args: True)
            runtime.send_once(path, result, send=send, readback=lambda *args: True)
        self.assertEqual(result['delivery']['status'], 'UNCERTAIN')
        self.assertEqual(len(calls), 2)
        self.assertEqual(result['delivery']['pages'][0]['status'], 'SENT')

    def test_schedule_before_0630_is_blocked(self):
        stamp = datetime(2026, 12, 1, 6, 29, tzinfo=runtime.MSK)
        with patch.object(runtime, 'now', return_value=stamp), patch.object(runtime.subprocess, 'run') as call:
            with self.assertRaises(RuntimeError): runtime.schedule()
            call.assert_not_called()

    def test_schedule_0630_new_year_uses_one_launcher_and_same_day_verifier(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(runtime, 'ROOT', Path(tmp)), \
             patch.object(runtime, 'now', return_value=datetime(2027, 1, 1, 6, 30, tzinfo=runtime.MSK)), \
             patch.object(runtime.subprocess, 'run', return_value=SimpleNamespace(returncode=0)) as call:
            self.assertEqual(runtime.schedule(), 0)
            args = call.call_args.args[0]
            self.assertEqual(args[1], '/home/hermes/workspace/task-visibility/run.py')
            self.assertEqual(args[2], 'msp-morning-daily-2027-01-01-a1')
            self.assertIn('2027-01-01', args)
            verifier = json.loads(args[args.index('--verify-command') + 1])
            self.assertEqual(verifier[-1], 'daily-2027-01-01-a1')

    def test_schedule_does_not_replay_existing_started_day(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(runtime, 'ROOT', Path(tmp)), \
             patch.object(runtime, 'now', return_value=datetime(2026, 12, 1, 6, 30, tzinfo=runtime.MSK)), \
             patch.object(runtime.subprocess, 'run') as call:
            runtime.atomic(Path(tmp) / 'runs/daily-2026-12-01.json', {'status': 'STARTED'})
            self.assertEqual(runtime.schedule(), 0)
            call.assert_not_called()


if __name__ == '__main__':
    unittest.main()

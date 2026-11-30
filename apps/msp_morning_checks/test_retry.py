from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import runtime
import mcp_retry as retry


class RetryTests(unittest.TestCase):
    def result(self, stamp, status='AUTH_401'):
        return {'rule_id': 'MSP_MORNING_MCP_CHECKS_V1_20261130', 'status': 'CHECKED',
                'day': stamp.date().isoformat(), 'finished_at_msk': stamp.isoformat(),
                'connection': {'status': status}, 'catalog_status': 'FRESH_DOCUMENTATION',
                'total_sections': 1, 'sections': [{'title': 'Остатки 1С',
                    'status': 'READ_OK' if status == 'OK' else 'NOT_CHECKED',
                    'reason': 'prerequisite:' + status}],
                'delivery': {'status': 'NOT_REQUESTED'}}

    def test_common_refusal_lists_unchecked_subblock_without_claiming_its_failure(self):
        stamp = datetime(2026, 12, 1, 6, 43, 17, tzinfo=runtime.MSK)
        self.assertEqual(retry.format_report(self.result(stamp)),
                         'MCP QR-сайт\n01.12.2026, 06:43:17 МСК\n'
                         '⚪ Остатки 1С — не проверен: HTTP 401: авторизация MCP отклонена.')

    def test_five_failures_only_one_final_notice_and_restart_retains_counter(self):
        stamp = datetime(2026, 12, 1, 6, 30, tzinfo=runtime.MSK)
        with tempfile.TemporaryDirectory() as tmp, patch.object(runtime, 'ROOT', Path(tmp)):
            cycle = {'cycle_day': '2026-12-01', 'attempt': 0, 'phase': 'NEW', 'attempts': []}
            armed, notices, calls = [], [], []
            def probe(key, **kwargs):
                calls.append(key)
                return dict(self.result(stamp), run_key=key)
            def send(path, result):
                notices.append(retry.format_report(result))
                result['delivery'] = {'status': 'SENT'}
                return result
            with patch.object(runtime, 'now', side_effect=lambda: stamp), patch.object(runtime, 'run', side_effect=probe), \
                 patch.object(runtime, 'send_once', side_effect=send):
                for attempt in range(1, 6):
                    cycle.update(attempt=attempt, phase='QUEUED', run_key='day-a' + str(attempt))
                    runtime.atomic(Path(tmp) / 'cycles/2026-12-01.json', cycle)
                    cycle = retry.execute_cycle(runtime, '2026-12-01', attempt,
                                                arm=lambda due: armed.append(due), stop=lambda: None)
                    if attempt < 5:
                        self.assertEqual(notices, [])
                        self.assertEqual(cycle['next_at'], stamp.timestamp() + 180)
                        self.assertEqual(cycle['phase'], 'WAITING')
                        # Reload on disk: no in-memory-only retry counter.
                        cycle = json.loads((Path(tmp) / 'cycles/2026-12-01.json').read_text())
                        stamp += timedelta(minutes=3, seconds=2)
                self.assertEqual(cycle['phase'], 'DONE_FAILED')
                self.assertEqual(len(calls), 5)
                self.assertEqual(len(armed), 4)
                self.assertEqual(len(notices), 1)
                self.assertIn('06:42:08 МСК', notices[0])
                retry.execute_cycle(runtime, '2026-12-01', 5, arm=lambda due: self.fail(), stop=lambda: None)
                self.assertEqual(len(calls), 5)

    def test_success_stops_retry_before_fifth(self):
        stamp = datetime(2026, 12, 1, 6, 33, tzinfo=runtime.MSK)
        with tempfile.TemporaryDirectory() as tmp, patch.object(runtime, 'ROOT', Path(tmp)), \
             patch.object(runtime, 'now', return_value=stamp), \
             patch.object(runtime, 'run', return_value=dict(self.result(stamp, 'OK'), run_key='a2')), \
             patch.object(runtime, 'send_once', side_effect=lambda p, r: r):
            runtime.atomic(Path(tmp) / 'cycles/2026-12-01.json',
                           {'cycle_day': '2026-12-01', 'attempt': 2, 'phase': 'QUEUED', 'run_key': 'a2', 'attempts': []})
            cycle = retry.execute_cycle(runtime, '2026-12-01', 2, arm=lambda due: self.fail(), stop=lambda: None)
            self.assertEqual(cycle['phase'], 'DONE_SUCCESS')

    def test_waiting_cycle_cannot_dispatch_before_due(self):
        stamp = datetime(2026, 12, 1, 6, 32, 59, tzinfo=runtime.MSK)
        with tempfile.TemporaryDirectory() as tmp, patch.object(runtime, 'ROOT', Path(tmp)), \
             patch.object(runtime, 'now', return_value=stamp), patch.object(runtime.subprocess, 'run') as call:
            runtime.atomic(Path(tmp) / 'cycles/2026-12-01.json', {'cycle_day': '2026-12-01', 'attempt': 1,
                'phase': 'WAITING', 'next_at': stamp.timestamp() + 1, 'attempts': []})
            self.assertEqual(retry.dispatch(runtime, retry_only=True), 0)
            call.assert_not_called()

    def test_absolute_retry_timer_is_moscow_and_persistent(self):
        stamp = datetime(2026, 12, 1, 6, 33, 14, tzinfo=runtime.MSK)
        text = retry.timer_text(stamp.timestamp())
        self.assertIn('OnCalendar=2026-12-01 06:33:14 Europe/Moscow', text)
        self.assertIn('Persistent=true', text)
        self.assertIn('msp-morning-checks-retry.service', text)

    def test_due_retry_uses_saved_four_attempts_and_never_dispatches_sixth(self):
        stamp = datetime(2026, 12, 1, 6, 42, tzinfo=runtime.MSK)
        with tempfile.TemporaryDirectory() as tmp, patch.object(runtime, 'ROOT', Path(tmp)), \
             patch.object(runtime, 'now', return_value=stamp), \
             patch.object(runtime.subprocess, 'run', return_value=SimpleNamespace(returncode=0)) as call:
            path = Path(tmp) / 'cycles/2026-12-01.json'
            runtime.atomic(path, {'cycle_day': '2026-12-01', 'attempt': 4,
                                'phase': 'WAITING', 'next_at': stamp.timestamp(), 'attempts': []})
            retry.dispatch(runtime, retry_only=True)
            state = json.loads(path.read_text())
            self.assertEqual(state['attempt'], 5)
            self.assertEqual(state['run_key'], 'daily-2026-12-01-a5')
            retry.dispatch(runtime, retry_only=True)
            self.assertEqual(call.call_count, 1)


if __name__ == '__main__':
    unittest.main()

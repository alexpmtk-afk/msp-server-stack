from pathlib import Path
from datetime import datetime
import json
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from test_notices import report
from notifier import Notifier, MSK


def write_source(path, value):
    # Explicit real-publisher mode; transient units can inherit UMask=0002.
    path.write_text(json.dumps(value))
    path.chmod(0o644)


class DeliveryTests(unittest.TestCase):
    def test_real_tick_uses_existing_result_claims_before_send_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, source = Path(tmp) / 'state', Path(tmp) / 'outbox'
            source.mkdir()
            write_source(source / 'daily-2026-11-29.json', report())
            calls = []
            def api(method, args):
                state = json.loads((root / 'deliveries/2026-11-29.json').read_text())
                if method == 'sendMessage':
                    self.assertEqual(state['entries'][-1]['status'], 'SENDING')
                    db = sqlite3.connect('file:' + str(root / 'queue.sqlite3') + '?mode=ro', uri=True)
                    self.assertEqual(db.execute('SELECT state FROM items WHERE id=?', ('2026-11-29',)).fetchone()[0], 'SENDING')
                    db.close()
                    calls.append(args)
                return {'message_id': 10, 'chat': {'id': -1002485321031},
                        'message_thread_id': 1214, 'text': args['text']}
            service = Notifier(root, source, '2026-11-29', api=api, source_uid=os.getuid())
            stamp = datetime(2026, 11, 30, 12, 0, tzinfo=MSK)
            service.tick(stamp)
            service.tick(stamp)
            self.assertEqual(len(calls), 1)
            saved = json.loads((root / 'deliveries/2026-11-29.json').read_text())
            self.assertEqual(saved['entries'][0]['status'], 'SENT')
            self.assertEqual(calls[0]['message_thread_id'], 1214)

    def test_uncertain_send_is_not_replayed_even_after_source_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, source = Path(tmp) / 'state', Path(tmp) / 'outbox'
            source.mkdir()
            path = source / 'daily-2026-11-29.json'
            write_source(path, report())
            calls = []
            def api(method, args):
                calls.append(method)
                raise TimeoutError('Unknown external result')
            service = Notifier(root, source, '2026-11-29', api=api, source_uid=os.getuid())
            stamp = datetime(2026, 11, 30, 12, 0, tzinfo=MSK)
            service.tick(stamp)
            value = report()
            value['items'][0].update(status='HOLD', http_status=403)
            write_source(path, value)
            service.tick(stamp)
            self.assertEqual(calls, ['sendMessage'])

    def test_waiting_missing_or_invalid_source_never_sends_a_green_report(self):
        for case in ('waiting', 'missing', 'incomplete', 'foreign-date', 'symlink', 'writable'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                root, source = Path(tmp) / 'state', Path(tmp) / 'outbox'
                source.mkdir()
                value = report()
                if case == 'waiting': value['items'][0]['status'] = 'WAITING_DATA'
                if case == 'incomplete': value['items'].pop()
                if case == 'foreign-date': value['day'] = '2026-11-28'
                target = source / 'daily-2026-11-29.json'
                if case != 'missing': write_source(target, value)
                if case == 'symlink':
                    other = source / 'other.json'
                    target.rename(other)
                    target.symlink_to(other)
                if case == 'writable': target.chmod(0o666)
                calls = []
                service = Notifier(root, source, '2026-11-29', api=lambda *args: calls.append(args),
                                   source_uid=os.getuid())
                state = service.tick(datetime(2026, 11, 30, 12, 0, tzinfo=MSK))
                self.assertEqual(calls, [])
                self.assertNotEqual(state['status'], 'IDLE')

    def test_failed_claim_prevents_all_telegram_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, source = Path(tmp) / 'state', Path(tmp) / 'outbox'
            source.mkdir()
            write_source(source / 'daily-2026-11-29.json', report())
            calls = []
            service = Notifier(root, source, '2026-11-29', api=lambda *args: calls.append(args), source_uid=os.getuid())
            with patch('notifier.atomic', side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    service.tick(datetime(2026, 11, 30, 12, 0, tzinfo=MSK))
            self.assertEqual(calls, [])

    def test_genuine_late_success_gets_one_update_without_redownload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, source = Path(tmp) / 'state', Path(tmp) / 'outbox'
            source.mkdir()
            path = source / 'daily-2026-11-29.json'
            value = report()
            value['items'][0].update(status='HOLD', http_status=429)
            write_source(path, value)
            texts = []
            def api(method, args):
                if method == 'sendMessage': texts.append(args['text'])
                return {'message_id': len(texts), 'chat': {'id': -1002485321031},
                        'message_thread_id': 1214, 'text': args['text']}
            service = Notifier(root, source, '2026-11-29', api=api, source_uid=os.getuid())
            stamp = datetime(2026, 11, 30, 12, 0, tzinfo=MSK)
            service.tick(stamp)
            write_source(path, report())
            service.tick(stamp)
            service.tick(stamp)
            self.assertEqual(len(texts), 2)
            self.assertTrue(texts[1].startswith('Обновление:'))

    def test_wrong_ack_scope_is_uncertain_not_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, source = Path(tmp) / 'state', Path(tmp) / 'outbox'
            source.mkdir()
            write_source(source / 'daily-2026-11-29.json', report())
            calls = []
            def api(method, args):
                calls.append(method)
                return {'message_id': 1, 'chat': {'id': -1002485321031},
                        'message_thread_id': 758, 'text': args['text']}
            service = Notifier(root, source, '2026-11-29', api=api, source_uid=os.getuid())
            service.tick(datetime(2026, 11, 30, 12, 0, tzinfo=MSK))
            self.assertEqual(calls, ['sendMessage'])
            saved = json.loads((root / 'deliveries/2026-11-29.json').read_text())
            self.assertEqual(saved['entries'][0]['status'], 'UNCERTAIN')


if __name__ == '__main__':
    unittest.main()

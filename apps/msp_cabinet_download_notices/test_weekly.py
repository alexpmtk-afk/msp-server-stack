from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
import unittest
from test_notices import report
from test_delivery import write_source
from notice_model import WB, render, ready, signature
from notifier import Notifier, MSK, completed_week_end


def weekly(end='2026-11-29'):
    value = report()
    value.update(kind='weekly', day=end)
    value['items'] = [row for row in value['items'] if row['cabinet'] in WB]
    start = (date.fromisoformat(end) - timedelta(days=6)).isoformat()
    for row in value['items']:
        row.update(start=start, end=end)
    return value


class WeeklyTests(unittest.TestCase):
    def test_weekly_report_has_full_period_and_only_three_wb_cabinets(self):
        self.assertEqual(render(weekly()),
                         'Еженедельные отчёты Wildberries за 23.11.2026–29.11.2026\n\n'
                         '✅ ИП Дмитриева\n✅ Лазер-мастер\n✅ ИП Новокшенов')
        self.assertTrue(ready(weekly()))

    def test_daily_then_weekly_have_separate_ledgers_and_no_replays(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, source = Path(tmp) / 'state', Path(tmp) / 'outbox'
            source.mkdir()
            write_source(source / 'daily-2026-11-29.json', report())
            write_source(source / 'weekly-2026-11-29.json', weekly())
            texts = []
            def api(method, args):
                if method == 'sendMessage':
                    filename = ('weekly-' if args['text'].startswith('Еженедельные') else '') + '2026-11-29.json'
                    claimed = json.loads((root / 'deliveries' / filename).read_text())
                    self.assertEqual(claimed['entries'][-1]['status'], 'SENDING')
                    texts.append(args['text'])
                return {'message_id': len(texts), 'chat': {'id': -1002485321031},
                        'message_thread_id': 1214, 'text': args['text']}
            service = Notifier(root, source, '2026-11-29', api=api, source_uid=os.getuid(),
                               first_weekly_end='2026-11-29')
            stamp = datetime(2026, 11, 30, 12, 0, tzinfo=MSK)
            service.tick(stamp)
            before = (root / 'deliveries/2026-11-29.json').read_bytes()
            service.tick(stamp)
            self.assertEqual(len(texts), 2)
            self.assertTrue(texts[0].startswith('Ежедневные'))
            self.assertTrue(texts[1].startswith('Еженедельные'))
            self.assertEqual((root / 'deliveries/2026-11-29.json').read_bytes(), before)

    def test_existing_daily_signature_survives_weekly_upgrade(self):
        self.assertEqual(signature(report()), 'fc25d45cba348a8fad3d2d7c70c350f22baf27145f21edd97e4e7dc0e0d19745')

    def test_weekly_source_rejects_wrong_period_ozon_duplicates_and_missing_cabinets(self):
        for case in ('period', 'ozon', 'duplicate', 'missing', 'coverage'):
            with self.subTest(case=case):
                value = weekly()
                if case == 'period': value['items'][0]['start'] = '2026-11-24'
                if case == 'ozon': value['items'][0]['cabinet'] = 'ozon_dmitrieva'
                if case == 'duplicate': value['items'].append(dict(value['items'][0]))
                if case == 'missing': value['items'].pop()
                if case == 'coverage': value['items'][0]['covered_weekly'] = True
                with self.assertRaises(ValueError): render(value)

    def test_year_crossing_period_is_printed_without_clipping(self):
        text = render(weekly('2027-01-03'))
        self.assertIn('28.12.2026–03.01.2027', text)

    def test_weekly_failure_has_reason_and_pending_is_not_a_final_report(self):
        value = weekly()
        value['items'][0].update(status='HOLD', http_status=403)
        self.assertIn('❌ ИП Дмитриева — HTTP 403: доступ к отчётам запрещён.', render(value))
        value['items'][0]['status'] = 'WAITING_DATA'
        self.assertFalse(ready(value))
        with self.assertRaises(ValueError): render(value)

    def test_weekly_waiting_does_not_block_daily_or_cause_duplicate_daily_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, source = Path(tmp) / 'state', Path(tmp) / 'outbox'
            source.mkdir()
            write_source(source / 'daily-2026-11-29.json', report())
            value = weekly(); value['items'][0]['status'] = 'PENDING'
            path = source / 'weekly-2026-11-29.json'; write_source(path, value)
            texts = []
            def api(method, args):
                if method == 'sendMessage': texts.append(args['text'])
                return {'message_id': len(texts), 'chat': {'id': -1002485321031},
                        'message_thread_id': 1214, 'text': args['text']}
            service = Notifier(root, source, '2026-11-29', api=api, source_uid=os.getuid(), first_weekly_end='2026-11-29')
            stamp = datetime(2026, 11, 30, 12, 0, tzinfo=MSK)
            service.tick(stamp)
            self.assertEqual(len(texts), 1)
            write_source(path, weekly())
            service.tick(stamp); service.tick(stamp)
            self.assertEqual(len(texts), 2)

    def test_uncertain_daily_blocks_weekly_and_uncertain_weekly_never_replays(self):
        for uncertain_kind in ('daily', 'weekly'):
            with self.subTest(kind=uncertain_kind), tempfile.TemporaryDirectory() as tmp:
                root, source = Path(tmp) / 'state', Path(tmp) / 'outbox'; source.mkdir()
                write_source(source / 'daily-2026-11-29.json', report())
                write_source(source / 'weekly-2026-11-29.json', weekly())
                texts = []
                def api(method, args):
                    if method == 'sendMessage':
                        texts.append(args['text'])
                        is_weekly = args['text'].startswith('Еженедельные')
                        if is_weekly == (uncertain_kind == 'weekly'): raise TimeoutError('Unknown send outcome')
                    return {'message_id': len(texts), 'chat': {'id': -1002485321031},
                            'message_thread_id': 1214, 'text': args['text']}
                service = Notifier(root, source, '2026-11-29', api=api, source_uid=os.getuid(), first_weekly_end='2026-11-29')
                stamp = datetime(2026, 11, 30, 12, 0, tzinfo=MSK)
                service.tick(stamp); service.tick(stamp)
                self.assertEqual(len(texts), 1 if uncertain_kind == 'daily' else 2)

    def test_only_completed_moscow_week_is_eligible(self):
        self.assertEqual(completed_week_end(datetime(2026, 11, 29, 23, 59, tzinfo=MSK)).isoformat(), '2026-11-22')
        self.assertEqual(completed_week_end(datetime(2026, 11, 30, 0, 0, tzinfo=MSK)).isoformat(), '2026-11-29')

    def test_oversized_weekly_result_is_rejected_not_truncated(self):
        value = weekly()
        value['items'][0].update(status='WAITING_NEXT_RUN', attempts=10 ** 4000)
        with self.assertRaises(ValueError): render(value)

    def test_published_missing_part_cannot_be_a_green_weekly_success(self):
        value = weekly()
        value['items'][0].update(published_missing=True, missing_types=[1])
        self.assertNotIn('✅ ИП Дмитриева', render(value))


if __name__ == '__main__':
    unittest.main()

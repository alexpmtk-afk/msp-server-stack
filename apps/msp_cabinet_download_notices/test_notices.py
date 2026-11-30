from copy import deepcopy
from datetime import date
import unittest
from notice_model import render, ready, signature

CABS = ('wb_dmitrieva', 'wb_laser_master', 'wb_novokshenov',
        'ozon_dmitrieva', 'ozon_laser_master', 'ozon_novokshenov')


def report():
    return {'kind': 'daily', 'day': '2026-11-29', 'items': [
        {'cabinet': cab, 'start': '2026-11-29', 'end': '2026-11-29',
         'status': 'VERIFIED', 'attempts': 1, 'covered_weekly': False} for cab in CABS]}


class NoticesTests(unittest.TestCase):
    def test_success_is_grouped_by_marketplace_with_all_cabinets(self):
        self.assertEqual(render(report()),
                         'Ежедневные отчёты за 29.11.2026\n\nWildberries\n'
                         '✅ ИП Дмитриева\n✅ Лазер-мастер\n✅ ИП Новокшенов\n\nOzon\n'
                         '✅ ИП Дмитриева\n✅ Лазер-мастер\n✅ ИП Новокшенов')
        self.assertTrue(ready(report()))

    def test_non_success_rows_explain_the_actual_outcome(self):
        cases = [({'status': 'HOLD', 'http_status': 429}, '❌ ИП Дмитриева — HTTP 429: лимит запросов маркетплейса.'),
                 ({'status': 'VERIFIED', 'covered_weekly': True}, '⚠️ ИП Дмитриева — данные в недельном отчёте; дневной отдельно не скачан.'),
                 ({'status': 'UNCONFIRMED'}, '⚪ ИП Дмитриева — результат скачивания не подтверждён.'),
                 ({'status': 'HOLD', 'error_code': 'UNKNOWN_NETWORK_OUTCOME_NO_REPLAY'},
                  '⚠️ ИП Дмитриева — исход запроса неизвестен; повтор заблокирован до сверки.')]
        for fields, expected in cases:
            with self.subTest(fields=fields):
                value = report()
                value['items'][0].update(fields)
                self.assertIn(expected, render(value))

    def test_pending_downloads_are_not_a_finished_report(self):
        value = report()
        value['items'][0]['status'] = 'WAITING_DATA'
        self.assertFalse(ready(value))
        with self.assertRaises(ValueError):
            render(value)

    def test_missing_duplicate_foreign_and_weekly_inputs_are_rejected(self):
        for case in ('missing', 'duplicate', 'foreign', 'weekly', 'bad-date'):
            with self.subTest(case=case):
                value = report()
                if case == 'missing': value['items'].pop()
                if case == 'duplicate': value['items'].append(deepcopy(value['items'][0]))
                if case == 'foreign': value['items'][0]['cabinet'] = 'foreign'
                if case == 'weekly': value['kind'] = 'weekly'
                if case == 'bad-date': value['day'] = '20261129'
                with self.assertRaises(ValueError):
                    render(value)

    def test_attempts_and_timestamps_alone_do_not_create_duplicate_reports(self):
        a, b = report(), report()
        b['items'][0].update(attempts=2, last_checked_at='2026-11-30T15:00:00+03:00')
        self.assertEqual(signature(a), signature(b))
        b['items'][0].update(status='HOLD', http_status=401)
        self.assertNotEqual(signature(a), signature(b))

    def test_old_tails_do_not_replace_or_block_current_day(self):
        value = report()
        old = deepcopy(value['items'][0])
        old.update(start='2026-11-28', end='2026-11-28', status='WAITING_DATA')
        value['items'].append(old)
        self.assertTrue(ready(value))
        self.assertEqual(render(value), render(report()))

    def test_arbitrary_error_details_never_enter_the_report(self):
        value = report()
        value['items'][0].update(status='HOLD', error_code='private-token-like-detail', error='private-data')
        self.assertNotIn('private', render(value))
        self.assertIn('точная причина не установлена', render(value))


if __name__ == '__main__':
    unittest.main()

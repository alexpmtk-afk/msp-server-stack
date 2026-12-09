import copy
from datetime import datetime
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_runtime import registry, document
import checks

APP = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('freshness_runtime', APP / 'runtime.py')
assert SPEC and SPEC.loader
RUNTIME = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RUNTIME)
NOW = datetime.fromisoformat('2026-12-09T08:30:00+03:00')
FRESH = {'id': 'updated_today', 'label': 'Дата обновления', 'policy': 'same_moscow_day',
         'timezone': 'Europe/Moscow', 'locator': 'last_nonempty_header_cell', 'format': 'DD-MM HH:MM'}


def config():
    cfg = registry()
    cfg['sources'][0]['freshness'] = copy.deepcopy(FRESH)
    return cfg


def snapshot(marker='🔄 09-12 08:20'):
    cfg = config()
    rows = [['id_market', 'id_shop', 'price', 'price_disc_min', marker, '', None]]
    for scope in cfg['sources'][0]['scopes']:
        rows += [[scope['market'], scope['shop'], 10, 5], [scope['market'], scope['shop'], 20, 6]]
    def get(path, params):
        if '/values/' in path:
            return {'values': rows}
        return {'spreadsheetId': 'x' * 24,
                'sheets': [{'properties': {'sheetId': 0, 'title': 'product_price'}}]}
    with tempfile.TemporaryDirectory() as tmp:
        return RUNTIME.collect(Path(tmp) / 'run.json', cfg, lambda: get, now=NOW)


class FreshnessTests(unittest.TestCase):
    def test_current_day_is_silent_and_dynamic_column_is_recorded(self):
        doc = snapshot()
        entry = doc['sources'][0]['freshness']
        self.assertEqual(entry['status'], 'OK')
        self.assertEqual(entry['raw'], '🔄 09-12 08:20')
        self.assertEqual(entry['column_1based'], 5)
        self.assertFalse(entry['year_in_source'])
        self.assertEqual(RUNTIME.render(doc), [])

    def test_yesterday_within_24h_is_not_today(self):
        doc = snapshot('🔄 08-12 23:59')
        self.assertEqual(doc['sources'][0]['freshness']['status'], 'NOT_TODAY')
        text = '\n'.join(RUNTIME.render(doc))
        self.assertIn('Дата обновления', text)
        self.assertIn('08-12 23:59', text)
        self.assertNotIn('Минимальные цены', text)

    def test_future_day_is_not_called_old_or_fresh(self):
        self.assertEqual(snapshot('🔄 10-12 00:01')['sources'][0]['freshness']['status'], 'NOT_TODAY')

    def test_missing_and_invalid_marker_are_not_success(self):
        for marker, wanted in [('price_other', 'MISSING'), ('🔄 09/12 08:00', 'INVALID'),
                               ('🔄 31-02 08:00', 'INVALID'), ('🔄 09-12 25:00', 'INVALID')]:
            with self.subTest(marker=marker):
                self.assertEqual(snapshot(marker)['sources'][0]['freshness']['status'], wanted)
                self.assertTrue(RUNTIME.render(snapshot(marker)))

    def test_future_clock_time_is_not_confirmed(self):
        self.assertEqual(snapshot('🔄 09-12 08:31')['sources'][0]['freshness']['status'], 'FUTURE_TIME')

    def test_minute_rollover_during_read_is_not_a_false_future_time(self):
        class Clock(datetime):
            calls = 0
            @classmethod
            def now(cls, tz=None):
                cls.calls += 1
                return cls.fromisoformat('2026-12-09T08:' + ('30' if cls.calls == 1 else '31') + ':00+03:00')
        def get(path, params):
            if '/values/' in path:
                return {'values': [['id_market', 'id_shop', 'price', 'price_disc_min', '🔄 09-12 08:31']]}
            return {'spreadsheetId': 'x' * 24,
                    'sheets': [{'properties': {'sheetId': 0, 'title': 'product_price'}}]}
        with tempfile.TemporaryDirectory() as tmp, patch.object(RUNTIME, 'datetime', Clock):
            doc = RUNTIME.collect(Path(tmp) / 'run.json', config(), lambda: get)
        self.assertEqual(doc['sources'][0]['freshness']['status'], 'OK')
        self.assertIn('08:31:00', doc['sources'][0]['freshness']['checked_at'])

    def test_literal_moscow_time_is_not_shifted_by_workbook_timezone(self):
        self.assertEqual(snapshot('09-12 08:30')['sources'][0]['freshness']['status'], 'OK')

    def test_new_year_and_leap_day_without_inventing_source_year(self):
        src = config()['sources'][0]
        for raw, when, wanted in [('🔄 31-12 23:59', '2027-01-01T08:30:00+03:00', 'NOT_TODAY'),
                                  ('🔄 01-01 08:00', '2027-01-01T08:30:00+03:00', 'OK'),
                                  ('🔄 29-02 08:00', '2028-02-29T08:30:00+03:00', 'OK')]:
            with self.subTest(raw=raw):
                got = checks.header_freshness(src, [[raw]], datetime.fromisoformat(when))
                self.assertEqual(got['status'], wanted)
                self.assertNotIn('updated_at', got)

    def test_lost_freshness_cannot_turn_into_silent_success(self):
        doc = snapshot()
        del doc['sources'][0]['freshness']
        with self.assertRaises(ValueError):
            RUNTIME.render(doc)

    def test_read_failure_keeps_freshness_unknown(self):
        cfg = config()
        doc = document()
        doc['registry'] = cfg
        doc['sources'] = [RUNTIME.failed(cfg['sources'][0], 'HTTP_403')]
        self.assertEqual(doc['sources'][0]['freshness']['status'], 'UNKNOWN')
        self.assertIsNone(doc['sources'][0]['freshness']['raw'])
        self.assertIn('не проверены', '\n'.join(RUNTIME.render(doc)))

    def test_freshness_is_revalidated_not_trusted(self):
        doc = snapshot('🔄 08-12 23:59')
        doc['sources'][0]['freshness']['status'] = 'OK'
        with self.assertRaises(ValueError):
            RUNTIME.render(doc)

    def test_check_count_is_13_and_old_receipts_stay_compatible(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            doc = snapshot()
            RUNTIME.atomic(root / 'runs/2026-12-09.json', doc)
            api = Mock(side_effect=AssertionError('healthy never sends'))
            RUNTIME.notify(root / 'deliveries/2026-12-09.json', doc, api)
            self.assertEqual(RUNTIME.verify(root, '2026-12-09')['metrics'], 13)
            api.assert_not_called()
        RUNTIME.validate_document(document())


if __name__ == '__main__':
    unittest.main()

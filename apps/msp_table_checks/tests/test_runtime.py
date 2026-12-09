import copy
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import checks


def registry():
    return {
        'schema': 1, 'rule': 'MSP_TABLE_METRIC_PRESENCE_V1',
        'destination': {'chat_id': -1002485321031, 'thread_id': 1214},
        'sources': [{
            'id': 'prices', 'book': 'x' * 24, 'gid': 0, 'tab': 'product_price',
            'label': 'Цены, комиссии / product_price', 'group_columns': ['id_market', 'id_shop'],
            'scopes': [{'market': mp, 'shop': shop, 'market_name': mp, 'shop_name': shop}
                       for mp in ('wb', 'oz') for shop in ('ultra', 'laser', 'novok')],
            'metrics': [{'id': 'price', 'field': 'price', 'label': 'Цены', 'min_values': 2},
                        {'id': 'minimum', 'field': 'price_disc_min', 'label': 'Минимальные цены', 'min_values': 2}],
        }],
    }


def document(missing=False):
    cfg = registry()
    rows = [['id_market', 'id_shop', 'price', 'price_disc_min']]
    for scope in cfg['sources'][0]['scopes']:
        rows += [[scope['market'], scope['shop'], 10, 5], [scope['market'], scope['shop'], 20, 6]]
    if missing:
        rows[1][3] = rows[2][3] = ''
    return {'rule': cfg['rule'], 'day': '2026-12-09', 'checked_at': '2026-12-09T08:30:00+03:00',
            'stage': 'COMPLETE', 'registry': cfg, 'sources': [checks.assess(cfg['sources'][0], rows)]}


class RuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = ROOT / 'runtime.py'
        if not path.exists():
            return
        spec = importlib.util.spec_from_file_location('table_checks_runtime', path)
        cls.runtime = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.runtime)

    def require_runtime(self):
        self.assertTrue(hasattr(self, 'runtime'), 'daily runtime is not implemented')
        return self.runtime

    def test_healthy_day_is_persisted_without_any_telegram_call(self):
        rt = self.require_runtime()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'delivery.json'
            api = Mock(side_effect=AssertionError('healthy run must never call Telegram'))
            result = rt.notify(path, document(), api)
            self.assertEqual(result['status'], 'SILENT_OK')
            self.assertTrue(path.exists())
            self.assertEqual(rt.render(document()), [])
            api.assert_not_called()

    def test_only_problem_metric_and_scope_are_rendered(self):
        rt = self.require_runtime()
        text = '\n'.join(rt.render(document(True)))
        self.assertIn('Минимальные цены', text)
        self.assertIn('ultra', text)
        self.assertNotIn('laser', text)
        self.assertNotIn('novok', text)
        self.assertNotIn('✅', text)
        self.assertIn('нет данных', text)

    def test_sending_claim_precedes_network_and_repeat_is_not_sent(self):
        rt = self.require_runtime()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'delivery.json'
            calls = []
            def api(method, payload):
                calls.append(method)
                saved = json.loads(path.read_text())
                if method == 'sendMessage':
                    self.assertEqual(saved['parts'][0]['status'], 'SENDING')
                else:
                    self.assertEqual(saved['parts'][0]['status'], 'ACCEPTED')
                return {'message_id': 123, 'chat': {'id': -1002485321031},
                        'message_thread_id': 1214, 'text': payload['text']}
            result = rt.notify(path, document(True), api)
            self.assertEqual(result['status'], 'SENT')
            rt.notify(path, document(True), api)
            self.assertEqual(calls, ['sendMessage', 'editMessageText'])

    def test_unknown_send_is_never_replayed(self):
        rt = self.require_runtime()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'delivery.json'
            api = Mock(side_effect=TimeoutError())
            first = rt.notify(path, document(True), api)
            self.assertEqual(first['status'], 'UNCERTAIN')
            self.assertEqual(rt.notify(path, document(True), api)['status'], 'UNCERTAIN')
            self.assertEqual(api.call_count, 1)

    def test_unavailable_source_records_every_metric_as_unknown_not_zero(self):
        rt = self.require_runtime()
        doc = document()
        doc['sources'] = [rt.failed(doc['registry']['sources'][0], 'HTTP_403')]
        self.assertEqual(len(doc['sources'][0]['items']), 12)
        self.assertTrue(all(x['status'] == 'UNKNOWN' and x['count'] is None
                            for x in doc['sources'][0]['items']))
        text = '\n'.join(rt.render(doc))
        self.assertIn('не проверены', text)
        self.assertNotIn('нет данных', text)

    def test_lost_metric_cannot_become_silent_success(self):
        rt = self.require_runtime()
        doc = document()
        doc['sources'][0]['items'].pop()
        with self.assertRaises(ValueError):
            rt.render(doc)

    def test_large_reports_keep_every_failure_and_telegram_limit(self):
        rt = self.require_runtime()
        doc = document()
        prototype = copy.deepcopy(doc['registry']['sources'][0])
        doc['registry']['sources'] = []
        doc['sources'] = []
        for i in range(120):
            source = copy.deepcopy(prototype)
            source['id'] = 'source-' + str(i)
            source['label'] = 'Уникальная таблица №' + str(i)
            doc['registry']['sources'].append(source)
            doc['sources'].append(rt.failed(source, 'HTTP_403'))
        parts = rt.render(doc)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(text.encode('utf-16-le')) // 2 <= 3800 for text in parts))
        text = '\n'.join(parts)
        self.assertEqual(text.count('⚠️'), 120)
        for source in doc['registry']['sources']:
            self.assertIn('«' + source['label'] + '»', text)

    def test_collection_is_cached_without_second_google_read(self):
        rt = self.require_runtime()
        cfg = registry()
        rows = [['id_market', 'id_shop', 'price', 'price_disc_min'],
                ['wb', 'ultra', 10, 5], ['wb', 'ultra', 20, 6]]
        def get(path, params):
            if '/values/' in path:
                return {'values': rows}
            return {'spreadsheetId': 'x' * 24,
                    'sheets': [{'properties': {'sheetId': 0, 'title': 'product_price'}}]}
        factory = Mock(return_value=get)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'run.json'
            now = datetime.fromisoformat('2026-12-09T08:30:00+03:00')
            one = rt.collect(path, cfg, factory, now=now)
            two = rt.collect(path, cfg, factory, now=now)
            self.assertEqual(one, two)
            self.assertEqual(factory.call_count, 1)

    def test_auth_failure_does_not_turn_into_missing_prices(self):
        rt = self.require_runtime()
        with tempfile.TemporaryDirectory() as tmp:
            factory = Mock(side_effect=RuntimeError('sensitive provider detail'))
            result = rt.collect(Path(tmp) / 'run.json', registry(), factory,
                                now=datetime.fromisoformat('2026-12-09T08:30:00+03:00'))
            self.assertEqual(result['sources'][0]['code'], 'AUTH')
            self.assertEqual(len(result['sources'][0]['items']), 12)
            self.assertNotIn('sensitive', json.dumps(result))

    def test_interrupted_collection_keeps_unknown_and_does_not_repeat_network(self):
        rt = self.require_runtime()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'run.json'
            now = datetime.fromisoformat('2026-12-09T08:30:00+03:00')
            with self.assertRaises(KeyboardInterrupt):
                rt.collect(path, registry(), lambda: Mock(side_effect=KeyboardInterrupt()), now=now)
            factory = Mock(side_effect=AssertionError('no repeat after interrupted daily read'))
            result = rt.collect(path, registry(), factory, now=now)
            self.assertTrue(result['interrupted'])
            self.assertEqual(result['sources'][0]['code'], 'INTERRUPTED')
            factory.assert_not_called()

    def test_wrong_day_saved_result_is_rejected_before_delivery(self):
        rt = self.require_runtime()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'run.json'
            rt.atomic(path, document())
            with self.assertRaises(ValueError):
                rt.collect(path, registry(), Mock(),
                           now=datetime.fromisoformat('2026-12-10T08:30:00+03:00'))


class NumericTests(unittest.TestCase):
    def test_invalid_prices_are_not_present(self):
        for value in (None, '', ' ', 0, -2, True, False, '#N/A', 'NaN', 'Infinity', float('nan')):
            with self.subTest(value=value):
                self.assertFalse(checks.positive(value))
        for value in (1, 1.5, '2', '1 234,50'):
            self.assertTrue(checks.positive(value))

    def test_duplicate_required_header_is_not_a_zero(self):
        with self.assertRaises(checks.InvalidSource):
            checks.assess(registry()['sources'][0], [['id_market', 'id_shop', 'price', 'price', 'price_disc_min']])

    def test_missing_cabinet_produces_two_missing_metrics(self):
        result = checks.assess(registry()['sources'][0], [['id_market', 'id_shop', 'price', 'price_disc_min']])
        self.assertEqual(len(result['items']), 12)
        self.assertTrue(all(x['status'] == 'MISSING' and x['count'] == 0 for x in result['items']))

    def test_headers_are_matched_by_name_not_position(self):
        result = checks.assess(registry()['sources'][0], [
            ['price_disc_min', 'id_shop', 'extra', 'price', 'id_market'],
            [1, 'ultra', '', 3, 'wb'], [2, 'ultra', '', 4, 'wb']])
        self.assertEqual([x['status'] for x in result['items'][:2]], ['OK', 'OK'])


if __name__ == '__main__':
    unittest.main()

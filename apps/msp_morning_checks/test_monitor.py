import unittest
from monitor import check_block, section_catalog, outcome, documented_sections, error_status, SPECS


class AuthFailure:
    def initialize(self):
        raise RuntimeError('QRsite HTTP 401')
    def tools(self):
        raise AssertionError('must not discover after failed authorization')
    def read(self, name, arguments):
        raise AssertionError('must not call tools after failed authorization')


class Checks(unittest.TestCase):
    def test_401_is_one_auth_failure_not_nine_broken_sections(self):
        result = check_block(AuthFailure(), section_catalog(), '2026-11-30')
        self.assertEqual(result['connection']['status'], 'AUTH_401')
        self.assertEqual(len(result['sections']), 9)
        self.assertTrue(all(x['status'] == 'NOT_CHECKED' for x in result['sections']))
        self.assertFalse(result['all_functional'])

    def test_auth_denial_does_not_disclose_secrets(self):
        self.assertEqual(error_status(RuntimeError('QRsite HTTP 403 qr_supersecret')), 'ACCESS_403')
        self.assertEqual(error_status(RuntimeError('QRsite HTTP 429')), 'RATE_LIMIT_429')
        self.assertEqual(error_status(RuntimeError('QRsite HTTP 503')), 'SERVER_5XX')

    def test_catalog_additions_are_not_executed(self):
        class Reader:
            def initialize(self): pass
            def tools(self): return []
            def read(self, *args): raise AssertionError('unknown section must never execute')
        result = check_block(Reader(), ['Новый раздел'], '2026-11-30')
        self.assertEqual(result['sections'][0]['reason'], 'NEW_SECTION_NO_REVIEWED_PROBE')

    def test_every_known_read_and_write_only_visibility(self):
        calls = []
        class Reader:
            def initialize(self): pass
            def tools(self):
                return [{'name': name, 'inputSchema': {'type': 'object'}} for _, name, _ in SPECS]
            def read(self, name, arguments):
                calls.append((name, arguments))
                return {'structuredContent': {'count': 0, 'results': []}}
        result = check_block(Reader(), section_catalog(), '2026-12-01')
        self.assertEqual(len(calls), 8)
        self.assertNotIn('wb_campaign_pause', [x[0] for x in calls])
        self.assertEqual(result['sections'][0]['status'], 'VISIBLE_ONLY')
        self.assertEqual(sum(x['status'] == 'READ_OK' for x in result['sections']), 8)
        history = next(args for name, args in calls if name == 'stock_1c_history')
        self.assertEqual(history['date_from'], '2026-11-30')
        self.assertFalse(result['all_functional'])

    def test_schema_drift_blocks_call(self):
        class Reader:
            def initialize(self): pass
            def tools(self): return [{'name': 'wb_orders', 'inputSchema': {'required': ['new_required']}}]
            def read(self, *args): raise AssertionError('schema drift must block network')
        result = check_block(Reader(), ['Лента заказов wb'], '2026-11-30')
        self.assertEqual(result['sections'][0]['reason'], 'SCHEMA_OR_VALIDATOR_UNAVAILABLE')

    def test_http_200_is_not_enough(self):
        for value in ({'isError': True}, {}, {'content': []},
                      {'structuredContent': {'success': False}},
                      {'structuredContent': {'status': 'needs_input'}}):
            self.assertNotEqual(outcome(value), 'READ_OK')

    def test_valid_empty_sample_is_not_a_data_zero(self):
        self.assertEqual(outcome({'content': [{'type': 'text', 'text': '{"results": []}'}]}), 'READ_OK')

    def test_catalog_parser_uses_exact_navigation(self):
        text = 'MCP\nМаркетплейсы\nОстатки 1С\nНовый раздел\nГЗП лазер\nБольше данных'
        self.assertEqual(documented_sections(text), ['Остатки 1С', 'Новый раздел'])


if __name__ == '__main__':
    unittest.main()

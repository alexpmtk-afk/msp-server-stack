"""Offline tests: table import presence is not a live stock quantity."""
import copy
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from test_runtime import registry
from test_freshness import RUNTIME

NOW = datetime.fromisoformat('2026-12-09T08:30:00+03:00')
FIELDS = ['остаток ФБС', 'остаток ФБС 2', 'остаток ФБО']
LABELS = ['Остатки из 1С', 'Остатки в кабинетах маркетплейсов', 'Остатки на складах маркетплейсов']


def stock_source():
    return {'id': 'stock_columns', 'kind': 'column_presence', 'book': 's' * 24,
            'gid': 8, 'tab': 'stocks', 'label': 'Остатки', 'value_rule': 'nonzero_numeric',
            'metrics': [{'id': key, 'field': field, 'label': label, 'min_values': 1}
                        for key, field, label in zip(('own_1c', 'seller_cabinets', 'marketplace_fbo'), FIELDS, LABELS)]}


def snapshot(rows, failure=None, metadata=None):
    cfg = registry()
    cfg['sources'] = [stock_source()]
    calls = []
    def get(path, params):
        calls.append(path)
        if failure:
            raise failure
        if '/values/' in path:
            return {'values': rows}
        return metadata if metadata is not None else {'spreadsheetId': 's' * 24, 'sheets': [
            {'properties': {'sheetId': 8, 'title': 'stocks'}}]}
    with tempfile.TemporaryDirectory() as tmp:
        doc = RUNTIME.collect(Path(tmp) / 'run.json', cfg, lambda: get, now=NOW)
    return doc, calls


class StockColumnTests(unittest.TestCase):
    def test_independent_columns_and_short_zero_warning(self):
        doc, calls = snapshot([FIELDS, [1, 0, 3], [None, 0, 0]])
        self.assertEqual(len(calls), 2)
        self.assertEqual([x['status'] for x in doc['sources'][0]['items']], ['OK', 'MISSING', 'OK'])
        self.assertEqual(RUNTIME.render(doc), [
            'Проверка таблиц\n09.12.2026 08:30 МСК\n\nОстатки\n'
            'Остатки в кабинетах маркетплейсов — в таблице только нули'])

    def test_any_nonzero_numeric_value_is_presence_not_a_quantity_assessment(self):
        for value in (1, -1, 0.5, '1 234', '0,5', ' -2 '):
            with self.subTest(value=value):
                doc, _ = snapshot([FIELDS, [value, value, value], [None, '#REF!', 0]])
                self.assertEqual([r['count'] for r in doc['sources'][0]['items']], [1, 1, 1])
                self.assertEqual(RUNTIME.render(doc), [])

    def test_only_zero_blank_errors_and_bools_are_not_success(self):
        for value in (0, -0.0, '0', None, '', '  ', '#N/A', False, True, 'NaN', 'Infinity'):
            with self.subTest(value=value):
                doc, _ = snapshot([FIELDS, [value, value, value]])
                self.assertTrue(all(r['status'] == 'MISSING' for r in doc['sources'][0]['items']))
                self.assertEqual(len(RUNTIME.render(doc)), 1)

    def test_bad_values_and_empty_columns_are_reported_without_claiming_physical_zero(self):
        doc, _ = snapshot([FIELDS, ['#REF!', None, 2]])
        text = RUNTIME.render(doc)[0]
        self.assertIn('Остатки из 1С — в таблице нет ненулевых числовых данных', text)
        self.assertIn('Остатки в кабинетах маркетплейсов — в таблице нет ненулевых числовых данных', text)
        self.assertNotIn('0 шт.', text)
        self.assertNotIn(LABELS[2], text)

    def test_field_order_extra_fields_and_partial_headers_are_independent(self):
        doc, _ = snapshot([['other', FIELDS[2], FIELDS[0]], ['x', 4, 5]])
        self.assertEqual([r['status'] for r in doc['sources'][0]['items']], ['OK', 'UNKNOWN', 'OK'])
        self.assertIn('не удалось проверить столбец', RUNTIME.render(doc)[0])
        doc, _ = snapshot([[FIELDS[0], FIELDS[1], FIELDS[1], FIELDS[2]], [5, 6, 6, 7]])
        self.assertEqual([r['status'] for r in doc['sources'][0]['items']], ['OK', 'UNKNOWN', 'OK'])

    def test_empty_source_and_read_failure_never_become_zero(self):
        for rows, failure in (([], None), ([FIELDS], None), ([], TimeoutError())):
            doc, _ = snapshot(rows, failure)
            self.assertTrue(RUNTIME.render(doc))
            if failure or not rows:
                self.assertTrue(all(r['count'] is None for r in doc['sources'][0]['items']))
                self.assertIn('не удалось проверить', RUNTIME.render(doc)[0])

    def test_foreign_sheet_is_rejected_before_values(self):
        doc, calls = snapshot([FIELDS, [1, 2, 3]], metadata={'spreadsheetId': 'foreign', 'sheets': []})
        self.assertEqual(len(calls), 1)
        self.assertEqual(doc['sources'][0]['code'], 'TAB')
        self.assertTrue(all(r['status'] == 'UNKNOWN' for r in doc['sources'][0]['items']))

    def test_tampered_result_and_evidence_coverage_are_rejected(self):
        original, _ = snapshot([FIELDS, [1, 0, 3]])
        for mutation in ('lost', 'status', 'count', 'metric_id', 'field', 'column_values'):
            doc = copy.deepcopy(original)
            source = doc['sources'][0]
            if mutation == 'lost':
                source['items'].pop()
            elif mutation == 'column_values':
                del source['evidence']['column_values']['own_1c']
            else:
                source['items'][1][mutation] = {'status': 'OK', 'count': 1, 'metric_id': 'foreign', 'field': 'foreign'}[mutation]
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                RUNTIME.render(doc)

    def test_healthy_silent_and_cached_receipt_does_not_send_or_reread(self):
        doc, _ = snapshot([FIELDS, [1, 2, 3]])
        api = Mock(side_effect=AssertionError('No Telegram allowed'))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            RUNTIME.atomic(root / 'runs/2026-12-09.json', doc)
            receipt = RUNTIME.notify(root / 'deliveries/2026-12-09.json', doc, api)
            self.assertEqual(receipt['status'], 'SILENT_OK')
            self.assertEqual(RUNTIME.verify(root, '2026-12-09')['metrics'], 3)
            factory = Mock(side_effect=AssertionError('No source reread'))
            RUNTIME.collect(root / 'runs/2026-12-09.json', doc['registry'], factory, now=NOW)
            RUNTIME.notify(root / 'deliveries/2026-12-09.json', doc, api)
            api.assert_not_called()
            factory.assert_not_called()

    def test_combined_document_has_twenty_three_checks_and_only_stock_problem(self):
        from test_monthly_reports import snapshot as financial_snapshot
        from test_latest_dates import snapshot as date_snapshot
        from test_runtime import document
        from test_freshness import FRESH
        doc = document()
        doc['registry']['sources'][0]['freshness'] = copy.deepcopy(FRESH)
        doc['sources'][0]['freshness'] = RUNTIME.checks.freshness_value(
            doc['registry']['sources'][0], '🔄 09-12 08:20', 5, NOW)
        for grouped in (False, True):
            rows = ([['datedoc', 'nameblock']] + [['2026-12-09', shop] for shop in
                    ('ultra', 'laser', 'novok')]) if grouped else [['datedoc'], ['2026-12-09']]
            part, _ = date_snapshot(rows, grouped)
            doc['registry']['sources'] += part['registry']['sources']
            doc['sources'] += part['sources']
        part, _ = financial_snapshot([['market_article', 'Артикул', 'ноя.26'], ['x', 'y', 0]],
                                     scopes=('ultra', 'laser', 'novok'))
        doc['registry']['sources'] += part['registry']['sources']
        doc['sources'] += part['sources']
        part, _ = snapshot([FIELDS, [1, 0, 2]])
        doc['registry']['sources'] += part['registry']['sources']
        doc['sources'] += part['sources']
        self.assertEqual(sum(len(s['items']) + ('freshness' in s) for s in doc['sources']), 23)
        self.assertEqual(RUNTIME.render(doc), [
            'Проверка таблиц\n09.12.2026 08:30 МСК\n\nОстатки\n'
            'Остатки в кабинетах маркетплейсов — в таблице только нули'])


if __name__ == '__main__':
    unittest.main()

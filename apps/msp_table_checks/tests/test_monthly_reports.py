"""Offline Ozon monthly checks. All book identifiers below are synthetic."""
import copy
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from test_runtime import registry
from test_freshness import RUNTIME

NOW = datetime.fromisoformat('2026-12-09T08:30:00+03:00')


def monthly_source(scope='ultra'):
    return {'id': 'oz_report_' + scope, 'kind': 'monthly_report',
            'book': 'm' * 24, 'gid': {'ultra': 1, 'laser': 2, 'novok': 3}[scope],
            'tab': 'OZ' + scope, 'label': 'Отчёт ' + scope,
            'scope_id': scope, 'scope_label': 'Юрлицо ' + scope,
            'start_day': 4, 'timezone': 'Europe/Moscow',
            'expected_month': 'previous_calendar_month',
            'identity_fields': ['market_article', 'Артикул']}


def snapshot(rows, now=NOW, scopes=('ultra',), failure=None, metadata=None, locale: object = 'ru_RU'):
    cfg = registry()
    cfg['sources'] = [monthly_source(scope) for scope in scopes]
    calls = []
    def get(path, params):
        calls.append((path, params))
        if failure:
            raise failure
        if '/values/' in path:
            return {'values': rows}
        return metadata if metadata is not None else {
            'spreadsheetId': 'm' * 24, 'properties': {'locale': locale},
            'sheets': [{'properties': {'sheetId': s['gid'], 'title': s['tab']}}
                       for s in cfg['sources']]}
    with tempfile.TemporaryDirectory() as tmp:
        doc = RUNTIME.collect(Path(tmp) / 'run.json', cfg, lambda: get, now=now)
    return doc, calls


class MonthlyReportsTests(unittest.TestCase):
    def test_tab_cannot_be_attributed_to_another_cabinet(self):
        cfg = registry()
        source = monthly_source('laser')
        source['tab'] = 'OZultra'
        cfg['sources'] = [source]
        with self.assertRaises(ValueError):
            RUNTIME.checks.validate(cfg)

    def test_numeric_zero_under_last_month_before_technical_marker_is_quiet(self):
        doc, calls = snapshot([['market_article', 'Артикул', 'окт.26', 'ноя.26',
                                '🔄 09-12 11:41'], ['sku', 'seller', 12, 0]])
        item = doc['sources'][0]['items'][0]
        self.assertEqual(item['status'], 'OK')
        self.assertEqual(item['expected_month'], '2026-11')
        self.assertEqual(item['latest_month'], '2026-11')
        self.assertEqual(item['latest_column_1based'], 4)
        self.assertEqual(item['stats']['numeric'], 1)
        self.assertEqual(RUNTIME.render(doc), [])
        self.assertIn('properties(locale)', calls[0][1]['fields'])
        self.assertEqual(calls[1][1], {'valueRenderOption': 'UNFORMATTED_VALUE'})

    def test_days_one_to_three_are_not_due_without_auth_or_get(self):
        for day in (1, 2, 3):
            now = NOW.replace(day=day)
            cfg = registry()
            cfg['sources'] = [monthly_source(scope) for scope in ('ultra', 'laser', 'novok')]
            factory = Mock(side_effect=AssertionError('No auth on NOT_DUE'))
            with tempfile.TemporaryDirectory() as tmp:
                doc = RUNTIME.collect(Path(tmp) / 'run.json', cfg, factory, now=now)
            self.assertEqual([s['items'][0]['status'] for s in doc['sources']], ['NOT_DUE'] * 3)
            self.assertEqual(RUNTIME.render(doc), [])
            factory.assert_not_called()

    def test_fourth_day_is_due_and_missing_previous_month_is_short_problem(self):
        doc, calls = snapshot([['market_article', 'Артикул', 'окт.26'], ['a', 'b', 0]],
                              now=NOW.replace(day=4))
        self.assertEqual(len(calls), 2)
        self.assertEqual(doc['sources'][0]['items'][0]['status'], 'MISSING')
        self.assertEqual(RUNTIME.render(doc), [
            'Проверка таблиц\n04.12.2026 08:30 МСК\n\n'
            'Финансовый отчёт Ozon\nЮрлицо ultra — не получен за 11.2026'])

    def test_january_rollover_has_previous_december_and_year(self):
        doc, _ = snapshot([['Артикул', 'дек.26', 'market_article'], ['a', -10]],
                          now=datetime.fromisoformat('2027-01-04T08:30:00+03:00'))
        item = doc['sources'][0]['items'][0]
        self.assertEqual((item['expected_month'], item['status']), ('2026-12', 'OK'))
        self.assertEqual(RUNTIME.render(doc), [])

    def test_only_rightmost_physical_month_counts_not_maximum_month(self):
        doc, _ = snapshot([['market_article', 'Артикул', 'ноя.26', 'окт.26'],
                           ['a', 'b', 8, 0]])
        item = doc['sources'][0]['items'][0]
        self.assertEqual((item['latest_month'], item['latest_column_1based']), ('2026-10', 4))
        self.assertEqual(item['status'], 'UNKNOWN')
        self.assertNotIn('не получен', RUNTIME.render(doc)[0])

    def test_duplicate_expected_future_or_unknown_header_is_structural_unknown(self):
        for months in (['ноя.26', 'ноябрь 2026'], ['ноя.26', 'дек.26'],
                       ['дек.26'], ['ноя.26', '13.26'], ['ноя.26', 'прибыль2026'],
                       ['ноя.26', '11'], ['ноя.26', '2026'], ['ноя.26', '🔄 40-12 11:41'],
                       ['ноя.26', 'ноябрь'], []):
            with self.subTest(months=months):
                doc, _ = snapshot([['market_article', 'Артикул'] + months,
                                   ['a', 'b'] + [0] * len(months)])
                self.assertEqual(doc['sources'][0]['items'][0]['status'], 'UNKNOWN')
                self.assertIn('не удалось проверить отчёт за 11.2026', RUNTIME.render(doc)[0])
                self.assertNotIn('не получен', RUNTIME.render(doc)[0])

    def test_unordered_historical_months_do_not_require_chronological_sort(self):
        doc, _ = snapshot([['окт.26', 'market_article', 'сент.26', '', 'Артикул', 'ноя.26',
                            '09-12 11:41'], [3, 'a', 2, '', 'b', -5]])
        self.assertEqual(doc['sources'][0]['items'][0]['status'], 'OK')
        self.assertEqual(doc['sources'][0]['items'][0]['latest_column_1based'], 6)

    def test_blank_expected_column_missing_but_errors_unknown_and_zero_present(self):
        for values, status in [([], 'MISSING'), ([None, '', ' '], 'MISSING'),
                               (['#N/A', '#REF!'], 'UNKNOWN'), ([False, True], 'UNKNOWN'),
                               ([0], 'OK'), ([-20], 'OK'), (['0'], 'OK'),
                               ([None, '#VALUE!', 0], 'OK')]:
            with self.subTest(values=values):
                doc, _ = snapshot([['market_article', 'Артикул', 'ноя.26']] +
                                   [['a', 'b', value] for value in values])
                item = doc['sources'][0]['items'][0]
                self.assertEqual(item['status'], status)
                self.assertEqual(sum(item['stats'][key] for key in ('numeric', 'blank', 'invalid')),
                                 len(values))
                self.assertEqual(bool(RUNTIME.render(doc)), status != 'OK')

    def test_schema_or_identity_header_errors_are_unknown(self):
        for rows in (None, [], [['Артикул', 'ноя.26'], ['b', 0]],
                     [['market_article', 'Артикул', 'Артикул', 'ноя.26']],
                     [{'market_article': 'a'}], [['market_article', 'Артикул', 'ноя.26'], {}]):
            with self.subTest(rows=rows):
                doc, _ = snapshot(rows)
                self.assertEqual(doc['sources'][0]['items'][0]['status'], 'UNKNOWN')
                self.assertIn('не удалось проверить', RUNTIME.render(doc)[0])

    def test_named_numeric_and_serial_month_formats_use_canonical_parser(self):
        formats = ('ноя.26', 'нояб26', 'Nov2026', 'November 2026', '2026ноябрь',
                   'ноябрь 2026', 'ноября 2026', '11.2026', '2026-11', '11/2026',
                   '11.26', '01.11.2026', '2026-11-30', 46327,
                   '  НОЯ.\u00a026  ', 'November\u00a0 2026', '30 ноября 2026')
        for value in formats:
            with self.subTest(value=value):
                doc, _ = snapshot([['market_article', value, 'Артикул'], ['a', 0, 'b']])
                self.assertEqual(doc['sources'][0]['items'][0]['status'], 'OK')
                self.assertEqual(doc['sources'][0]['items'][0]['latest_month'], '2026-11')
                self.assertEqual(RUNTIME.render(doc), [])

    def test_locale_resolves_full_numeric_dates_without_timezone_shift(self):
        for locale, value, wanted in [('ru_RU', '01/11/2026', 'OK'),
                                      ('en_US', '11/01/2026', 'OK'),
                                      ('en_US', '01/11/2026', 'MISSING'),
                                      ('ru_RU', 46327, 'OK')]:
            with self.subTest(locale=locale, value=value):
                doc, _ = snapshot([['market_article', 'Артикул', value], ['a', 'b', 0]], locale=locale)
                self.assertEqual(doc['sources'][0]['items'][0]['status'], wanted)
                self.assertEqual(doc['sources'][0]['evidence']['locale'], locale)

    def test_missing_or_malformed_locale_is_unknown_not_inferred(self):
        for locale in (None, '', 123, {}):
            with self.subTest(locale=locale):
                doc, _ = snapshot([['market_article', 'Артикул', '01/11/2026'], ['a', 'b', 0]],
                                  locale=locale)
                self.assertEqual(doc['sources'][0]['items'][0]['status'], 'UNKNOWN')
                self.assertIn('не удалось проверить', RUNTIME.render(doc)[0])

    def test_tampered_items_status_month_column_stats_or_missing_evidence_block_render(self):
        original, _ = snapshot([['market_article', 'Артикул', 'ноя.26'], ['a', 'b', 0]])
        for key, value in [('status', 'MISSING'), ('expected_month', '2026-10'),
                           ('latest_month', '2026-10'), ('latest_column_1based', 2),
                           ('latest_column_1based', True), ('scope_id', 'laser'), ('label', 'other'),
                           ('stats', {'numeric': True, 'blank': 0, 'invalid': 0, 'rows': 1}),
                           ('checked_at', '2026-12-08T08:30:00+03:00'),
                           ('checked_at', '2026-12-09T08:29:00+03:00'),
                           ('checked_at', '2026-12-09T08:30:00')]:
            with self.subTest(key=key, value=value):
                doc = copy.deepcopy(original)
                doc['sources'][0]['items'][0][key] = value
                with self.assertRaises(ValueError):
                    RUNTIME.render(doc)
        for key in ('expected_month', 'stats', 'status', 'latest_column_1based'):
            doc = copy.deepcopy(original)
            del doc['sources'][0]['items'][0][key]
            with self.assertRaises(ValueError):
                RUNTIME.render(doc)
        for mutation in ('lost', 'duplicate', 'no_evidence', 'rows_read', 'columns', 'stats'):
            with self.subTest(mutation=mutation):
                doc = copy.deepcopy(original)
                source = doc['sources'][0]
                if mutation == 'lost':
                    source['items'] = []
                elif mutation == 'duplicate':
                    source['items'] *= 2
                elif mutation == 'no_evidence':
                    del source['evidence']
                elif mutation == 'rows_read':
                    source['rows_read'] = True
                elif mutation == 'columns':
                    source['columns'][0]['column_1based'] = 1
                else:
                    source['items'][0]['stats']['numeric'] = 0
                with self.assertRaises(ValueError):
                    RUNTIME.render(doc)

    def test_not_due_code_cannot_hide_a_due_failure_or_read_ok_before_fourth(self):
        doc, _ = snapshot([], failure=TimeoutError())
        doc['sources'][0]['code'] = 'NOT_DUE'
        with self.assertRaises(ValueError):
            RUNTIME.render(doc)
        doc, _ = snapshot([['market_article', 'Артикул', 'ноя.26'], ['a', 'b', 0]])
        doc['day'] = '2026-12-03'
        doc['checked_at'] = '2026-12-03T08:30:00+03:00'
        doc['sources'][0]['items'][0]['checked_at'] = doc['checked_at']
        with self.assertRaises(ValueError):
            RUNTIME.render(doc)

    def test_failed_result_codes_and_identity_cannot_be_forged_as_silent(self):
        original, _ = snapshot([], failure=OSError())
        for key, value in [('code', 'ARBITRARY'), ('code', 'READ_OK'), ('tab', 'other'),
                           ('source_id', 'foreign')]:
            doc = copy.deepcopy(original)
            doc['sources'][0][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                RUNTIME.render(doc)
        original['sources'][0]['items'][0]['status'] = 'OK'
        with self.assertRaises(ValueError):
            RUNTIME.render(original)

    def test_metadata_transport_and_auth_failures_preserve_all_three_unknown(self):
        rows = [['market_article', 'Артикул', 'ноя.26'], ['a', 'b', 0]]
        for metadata in ({'spreadsheetId': 'foreign'},
                         {'spreadsheetId': 'm' * 24, 'sheets': []},
                         {'spreadsheetId': 'm' * 24, 'sheets': 'bad'},
                         {'spreadsheetId': 'm' * 24, 'sheets': [
                             {'properties': {'sheetId': 1, 'title': 'renamed'}}]},
                         {'spreadsheetId': 'm' * 24, 'properties': {}, 'sheets': [
                             {'properties': {'sheetId': 1, 'title': 'OZultra'}}]}):
            with self.subTest(metadata=metadata):
                doc, _ = snapshot(rows, metadata=metadata, scopes=('ultra', 'laser', 'novok'))
                self.assertEqual([s['items'][0]['status'] for s in doc['sources']], ['UNKNOWN'] * 3)
                self.assertEqual(RUNTIME.render(doc)[0].count('не удалось проверить отчёт за 11.2026'), 3)
        doc, _ = snapshot(rows, failure=TimeoutError('provider private text'),
                          scopes=('ultra', 'laser', 'novok'))
        text = RUNTIME.render(doc)[0]
        self.assertNotIn('private', text)
        self.assertNotIn('не получен', text)
        cfg = registry()
        cfg['sources'] = [monthly_source(scope) for scope in ('ultra', 'laser', 'novok')]
        with tempfile.TemporaryDirectory() as tmp:
            doc = RUNTIME.collect(Path(tmp) / 'run.json', cfg, Mock(side_effect=RuntimeError()), now=NOW)
        self.assertEqual([s['code'] for s in doc['sources']], ['AUTH'] * 3)
        self.assertEqual(RUNTIME.render(doc)[0].count('не удалось проверить'), 3)

    def test_three_cabinets_independent_partial_success_and_missing_one_source_blocks(self):
        documents = [snapshot([['market_article', 'Артикул', month], ['a', 'b', value]],
                              scopes=(scope,))[0] for scope, month, value in
                     [('ultra', 'ноя.26', 0), ('laser', 'окт.26', 5), ('novok', 'ноя.26', '#N/A')]]
        doc = documents[0]
        for more in documents[1:]:
            doc['registry']['sources'] += more['registry']['sources']
            doc['sources'] += more['sources']
        self.assertEqual([s['items'][0]['status'] for s in doc['sources']], ['OK', 'MISSING', 'UNKNOWN'])
        text = RUNTIME.render(doc)[0]
        self.assertEqual(text.count('Финансовый отчёт Ozon'), 1)
        self.assertNotIn('ultra', text)
        self.assertIn('Юрлицо laser — не получен за 11.2026', text)
        self.assertIn('Юрлицо novok — не удалось проверить отчёт за 11.2026', text)
        doc['sources'].pop()
        with self.assertRaises(ValueError):
            RUNTIME.render(doc)

    def test_each_due_day_rechecks_and_warns_until_data_arrives_without_month_cache(self):
        cfg = registry()
        cfg['sources'] = [monthly_source()]
        calls = []
        day_rows = []
        def get(path, params):
            calls.append(path)
            if '/values/' in path:
                return {'values': day_rows}
            return {'spreadsheetId': 'm' * 24, 'properties': {'locale': 'ru_RU'},
                    'sheets': [{'properties': {'sheetId': 1, 'title': 'OZultra'}}]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for day, month, status in [(4, 'окт.26', 'MISSING'), (5, 'окт.26', 'MISSING'),
                                       (6, 'ноя.26', 'OK'), (7, 'окт.26', 'MISSING')]:
                day_rows = [['market_article', 'Артикул', month], ['a', 'b', 0]]
                now = NOW.replace(day=day)
                doc = RUNTIME.collect(root / (str(day) + '.json'), cfg, lambda: get, now=now)
                self.assertEqual(doc['sources'][0]['items'][0]['status'], status)
                self.assertEqual(bool(RUNTIME.render(doc)), status == 'MISSING')
            self.assertEqual(len(calls), 8)

    def test_same_day_cache_and_old_receipts_do_not_read_or_replay(self):
        doc, _ = snapshot([['market_article', 'Артикул', 'окт.26'], ['a', 'b', 0]])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / 'run.json'
            RUNTIME.atomic(path, doc)
            factory = Mock(side_effect=AssertionError('No repeated read'))
            self.assertEqual(RUNTIME.collect(path, doc['registry'], factory, now=NOW), doc)
            factory.assert_not_called()
            api = Mock(side_effect=AssertionError('No replay'))
            for status in ('SENDING', 'UNCERTAIN', 'SENT'):
                receipt = {'source_sha256': RUNTIME.digest(doc),
                           'destination': doc['registry']['destination'], 'status': status}
                delivery = root / (status + '.json')
                RUNTIME.atomic(delivery, receipt)
                self.assertEqual(RUNTIME.notify(delivery, doc, api), receipt)
            api.assert_not_called()

    def test_monthly_source_config_is_strict_without_requiring_presence_fields(self):
        for key, value in [('scope_id', 'other'), ('scope_label', ''), ('scope_label', 'a\nb'),
                           ('start_day', True), ('start_day', 3), ('timezone', 'UTC'),
                           ('expected_month', 'current_month'), ('identity_fields', ['Артикул'])]:
            cfg = registry()
            cfg['sources'] = [monthly_source()]
            cfg['sources'][0][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                RUNTIME.checks.validate(cfg)
        for key in ('scope_id', 'scope_label', 'identity_fields', 'expected_month', 'start_day'):
            cfg = registry()
            cfg['sources'] = [monthly_source()]
            del cfg['sources'][0][key]
            with self.subTest(missing=key), self.assertRaises(ValueError):
                RUNTIME.checks.validate(cfg)

    def test_mixed_twenty_checks_quiet_receipt_and_legacy_archives(self):
        from test_runtime import document
        from test_freshness import FRESH
        from test_latest_dates import snapshot as latest_snapshot
        doc = document()
        presence = doc['registry']['sources'][0]
        presence['freshness'] = copy.deepcopy(FRESH)
        doc['sources'][0]['freshness'] = RUNTIME.checks.freshness_value(
            presence, '🔄 09-12 08:20', 5, NOW)
        for grouped, rows in [(False, [['datedoc'], ['2026-12-09']]),
                              (True, [['nameblock', 'datedoc'], ['ultra', '2026-12-09'],
                                      ['laser', '2026-12-09'], ['novok', '2026-12-09']])]:
            more, _ = latest_snapshot(rows, grouped)
            doc['registry']['sources'] += more['registry']['sources']
            doc['sources'] += more['sources']
        more, _ = snapshot([['market_article', 'Артикул', 'ноя.26'], ['a', 'b', 0]],
                           scopes=('ultra', 'laser', 'novok'))
        doc['registry']['sources'] += more['registry']['sources']
        doc['sources'] += more['sources']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            RUNTIME.atomic(root / 'runs/2026-12-09.json', doc)
            api = Mock(side_effect=AssertionError('No Telegram on healthy checks'))
            self.assertEqual(RUNTIME.notify(root / 'deliveries/2026-12-09.json', doc, api)['status'],
                             'SILENT_OK')
            self.assertEqual(RUNTIME.verify(root, '2026-12-09')['metrics'], 20)
            api.assert_not_called()
        # Old twelve/thirteen/seventeen and compact-SPP documents remain valid.
        for count in (12, 13, 17):
            archived = copy.deepcopy(doc)
            if count == 12:
                archived['registry']['sources'] = archived['registry']['sources'][:1]
                archived['sources'] = archived['sources'][:1]
                del archived['registry']['sources'][0]['freshness']
                del archived['sources'][0]['freshness']
            else:
                length = 1 if count == 13 else 3
                archived['registry']['sources'] = archived['registry']['sources'][:length]
                archived['sources'] = archived['sources'][:length]
            self.assertEqual(RUNTIME.render(archived), [])

    def test_other_checks_daily_auth_failure_does_not_name_finance_on_first_three_days(self):
        cfg = registry()
        cfg['sources'] += [monthly_source(scope) for scope in ('ultra', 'laser', 'novok')]
        for day in (1, 2, 3):
            with tempfile.TemporaryDirectory() as tmp:
                doc = RUNTIME.collect(Path(tmp) / 'run.json', cfg,
                                      Mock(side_effect=RuntimeError()), now=NOW.replace(day=day))
            self.assertEqual(doc['sources'][0]['code'], 'AUTH')
            self.assertEqual([s['items'][0]['status'] for s in doc['sources'][1:]], ['NOT_DUE'] * 3)
            text = '\n'.join(RUNTIME.render(doc))
            self.assertNotIn('Финансовый', text)
            self.assertNotIn('Юрлицо', text)

    def test_moscow_midnight_controls_three_four_boundary(self):
        for timestamp, status in [('2026-12-03T20:59:00+00:00', 'NOT_DUE'),
                                  ('2026-12-03T21:00:00+00:00', 'OK')]:
            doc, calls = snapshot([['market_article', 'Артикул', 'ноя.26'], ['a', 'b', 0]],
                                  now=datetime.fromisoformat(timestamp))
            self.assertEqual(doc['sources'][0]['items'][0]['status'], status)
            self.assertEqual(len(calls), 0 if status == 'NOT_DUE' else 2)
            self.assertEqual(RUNTIME.render(doc), [])

    def test_no_month_column_preserves_header_and_unknown_without_invented_measured_rows(self):
        doc, _ = snapshot([['market_article', 'Артикул', '🔄09-12 11:41'], ['a', 'b', 0]])
        result = doc['sources'][0]
        self.assertEqual(result['code'], 'READ_OK')
        self.assertEqual(result['items'][0]['status'], 'UNKNOWN')
        self.assertEqual(result['rows_read'], 1)
        self.assertEqual(result['items'][0]['stats'], {'numeric': 0, 'blank': 0, 'invalid': 0, 'rows': 0})
        self.assertEqual(result['columns'], [])
        self.assertEqual(result['evidence']['header'][-1], '🔄09-12 11:41')

    def test_bad_monthly_metadata_stops_before_values_get(self):
        doc, calls = snapshot([['market_article', 'Артикул', 'ноя.26'], ['a', 'b', 0]], locale=None)
        self.assertEqual(len(calls), 1)
        self.assertEqual(doc['sources'][0]['items'][0]['status'], 'UNKNOWN')

    def test_non_json_or_nonfinite_evidence_is_unknown_without_interrupting_day(self):
        from decimal import Decimal
        for value in (float('nan'), float('inf'), -float('inf'), Decimal('NaN')):
            with self.subTest(value=value):
                doc, _ = snapshot([['market_article', 'Артикул', 'ноя.26'], ['a', 'b', value]])
                self.assertEqual(doc['sources'][0]['items'][0]['status'], 'UNKNOWN')
                self.assertIn('не удалось проверить', RUNTIME.render(doc)[0])


if __name__ == '__main__':
    unittest.main()

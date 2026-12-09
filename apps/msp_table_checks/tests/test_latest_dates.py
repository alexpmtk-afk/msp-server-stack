"""Offline contracts for maximum source dates; no integrations are loaded."""
import copy
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from test_runtime import registry, document
from test_freshness import FRESH, RUNTIME

NOW = datetime.fromisoformat('2026-12-09T08:30:00+03:00')


def date_source(grouped=False):
    return {
        'id': 'oz_dates' if grouped else 'wb_dates', 'kind': 'latest_date',
        'book': ('o' if grouped else 'w') * 24, 'gid': 0, 'tab': 'discounts',
        'label': 'Скидка постоянного покупателя / ' + ('Ozon' if grouped else 'Wildberries'),
        'date_field': 'datedoc', 'max_age_days': 1, 'timezone': 'Europe/Moscow',
        'group_field': 'nameblock' if grouped else None,
        'scopes': ([{'id': key, 'value': key, 'label': label} for key, label in
                    [('ultra', 'ИП Дмитриева (ultra)'), ('laser', 'Лазер-мастер (laser)'),
                     ('novok', 'ИП Новокшенов (novok)')]] if grouped else
                   [{'id': 'all', 'label': 'Wildberries'}]),
    }


def snapshot(rows, grouped=False, now=NOW, failure=None):
    source = date_source(grouped)
    cfg = registry()
    cfg['sources'] = [source]
    calls = []
    def get(path, params):
        calls.append((path, params))
        if failure:
            raise failure
        if '/values/' in path:
            return {'values': rows}
        return {'spreadsheetId': source['book'], 'sheets': [
            {'properties': {'sheetId': source['gid'], 'title': source['tab']}}]}
    with tempfile.TemporaryDirectory() as tmp:
        doc = RUNTIME.collect(Path(tmp) / 'run.json', cfg, lambda: get, now=now)
    return doc, calls


def use_compact_spp(doc):
    doc['registry']['spp_message_format'] = 'compact_v1'
    for source, result in zip(doc['registry']['sources'], doc['sources']):
        source['id'] = 'oz_spp' if source['group_field'] else 'wb_spp'
        result['source_id'] = source['id']


class LatestDateTests(unittest.TestCase):
    def test_compact_wb_message_exact_owner_format(self):
        doc, _ = snapshot([['datedoc'], ['2026-11-14']])
        use_compact_spp(doc)
        self.assertEqual(RUNTIME.render(doc), [
            'Проверка таблиц\n09.12.2026 08:30 МСК\n\n'
            'Скидка постоянного покупателя\n'
            'Wildberries — последняя дата обновления: 14.11.2026'])

    def test_compact_common_heading_and_only_problematic_ozon_shops(self):
        doc, _ = snapshot([['datedoc'], ['2026-11-14']])
        oz, _ = snapshot([['nameblock', 'datedoc'], ['ultra', '2026-12-09'],
                          ['laser', '2026-12-07'], ['novok', '2026-12-09']], True)
        doc['registry']['sources'] += oz['registry']['sources']
        doc['sources'] += oz['sources']
        use_compact_spp(doc)
        text = '\n'.join(RUNTIME.render(doc))
        self.assertEqual(text.count('Скидка постоянного покупателя'), 1)
        self.assertIn('Ozon — Лазер-мастер (laser) — последняя дата обновления: 07.12.2026', text)
        self.assertNotIn('ultra', text)
        self.assertNotIn('novok', text)
        self.assertNotIn('допустимая', text)
        self.assertNotIn('устарела', text)

    def test_compact_unknown_never_invents_a_date(self):
        doc, _ = snapshot([], failure=TimeoutError())
        use_compact_spp(doc)
        self.assertTrue(RUNTIME.render(doc)[0].endswith(
            'Wildberries — последняя дата обновления: не установлена'))

    def test_explicit_iso_timezone_uses_moscow_calendar_date(self):
        doc, _ = snapshot([['datedoc'], ['2026-12-07T23:30:00Z']])
        self.assertEqual(doc['sources'][0]['items'][0]['latest_date'], '2026-12-08')
        self.assertEqual(doc['sources'][0]['items'][0]['status'], 'OK')

    def test_wholly_blank_rows_do_not_hide_a_measured_old_maximum(self):
        doc, _ = snapshot([['datedoc'], ['2026-11-14'], [], [None], ['  ']])
        item = doc['sources'][0]['items'][0]
        self.assertEqual(item['latest_date'], '2026-11-14')
        self.assertEqual(item['status'], 'STALE')
        self.assertEqual(item['invalid_dates'], 0)

    def test_wb_global_max_unsorted_duplicates_and_single_full_read(self):
        doc, calls = snapshot([['sku', 'datedoc'], ['a', '2026-12-08'],
                               ['b', '2026-12-09'], ['c', '2026-12-09'],
                               ['d', '2026-11-14']])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1][1], {'valueRenderOption': 'UNFORMATTED_VALUE'})
        result = doc['sources'][0]
        self.assertEqual(result['code'], 'READ_OK')
        self.assertEqual(len(result['items']), 1)
        item = result['items'][0]
        self.assertEqual(item['scope_id'], 'all')
        self.assertEqual(item['latest_date'], '2026-12-09')
        self.assertEqual(item['valid_dates'], 4)
        self.assertEqual(item['invalid_dates'], 0)
        self.assertEqual(item['status'], 'OK')
        self.assertEqual(RUNTIME.render(doc), [])

    def test_moscow_calendar_day_is_used_with_a_utc_clock(self):
        doc, _ = snapshot([['datedoc'], ['2026-12-09']],
                          now=datetime.fromisoformat('2026-12-08T22:30:00+00:00'))
        self.assertEqual(doc['day'], '2026-12-09')
        self.assertEqual(doc['sources'][0]['items'][0]['status'], 'OK')
        self.assertEqual(RUNTIME.render(doc), [])

    def test_ozon_three_maxima_are_independent_and_group_names_normalized(self):
        doc, _ = snapshot([['datedoc', 'nameblock', 'sku'],
                           ['2026-12-07', ' ULTRA ', 'a'],
                           ['2026-12-08', 'Ultra', 'b'],
                           ['2026-12-09', 'LASER', 'c'],
                           ['2026-11-14', 'novok', 'd'],
                           ['2027-01-01', 'unrelated', 'e'],
                           ['2026-12-01', 'laser', 'f']], True)
        items = doc['sources'][0]['items']
        self.assertEqual([(r['scope_id'], r['latest_date'], r['status']) for r in items],
                         [('ultra', '2026-12-08', 'OK'), ('laser', '2026-12-09', 'OK'),
                          ('novok', '2026-11-14', 'STALE')])
        self.assertEqual([r['valid_dates'] for r in items], [2, 2, 1])
        text = '\n'.join(RUNTIME.render(doc))
        self.assertIn('ИП Новокшенов (novok)', text)
        self.assertIn('Скидка постоянного покупателя', text)
        self.assertIn('2026-11-14', text)
        self.assertIn('2026-12-08', text)
        self.assertNotIn('laser', text)
        self.assertNotIn('ultra', text)
        self.assertNotIn('sku', text)

    def test_absent_ozon_cabinet_is_missing_not_other_cabinet_max(self):
        doc, _ = snapshot([['nameblock', 'datedoc'], ['ultra', '2026-12-09'],
                           ['laser', '2026-12-08']], True)
        items = doc['sources'][0]['items']
        self.assertEqual([r['status'] for r in items], ['OK', 'OK', 'MISSING'])
        self.assertIsNone(items[2]['latest_date'])
        self.assertEqual(items[2]['group_rows'], 0)
        self.assertEqual(items[2]['valid_dates'], 0)
        self.assertIn('даты не найдены', '\n'.join(RUNTIME.render(doc)))

    def test_today_yesterday_day_before_and_future_boundaries(self):
        for value, wanted in [('2026-12-09', 'OK'), ('2026-12-08', 'OK'),
                              ('2026-12-07', 'STALE'), ('2026-01-01', 'STALE'),
                              ('2026-12-10', 'FUTURE')]:
            with self.subTest(value=value):
                doc, _ = snapshot([['datedoc'], [value]])
                self.assertEqual(doc['sources'][0]['items'][0]['status'], wanted)
                self.assertEqual(bool(RUNTIME.render(doc)), wanted != 'OK')

    def test_numeric_google_epoch_and_complete_iso_ru_dates(self):
        for value in (46340, 46340.75, '2026-11-14', '14.11.2026',
                      '2026-11-14T20:59:00Z', '2026-11-14 08:15',
                      '14.11.2026 23:59:01', '14.11.2026 08:30'):
            with self.subTest(value=value):
                doc, _ = snapshot([['datedoc'], [value]])
                item = doc['sources'][0]['items'][0]
                self.assertEqual(item['latest_date'], '2026-11-14')
                self.assertEqual(item['valid_dates'], 1)
                self.assertEqual(item['invalid_dates'], 0)
                self.assertEqual(item['status'], 'STALE')

    def test_numeric_serial_fraction_does_not_round_into_tomorrow(self):
        doc, _ = snapshot([['datedoc'], [Decimal('46340.99999999999999999')]])
        self.assertEqual(doc['sources'][0]['items'][0]['latest_date'], '2026-11-14')

    def test_invalid_yearless_zero_bool_and_nonfinite_are_not_dates(self):
        values = [None, '', ' ', 0, -1, True, False, float('nan'), float('inf'),
                  'NaN', 'Infinity', '14.11', '09-12 08:20', '14.11.26',
                  '2026-02-30', '31.02.2026', '#N/A', 'not a date', [], {}]
        for value in values:
            with self.subTest(value=value):
                doc, _ = snapshot([['datedoc'], [value]])
                item = doc['sources'][0]['items'][0]
                self.assertIsNone(item['latest_date'])
                self.assertEqual(item['valid_dates'], 0)
                empty_row = value is None or (isinstance(value, str) and not value.strip())
                self.assertEqual(item['invalid_dates'], 0 if empty_row else 1)
                self.assertNotEqual(item['status'], 'OK')
                self.assertTrue(RUNTIME.render(doc))

    def test_fresh_max_with_invalid_dates_is_still_healthy(self):
        for value in ('2026-12-09', '2026-12-08'):
            doc, _ = snapshot([['datedoc'], [value], ['yearless 09.12'], [None], []])
            item = doc['sources'][0]['items'][0]
            self.assertEqual((item['status'], item['valid_dates'], item['invalid_dates']), ('OK', 1, 1))
            self.assertEqual(RUNTIME.render(doc), [])

    def test_old_max_with_invalid_dates_is_unknown_not_proven_stale(self):
        doc, _ = snapshot([['datedoc'], ['2026-12-07'], ['09.12']])
        item = doc['sources'][0]['items'][0]
        self.assertEqual(item['status'], 'UNKNOWN')
        self.assertEqual(item['latest_date'], '2026-12-07')
        self.assertEqual(item['invalid_dates'], 1)
        text = '\n'.join(RUNTIME.render(doc))
        self.assertIn('не проверена', text)
        self.assertNotIn('устарела', text)

    def test_future_max_is_not_masked_by_fresh_or_invalid_rows(self):
        doc, _ = snapshot([['datedoc'], ['2026-12-09'], ['2026-12-10'], ['09.12']])
        self.assertEqual(doc['sources'][0]['items'][0]['status'], 'FUTURE')

    def test_new_year_and_leap_day_use_calendar_dates(self):
        for now, value, wanted in [
                ('2027-01-01T00:01:00+03:00', '2026-12-31', 'OK'),
                ('2027-01-01T00:01:00+03:00', '2026-12-30', 'STALE'),
                ('2028-03-01T00:01:00+03:00', '29.02.2028', 'OK'),
                ('2027-03-01T00:01:00+03:00', '29.02.2027', 'MISSING')]:
            with self.subTest(now=now, value=value):
                doc, _ = snapshot([['datedoc'], [value]], now=datetime.fromisoformat(now))
                self.assertEqual(doc['sources'][0]['items'][0]['status'], wanted)

    def test_read_errors_preserve_unknown_for_every_expected_scope(self):
        for grouped, size in [(False, 1), (True, 3)]:
            doc, _ = snapshot([], grouped, failure=TimeoutError('private provider text'))
            source = doc['sources'][0]
            self.assertEqual(source['code'], 'READ')
            self.assertEqual(len(source['items']), size)
            for item in source['items']:
                self.assertEqual(item['status'], 'UNKNOWN')
                self.assertIsNone(item['valid_dates'])
                self.assertIsNone(item['latest_date'])
            text = '\n'.join(RUNTIME.render(doc))
            self.assertEqual(text.count('⚠️'), size)
            self.assertNotIn('нет данных', text)
            self.assertNotIn('устарела', text)
            self.assertNotIn('private provider', text)

    def test_missing_duplicate_and_unreadable_headers_are_unknown_not_missing(self):
        cases = [(False, [['datedoc', 'datedoc'], ['2026-12-09', '2026-12-09']]),
                 (True, [['datedoc', 'nameblock', 'nameblock']]),
                 (True, [['datedoc']]), (False, [['wrong']]),
                 (False, []), (False, None), (False, [{'datedoc': '2026-12-09'}])]
        for grouped, rows in cases:
            with self.subTest(grouped=grouped, rows=rows):
                doc, _ = snapshot(rows, grouped)
                result = doc['sources'][0]
                self.assertEqual(result['code'], 'HEADER')
                self.assertEqual(len(result['items']), 3 if grouped else 1)
                self.assertTrue(all(r['status'] == 'UNKNOWN' for r in result['items']))
                self.assertTrue(RUNTIME.render(doc))

    def test_empty_recognized_source_has_one_or_three_missing_scopes(self):
        for grouped in (False, True):
            doc, _ = snapshot([['datedoc', 'nameblock']], grouped)
            items = doc['sources'][0]['items']
            self.assertEqual(len(items), 3 if grouped else 1)
            self.assertTrue(all(r['status'] == 'MISSING' for r in items))

    def test_metadata_identity_is_checked_before_reading_date_values(self):
        for grouped in (False, True):
            cfg = registry()
            source = date_source(grouped)
            cfg['sources'] = [source]
            for metadata in [
                    {'spreadsheetId': 'foreign', 'sheets': []},
                    {'spreadsheetId': source['book'], 'sheets': [
                        {'properties': {'sheetId': 0, 'title': 'renamed'}}]},
                    {'spreadsheetId': source['book'], 'sheets': 'bad schema'}]:
                calls = []
                def get(path, params):
                    calls.append(path)
                    return metadata
                with tempfile.TemporaryDirectory() as tmp:
                    doc = RUNTIME.collect(Path(tmp) / 'run.json', cfg, lambda: get, now=NOW)
                self.assertEqual(len(calls), 1)
                self.assertTrue(all(r['status'] == 'UNKNOWN' for r in doc['sources'][0]['items']))
                self.assertTrue(RUNTIME.render(doc))

    def test_lost_or_substituted_scope_cannot_become_silent_success(self):
        original, _ = snapshot([['nameblock', 'datedoc'], ['ultra', '2026-12-09'],
                                ['laser', '2026-12-09'], ['novok', '2026-12-09']], True)
        for mutation in ('lost', 'duplicate', 'foreign', 'label'):
            doc = copy.deepcopy(original)
            items = doc['sources'][0]['items']
            if mutation == 'lost':
                items.pop()
            elif mutation == 'duplicate':
                items[2] = copy.deepcopy(items[1])
            elif mutation == 'foreign':
                items[0]['scope_id'] = 'foreign'
            else:
                items[0]['label'] = 'foreign'
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                RUNTIME.render(doc)

    def test_tampered_latest_status_stats_and_check_time_are_rejected(self):
        original, _ = snapshot([['datedoc'], ['2026-12-07']])
        for key, value in [('status', 'OK'), ('latest_date', None), ('latest_date', '2026-12-09'),
                           ('latest_date', '07.12'),
                           ('valid_dates', 0), ('valid_dates', True), ('invalid_dates', -1),
                           ('group_rows', 99), ('earliest_acceptable_date', '2026-12-01'),
                           ('checked_at', '2026-12-08T08:30:00+03:00'),
                           ('checked_at', '2026-12-09T08:29:00+03:00'),
                           ('checked_at', '2026-12-09T08:30:00')]:
            doc = copy.deepcopy(original)
            doc['sources'][0]['items'][0][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                RUNTIME.render(doc)
        doc = copy.deepcopy(original)
        del doc['sources'][0]['items'][0]['latest_date']
        with self.assertRaises(ValueError):
            RUNTIME.render(doc)

    def test_failure_result_cannot_be_forged_as_fresh(self):
        doc, _ = snapshot([], True, failure=OSError())
        doc['sources'][0]['items'][0]['status'] = 'OK'
        with self.assertRaises(ValueError):
            RUNTIME.render(doc)

    def test_valid_date_config_needs_no_presence_metrics_or_group_columns(self):
        for grouped in (False, True):
            cfg = registry()
            cfg['sources'] = [date_source(grouped)]
            RUNTIME.checks.validate(cfg)
        for key, value in [('max_age_days', True), ('max_age_days', 2),
                           ('timezone', 'UTC'), ('date_field', ''),
                           ('group_field', 'unexpected'), ('kind', 'unknown')]:
            cfg = registry()
            cfg['sources'] = [date_source()]
            cfg['sources'][0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                RUNTIME.checks.validate(cfg)

    def test_duplicate_date_scope_ids_or_normalized_group_values_are_invalid(self):
        for key, value in [('id', 'ultra'), ('value', ' ULTRA ')]:
            cfg = registry()
            source = date_source(True)
            source['scopes'][1][key] = value
            cfg['sources'] = [source]
            with self.subTest(key=key), self.assertRaises(ValueError):
                RUNTIME.checks.validate(cfg)

    def test_healthy_silent_receipt_and_mixed_source_seventeen_checks(self):
        doc = document()
        presence_source = doc['registry']['sources'][0]
        presence_source['freshness'] = copy.deepcopy(FRESH)
        doc['sources'][0]['freshness'] = RUNTIME.checks.freshness_value(
            presence_source, '🔄 09-12 08:20', 5, NOW)
        for grouped in (False, True):
            rows = ([['datedoc', 'nameblock']] + [['2026-12-08', key] for key in
                    ('ultra', 'laser', 'novok')]) if grouped else [['datedoc'], ['2026-12-09']]
            dates, _ = snapshot(rows, grouped)
            doc['registry']['sources'] += dates['registry']['sources']
            doc['sources'] += dates['sources']
        api = Mock(side_effect=AssertionError('No Telegram allowed'))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            RUNTIME.atomic(root / 'runs/2026-12-09.json', doc)
            entry = RUNTIME.notify(root / 'deliveries/2026-12-09.json', doc, api)
            self.assertEqual(entry['status'], 'SILENT_OK')
            verified = RUNTIME.verify(root, '2026-12-09')
            self.assertEqual(verified['metrics'], 17)
            self.assertEqual(verified['messages'], 0)
            api.assert_not_called()
        RUNTIME.validate_document(document())  # Archived twelve-check result remains valid.

    def test_combined_collection_reads_each_of_three_sources_once(self):
        cfg = registry()
        cfg['sources'][0]['freshness'] = copy.deepcopy(FRESH)
        cfg['sources'] += [date_source(), date_source(True)]
        price_rows = [['id_market', 'id_shop', 'price', 'price_disc_min', '🔄 09-12 08:20']]
        for scope in cfg['sources'][0]['scopes']:
            price_rows += [[scope['market'], scope['shop'], 10, 5]] * 2
        payloads = {cfg['sources'][0]['book']: price_rows,
                    cfg['sources'][1]['book']: [['datedoc'], ['2026-12-08']],
                    cfg['sources'][2]['book']: [['nameblock', 'datedoc'],
                                               ['ultra', '2026-12-08'],
                                               ['laser', '2026-12-09'],
                                               ['novok', '2026-12-08']]}
        calls = []
        def get(path, params):
            calls.append(path)
            source = next(s for s in cfg['sources'] if path.startswith('/v4/spreadsheets/' + s['book']))
            if '/values/' in path:
                return {'values': payloads[source['book']]}
            return {'spreadsheetId': source['book'], 'sheets': [
                {'properties': {'sheetId': source['gid'], 'title': source['tab']}}]}
        with tempfile.TemporaryDirectory() as tmp:
            doc = RUNTIME.collect(Path(tmp) / 'run.json', cfg, lambda: get, now=NOW)
        self.assertEqual(len(calls), 6)
        self.assertEqual([len(s['items']) for s in doc['sources']], [12, 1, 3])
        self.assertTrue(all(s['code'] == 'READ_OK' for s in doc['sources']))
        self.assertEqual(sum(len(s['items']) + ('freshness' in s) for s in doc['sources']), 17)
        self.assertEqual(RUNTIME.render(doc), [])

    def test_cached_date_result_does_not_read_or_replay_sending_receipt(self):
        doc, _ = snapshot([['datedoc'], ['2026-12-07']])
        api = Mock(side_effect=AssertionError('No integration calls allowed'))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / 'run.json'
            RUNTIME.atomic(path, doc)
            factory = Mock(side_effect=AssertionError('No repeated read'))
            self.assertEqual(RUNTIME.collect(path, doc['registry'], factory, now=NOW), doc)
            factory.assert_not_called()
            for status in ('SENDING', 'UNCERTAIN', 'SENT'):
                receipt = {'source_sha256': RUNTIME.digest(doc),
                           'destination': doc['registry']['destination'], 'status': status}
                delivery = root / (status + '.json')
                RUNTIME.atomic(delivery, receipt)
                self.assertEqual(RUNTIME.notify(delivery, doc, api), receipt)
            api.assert_not_called()


if __name__ == '__main__':
    unittest.main()

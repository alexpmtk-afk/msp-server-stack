import copy
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from test_runtime import registry
from test_freshness import RUNTIME

NOW = datetime.fromisoformat('2026-12-09T08:30:00+03:00')


def source(market='wb', shop='ultra'):
    reports = ([{'id': 'daily', 'name': 'Ежедневные детализации', 'label': 'Ежедневная детализация', 'articles': ['Логистика МП', 'Возвраты']},
                {'id': 'seller_summary', 'name': 'Сводный по продавцу', 'label': 'Сводный по продавцу', 'articles': ['Выручка', 'Реклама МП']}]
               if market == 'wb' else [{'id': 'economy', 'name': 'Экономика магазина', 'label': 'Экономика магазина', 'articles': ['Продажи', 'Услуги FBO']}])
    return {'id': 'econ_' + market + '_' + shop, 'kind': 'economy_reports', 'book': 'e' * 24,
            'gid': 1, 'tab': 'storeeco_' + market + '_' + shop, 'label': 'Экономика маркетплейсов',
            'market': market, 'shop': shop, 'shop_name': 'Кабинет ' + shop,
            'timezone': 'Europe/Moscow', 'identity_fields': ['мп', 'производство', 'начисления'], 'reports': reports}


def table(s, daily='09-12 00:00', summary='09-12 06:00', weekly='07-12 00:00', server='09-12 08:10'):
    header = ['мп', 'производство', 'начисления', '2026-12', '🔄 ' + server, 'ℹ️']
    rows: list[list] = [header]
    for r in s['reports']:
        stamp = ('🗓 ' + daily + ' Ежедневные детализации 🗓 ' + weekly + ' Еженедельные детализации'
                 if r['id'] == 'daily' else '⏺️ ' + summary + ' ' + r['name'])
        for article in r['articles']:
            rows.append([s['market'], s['shop'], article, 100, stamp, 'reference'])
    return rows


def snapshot(s=None, rows=None, failure=None, now=NOW, metadata=None):
    s = s or source()
    rows = table(s) if rows is None else rows
    cfg = registry(); cfg['sources'] = [s]
    calls = []
    def get(path, params):
        calls.append(path)
        if failure:
            raise failure
        if '/values/' in path:
            return {'values': rows}
        return metadata or {'spreadsheetId': s['book'], 'sheets': [
            {'properties': {'sheetId': s['gid'], 'title': s['tab']}}]}
    with tempfile.TemporaryDirectory() as tmp:
        doc = RUNTIME.collect(Path(tmp) / 'run.json', cfg, lambda: get, now=now)
    return doc, calls


class EconomyTests(unittest.TestCase):
    def test_daily_today_weekly_old_and_info_right_of_stamp_are_healthy(self):
        doc, calls = snapshot()
        self.assertEqual(len(calls), 2)
        result = doc['sources'][0]
        self.assertEqual(result['column_1based'], 5)
        self.assertEqual(result['server']['status'], 'OK')
        self.assertEqual([r['status'] for r in result['items']], ['OK', 'OK'])
        self.assertTrue(all(not r['year_in_source'] for i in result['items'] for r in i['articles']))
        self.assertEqual(RUNTIME.render(doc), [])

    def test_weekly_today_never_substitutes_old_daily(self):
        s = source(); doc, _ = snapshot(s, table(s, daily='08-12 00:00', weekly='09-12 00:00'))
        self.assertEqual([r['status'] for r in doc['sources'][0]['items']], ['NOT_TODAY', 'OK'])
        text = RUNTIME.render(doc)[0]
        self.assertIn('Ежедневная детализация: дата отчёта не сегодняшняя', text)
        self.assertNotIn('Сводный по продавцу:', text)

    def test_summary_and_daily_failures_are_independent_and_maximum_two_lines(self):
        s = source()
        for daily, summary, count in [('09-12 00:00', '08-12 06:00', 1), ('08-12 00:00', '08-12 06:00', 2)]:
            doc, _ = snapshot(s, table(s, daily=daily, summary=summary))
            text = RUNTIME.render(doc)[0]
            self.assertEqual(text.count('Wildberries — Кабинет ultra —'), count)

    def test_fresh_server_does_not_hide_stale_article_or_missing_article(self):
        s = source('oz'); rows = table(s)
        rows[1][4] = '⏺️ 08-12 06:00 Экономика магазина'
        doc, _ = snapshot(s, rows)
        self.assertEqual(doc['sources'][0]['items'][0]['status'], 'NOT_TODAY')
        self.assertEqual(RUNTIME.render(doc)[0].count('Ozon — Кабинет ultra —'), 1)
        rows = table(s); rows.pop()
        doc, _ = snapshot(s, rows)
        self.assertEqual(doc['sources'][0]['items'][0]['status'], 'UNKNOWN')
        self.assertNotIn('Услуги FBO', RUNTIME.render(doc)[0])

    def test_ozon_never_spams_per_article(self):
        s = source('oz'); doc, _ = snapshot(s, table(s, summary='08-12 06:00'))
        self.assertEqual(RUNTIME.render(doc), ['Проверка таблиц\n09.12.2026 08:30 МСК\n\n'
            'Экономика маркетплейсов\nOzon — Кабинет ultra — дата отчёта не сегодняшняя'])

    def test_old_server_fresh_reports_is_one_cabinet_warning(self):
        for market in ('wb', 'oz'):
            s = source(market); doc, _ = snapshot(s, table(s, server='08-12 08:10'))
            self.assertTrue(all(r['report_status'] == 'OK' for r in doc['sources'][0]['items']))
            self.assertTrue(all(r['status'] != 'OK' for r in doc['sources'][0]['items']))
            text = RUNTIME.render(doc)[0]
            self.assertEqual(text.count('Кабинет ultra'), 1)
            self.assertIn('не обновлено на сервере', text)

    def test_future_same_day_time_and_invalid_dates_are_not_success(self):
        s = source('oz')
        for stamp in ('09-12 22:00', '40-12 00:00', '09-12 99:00', '2026-12-09'):
            doc, _ = snapshot(s, table(s, summary=stamp))
            self.assertNotEqual(doc['sources'][0]['items'][0]['status'], 'OK')
            self.assertTrue(RUNTIME.render(doc))
        doc, _ = snapshot(s, table(s, server='09-12 22:00'))
        self.assertEqual(doc['sources'][0]['server']['status'], 'FUTURE_TIME')
        self.assertTrue(RUNTIME.render(doc))

    def test_header_missing_duplicate_marker_or_report_names_fail_closed(self):
        s = source()
        for fault in ('missing', 'duplicate', 'malformed', 'weekly_only', 'duplicate_daily'):
            rows = table(s)
            if fault == 'missing': rows[0][4] = 'unknown'
            elif fault == 'duplicate': rows[0].append('🔄 09-12 08:20')
            elif fault == 'malformed': rows[0][4] = '🔄 error'
            elif fault == 'weekly_only': rows[1][4] = '🗓 09-12 00:00 Еженедельные детализации'
            else: rows[1][4] += ' 🗓 09-12 00:00 Ежедневные детализации'
            doc, _ = snapshot(s, rows)
            self.assertTrue(RUNTIME.render(doc), fault)

    def test_every_expected_article_is_checked_and_duplicates_foreign_rows_are_unknown(self):
        s = source()
        for fault in ('missing', 'duplicate', 'foreign_market', 'foreign_shop', 'extra_article'):
            rows = table(s)
            if fault == 'missing': rows.pop(1)
            elif fault == 'duplicate': rows.append(copy.deepcopy(rows[1]))
            elif fault == 'foreign_market': rows[1][0] = 'oz'
            elif fault == 'foreign_shop': rows[1][1] = 'laser'
            else: rows.append(['wb', 'ultra', 'Новая статья', 0, '🗓 09-12 00:00 Ежедневные детализации'])
            doc, _ = snapshot(s, rows)
            self.assertTrue(any(r['status'] == 'UNKNOWN' for r in doc['sources'][0]['items']), fault)

    def test_reordered_columns_and_articles_are_supported(self):
        s = source(); rows = table(s)
        order = [5, 2, 4, 1, 0, 3]
        rows = [[r[i] for i in order] for r in rows]
        rows = rows[:1] + list(reversed(rows[1:]))
        doc, _ = snapshot(s, rows)
        self.assertEqual(RUNTIME.render(doc), [])
        self.assertEqual(doc['sources'][0]['column_1based'], 3)

    def test_transport_and_foreign_sheet_do_not_claim_old_report(self):
        for failure, meta in [(TimeoutError(), None), (None, {'spreadsheetId': 'foreign', 'sheets': []})]:
            doc, _ = snapshot(failure=failure, metadata=meta)
            self.assertTrue(all(r['status'] == 'UNKNOWN' for r in doc['sources'][0]['items']))
            self.assertNotIn('не сегодняшняя', RUNTIME.render(doc)[0])

    def test_report_name_cannot_be_swapped_to_weekly(self):
        cfg = registry(); s = source(); s['reports'][0]['name'] = 'Еженедельные детализации'; cfg['sources'] = [s]
        with self.assertRaises(ValueError): RUNTIME.checks.validate(cfg)

    def test_saved_evidence_is_strictly_recomputed_and_money_is_not_retained(self):
        original, _ = snapshot()
        self.assertNotIn('100', str(original['sources'][0]['evidence']))
        for fault in ('lost_item', 'fake_ok', 'server', 'article', 'scope', 'time'):
            doc = copy.deepcopy(original); result = doc['sources'][0]
            if fault == 'lost_item': result['items'].pop()
            elif fault == 'fake_ok': result['items'][0]['articles'][0]['status'] = 'NOT_TODAY'
            elif fault == 'server': result['server']['time'] = '08:00'
            elif fault == 'article': result['items'][0]['articles'].pop()
            elif fault == 'scope': result['tab'] = 'storeeco_wb_laser'
            else: result['checked_at'] = '2026-12-08T08:30:00+03:00'
            with self.subTest(fault=fault), self.assertRaises(ValueError): RUNTIME.render(doc)

    def test_healthy_silent_cached_same_day_and_six_cabinet_nine_results(self):
        doc, _ = snapshot()
        doc['registry']['sources'] = []; doc['sources'] = []
        for market in ('wb', 'oz'):
            for shop in ('ultra', 'laser', 'novok'):
                part, _ = snapshot(source(market, shop))
                doc['registry']['sources'] += part['registry']['sources']; doc['sources'] += part['sources']
        self.assertEqual(sum(len(s['items']) for s in doc['sources']), 9)
        api = Mock(side_effect=AssertionError('No Telegram allowed'))
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp); RUNTIME.atomic(state / 'runs/2026-12-09.json', doc)
            RUNTIME.notify(state / 'deliveries/2026-12-09.json', doc, api)
            self.assertEqual(RUNTIME.verify(state, '2026-12-09')['metrics'], 9)
            self.assertEqual(RUNTIME.render(doc), [])
            api.assert_not_called()

    def test_utc_clock_and_new_year_do_not_invent_source_year(self):
        s = source('oz')
        now = datetime.fromisoformat('2026-12-31T23:00:00+00:00')
        doc, _ = snapshot(s, table(s, summary='01-01 01:00', server='01-01 01:20'), now=now)
        self.assertEqual(doc['day'], '2027-01-01')
        self.assertEqual(RUNTIME.render(doc), [])


    def test_existing_twenty_three_and_nine_economy_results_are_complete_and_silent(self):
        from test_runtime import document
        from test_freshness import FRESH
        from test_latest_dates import snapshot as dates
        from test_monthly_reports import snapshot as finance
        from test_stock_columns import snapshot as stocks, FIELDS as STOCK_FIELDS
        doc = document()
        doc['registry']['sources'][0]['freshness'] = copy.deepcopy(FRESH)
        doc['sources'][0]['freshness'] = RUNTIME.checks.freshness_value(
            doc['registry']['sources'][0], '🔄 09-12 08:20', 5, NOW)
        parts = []
        for grouped in (False, True):
            rows = ([['datedoc', 'nameblock']] + [['2026-12-09', shop] for shop in
                    ('ultra', 'laser', 'novok')]) if grouped else [['datedoc'], ['2026-12-09']]
            parts.append(dates(rows, grouped)[0])
        parts.append(finance([['market_article', 'Артикул', 'ноя.26'], ['x', 'y', 0]],
                             scopes=('ultra', 'laser', 'novok'))[0])
        parts.append(stocks([STOCK_FIELDS, [1, 2, 3]])[0])
        parts += [snapshot(source(m, s))[0] for m in ('wb', 'oz') for s in ('ultra', 'laser', 'novok')]
        for part in parts:
            doc['registry']['sources'] += part['registry']['sources']; doc['sources'] += part['sources']
        self.assertEqual(sum(len(s['items']) + ('freshness' in s) for s in doc['sources']), 32)
        self.assertEqual(RUNTIME.render(doc), [])


if __name__ == '__main__': unittest.main()

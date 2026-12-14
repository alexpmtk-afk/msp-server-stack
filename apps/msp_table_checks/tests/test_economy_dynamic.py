"""Current table rows, not an article inventory, define economy date checks."""
import copy
import unittest
from test_economy_reports import source, table, snapshot, NOW, RUNTIME


def current(market='oz', shop='ultra'):
    s = source(market, shop)
    rows = table(s)
    s['article_policy'] = 'current_rows_v1'
    for report in s['reports']:
        report.pop('articles')
    return s, rows


class DynamicEconomyTests(unittest.TestCase):
    def test_new_and_removed_articles_do_not_need_a_config_update(self):
        for market in ('oz', 'wb'):
            s, rows = current(market)
            rows.append([market, 'ultra', 'Новая статья', 0, rows[1][4]])
            rows.pop(1)
            doc, _ = snapshot(s, rows)
            self.assertEqual(RUNTIME.render(doc), [])
            self.assertTrue(all(i['status'] == 'OK' for i in doc['sources'][0]['items']))

    def test_no_article_count_or_name_binding_even_with_single_row(self):
        s, rows = current()
        for count in (1, 3, 37):
            values = [rows[0]] + [['oz', 'ultra', f'Статья {i}', 0, rows[1][4]] for i in range(count)]
            doc, _ = snapshot(s, values)
            self.assertEqual(RUNTIME.render(doc), [])
            self.assertEqual(len(doc['sources'][0]['items'][0]['articles']), count)

    def test_each_new_row_date_is_checked_and_duplicates_are_not_a_count_error(self):
        s, rows = current()
        rows.append(copy.deepcopy(rows[1]))
        doc, _ = snapshot(s, rows)
        self.assertEqual(RUNTIME.render(doc), [])
        rows[-1][4] = '⏺️ 08-12 06:00 Экономика магазина'
        doc, _ = snapshot(s, rows)
        self.assertEqual(doc['sources'][0]['items'][0]['report_status'], 'NOT_TODAY')
        self.assertEqual(RUNTIME.render(doc)[0].count('Ozon —'), 1)

    def test_wb_groups_follow_report_names_not_article_names(self):
        s, rows = current('wb')
        rows[1][2] = 'Любое новое имя'
        rows[2][4] = '⏺️ 08-12 06:00 Сводный по продавцу'
        doc, _ = snapshot(s, rows)
        self.assertEqual([x['report_status'] for x in doc['sources'][0]['items']], ['OK', 'NOT_TODAY'])
        self.assertNotIn('Ежедневная детализация:', RUNTIME.render(doc)[0])

    def test_missing_group_or_bad_row_does_not_become_silent_success(self):
        for fault in ('empty', 'blank_stamp', 'unknown_report', 'foreign', 'no_daily', 'no_summary', 'weekly_only'):
            s, rows = current('wb')
            if fault == 'empty': rows = rows[:1]
            elif fault == 'blank_stamp': rows[1][4] = ''
            elif fault == 'unknown_report': rows[1][4] = '09-12 00:00 Другой отчёт'
            elif fault == 'foreign': rows[1][1] = 'laser'
            elif fault == 'no_daily': rows = rows[:1] + rows[3:]
            elif fault == 'no_summary': rows = rows[:3]
            else: rows[1][4] = '🗓 09-12 00:00 Еженедельные детализации'
            doc, _ = snapshot(s, rows)
            self.assertTrue(RUNTIME.render(doc), fault)

    def test_fresh_weekly_never_hides_stale_daily(self):
        s, rows = current('wb')
        rows[1][4] = '🗓 08-12 00:00 Ежедневные детализации 🗓 09-12 00:00 Еженедельные детализации'
        doc, _ = snapshot(s, rows)
        self.assertEqual([i['report_status'] for i in doc['sources'][0]['items']], ['NOT_TODAY', 'OK'])

    def test_dynamic_saved_evidence_and_policy_cannot_be_tampered(self):
        s, rows = current(); doc, _ = snapshot(s, rows)
        doc['sources'][0]['items'][0]['articles'].pop()
        with self.assertRaises(ValueError): RUNTIME.render(doc)
        cfg = copy.deepcopy(doc['registry']); cfg['sources'][0]['article_policy'] = 'unknown'
        with self.assertRaises(ValueError): RUNTIME.checks.validate(cfg)

    def test_all_six_cabinets_still_produce_nine_report_results(self):
        combined = None
        for market in ('oz', 'wb'):
            for shop in ('ultra', 'laser', 'novok'):
                s, rows = current(market, shop); part, _ = snapshot(s, rows)
                if combined is None: combined = part
                else:
                    combined['registry']['sources'] += part['registry']['sources']
                    combined['sources'] += part['sources']
        self.assertEqual(sum(len(s['items']) for s in combined['sources']), 9)
        self.assertEqual(RUNTIME.render(combined), [])


if __name__ == '__main__': unittest.main()

"""Read-only production V2. Fixtures are synthetic; no MCP or Telegram."""
import importlib.util
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / 'apps/msp_signal_notify/production_advice.py'


def load():
    spec = importlib.util.spec_from_file_location('production_advice_test', MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ProductionAdviceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'data.sqlite'
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE product_listing (marketplace TEXT, store TEXT, marketplace_sku TEXT, internal_article TEXT, product_name TEXT)')
        self.db.execute('CREATE TABLE production_import_run (run_id INTEGER PRIMARY KEY, source TEXT, finished_at TEXT, status TEXT, source_rows INTEGER, present_rows INTEGER, missing_article_rows INTEGER, error_class TEXT)')
        for i, source in enumerate(('sewing','metal','wood'),1):
            self.db.execute('INSERT INTO production_import_run VALUES (?,?,?,?,?,?,?,?)',(i,source,'2026-11-06T05:00:00Z','partial',1,1,0,None))
            self.db.execute(f'''CREATE TABLE production_{source}_order (
                source_row INTEGER PRIMARY KEY, requester TEXT, internal_article TEXT, product_name TEXT,
                is_current INTEGER, requested_qty_raw TEXT, requested_qty_decimal TEXT,
                delivered_qty_raw TEXT, delivered_qty_decimal TEXT, confirmed_at_raw TEXT,
                confirmed_at_iso TEXT, comment_text TEXT, order_number TEXT,
                data_quality TEXT, issues_json TEXT, last_seen_run INTEGER)''')
        self.db.execute("INSERT INTO product_listing VALUES ('oz','shop','123456789','АрТ-1','Изделие')")
        self.db.commit()
        self.m = load()

    def row(self, source='metal', **values):
        fields = dict(source_row=1,requester=' мп ',internal_article=' аРт-1 ',product_name='Изделие',is_current=1,
                      requested_qty_raw='10',requested_qty_decimal='10',delivered_qty_raw='',delivered_qty_decimal=None,
                      confirmed_at_raw='10.11.26',confirmed_at_iso=None,comment_text='',order_number='n1',
                      data_quality='review',issues_json='[]',last_seen_run={'sewing':1,'metal':2,'wood':3}[source])
        fields.update(values)
        self.db.execute(f"INSERT INTO production_{source}_order ({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})",tuple(fields.values()))
        self.db.commit()

    def evaluate(self, text='Товар 1: Изделие_6_ (Арт. 123456789)', signal_date=date(2026,11,6), **kw):
        return self.m.evaluate(text,signal_date,db_path=self.path,evaluation_date=date(2026,11,6),**kw)[0]

    def test_unconfirmed_date_is_ignored_not_a_reason_to_clarify(self):
        self.row(confirmed_at_raw='',confirmed_at_iso=None)
        result=self.evaluate()
        self.assertEqual(result['decision'],'RAISE')
        self.assertEqual(result['rows'][0]['assessment'],'unconfirmed_date')
        self.assertIsNone(result['rows'][0]['confirmed_date'])

    def test_confirmed_wood_batch_prevents_raise_when_other_catalogs_have_no_order(self):
        self.row(source='wood',confirmed_at_raw='10.11.2026',confirmed_at_iso='2026-11-10',
                 requested_qty_raw='40',requested_qty_decimal='40',delivered_qty_raw='10',
                 delivered_qty_decimal='10',order_number=None)
        result=self.evaluate()
        self.assertEqual(result['decision'],'NO_RAISE')
        self.assertEqual({c['source'] for c in result['catalogs']},{'sewing','metal','wood'})
        self.assertEqual(result['rows'][0]['source'],'wood')
        self.assertEqual(result['rows'][0]['remaining_qty'],'30')
        self.assertIsNone(result['rows'][0]['order_number'])

    def test_wood_is_required_fresh_and_is_not_silently_an_absent_order(self):
        original=self.db.execute('SELECT * FROM production_import_run').fetchall()
        for change in ("DELETE FROM production_import_run WHERE source='wood'",
                       "UPDATE production_import_run SET finished_at='2026-11-05T05:00:00Z' WHERE source='wood'",
                       "UPDATE production_import_run SET error_class='FetchError' WHERE source='wood'",
                       "UPDATE production_import_run SET present_rows=0 WHERE source='wood'"):
            with self.subTest(change=change):
                self.db.execute(change)
                self.db.commit()
                self.assertEqual(self.evaluate()['decision'],'UNKNOWN')
                self.db.execute('DELETE FROM production_import_run')
                self.db.executemany('INSERT INTO production_import_run VALUES (?,?,?,?,?,?,?,?)',original)
                self.db.commit()

    def test_wood_completed_undated_and_non_mp_rows_do_not_create_future_arrival(self):
        for values, expected in (
            ({'delivered_qty_raw':'12','delivered_qty_decimal':'12','confirmed_at_raw':'01.11.2026'},'completed'),
            ({'confirmed_at_raw':'','confirmed_at_iso':None},'unconfirmed_date')):
            with self.subTest(values=values):
                self.db.execute('DELETE FROM production_wood_order');self.db.commit()
                self.row(source='wood',**values)
                result=self.evaluate()
                self.assertEqual(result['decision'],'RAISE')
                self.assertEqual(result['rows'][0]['assessment'],expected)
        self.db.execute("UPDATE production_wood_order SET requester='ОРК'");self.db.commit()
        self.assertEqual(self.evaluate()['rows'],[])

    def test_unconfirmed_party_does_not_block_confirmed_late_or_early_party(self):
        self.row(confirmed_at_raw='',confirmed_at_iso=None,comment_text='ждём подтверждения',requested_qty_raw='',requested_qty_decimal=None)
        self.row(source='sewing',source_row=2,confirmed_at_raw='20.11.2026')
        self.assertEqual(self.evaluate()['decision'],'RAISE')
        self.db.execute("UPDATE production_sewing_order SET confirmed_at_raw='10.11.2026'")
        self.db.commit()
        self.assertEqual(self.evaluate()['decision'],'NO_RAISE')

    def test_a_date_in_an_unconfirmed_order_note_is_not_a_delivery_confirmation(self):
        self.row(confirmed_at_raw='',confirmed_at_iso=None,comment_text='заказ размещён 19.11.2026')
        self.assertEqual(self.evaluate()['decision'],'RAISE')

    def test_confirmed_postponement_comment_is_used_even_if_column_empty(self):
        self.row(confirmed_at_raw='',confirmed_at_iso=None,comment_text='перенос на 10.11.2026')
        self.assertEqual(self.evaluate()['decision'],'NO_RAISE')

    def test_delayed_review_does_not_call_past_unreceived_party_future(self):
        self.row(confirmed_at_raw='04.11.26')
        result = self.evaluate(signal_date=date(2026, 11, 1))
        self.assertEqual(result['boundary'], '2026-11-07')
        self.assertEqual(result['decision'], 'UNKNOWN')
        self.assertEqual(result['rows'][0]['assessment'], 'unknown_or_overdue_date')

    def test_fractional_days_are_not_silently_truncated(self):
        for days in ('3.5', '3,5'):
            with self.subTest(days=days):
                result = self.evaluate(text=f'Товар 1: Изделие_{days}_ (Арт. 123456789)')
                self.assertEqual(result['decision'], 'UNKNOWN')
                self.assertIsNone(result['days'])

    def test_empty_telegram_date_checks_real_party_with_empty_delivered(self):
        self.row()
        result=self.evaluate()
        self.assertEqual(result['decision'],'NO_RAISE')
        self.assertEqual(result['rows'][0]['remaining_qty'],'10')
        self.assertEqual(result['boundary'],'2026-11-12')
        self.assertEqual(result['listings'][0]['store'],'shop')
        self.assertEqual(len(result['catalogs']),3)
        self.assertEqual(result['rows'][0]['confirmed_date'],'2026-11-10')

    def test_absent_or_late_or_completed_production_raises_on_fresh_sources(self):
        self.assertEqual(self.evaluate()['decision'],'RAISE')
        self.row(confirmed_at_raw='13.11.26')
        self.assertEqual(self.evaluate()['decision'],'RAISE')
        self.db.execute("UPDATE production_metal_order SET delivered_qty_raw='10',comment_text='брак, задержка' ")
        self.db.commit()
        self.assertEqual(self.evaluate()['decision'],'RAISE')

    def test_stale_missing_failed_imports_never_raise_or_trust_party(self):
        self.row()
        for sql in ["UPDATE production_import_run SET finished_at='2026-11-05T05:00:00Z'", "DELETE FROM production_import_run WHERE source='sewing'", "UPDATE production_import_run SET error_class='FetchError'"]:
            with self.subTest(sql=sql):
                self.db.execute('SAVEPOINT test')
                self.db.execute(sql)
                self.db.commit()
                self.assertEqual(self.evaluate()['decision'],'UNKNOWN')
                # Re-create known fixture imports after each independent condition.
                self.db.execute('DELETE FROM production_import_run')
                self.db.executemany('INSERT INTO production_import_run VALUES (?,?,?,?,?,?,?,?)',[(i,s,'2026-11-06T05:00:00Z','partial',1,1,0,None) for i,s in enumerate(('sewing','metal','wood'),1)])
                self.db.commit()
        self.db.execute("INSERT INTO production_import_run VALUES (4,'metal','2026-11-06T06:00:00Z','failed',0,0,0,'Network')")
        self.db.commit()
        self.assertEqual(self.evaluate()['decision'],'UNKNOWN')

    def test_uncertain_uncompleted_blocks_raise_but_not_reliable_party(self):
        self.row(requested_qty_raw='',requested_qty_decimal=None)
        self.assertEqual(self.evaluate()['decision'],'UNKNOWN')
        self.row(source='sewing',source_row=2,confirmed_at_raw='12.11.2026')
        self.assertEqual(self.evaluate()['decision'],'NO_RAISE')
        self.db.execute("UPDATE production_sewing_order SET confirmed_at_raw='14.11.2026'")
        self.db.commit()
        self.assertEqual(self.evaluate()['decision'],'UNKNOWN')

    def test_comment_cancellations_postponements_and_partial_uncertainty(self):
        for comment,expected in [('не будем производить','RAISE'),('Отменён','RAISE'),('перенос на 15.11.2026','RAISE'),('перенос на 11.11.26','NO_RAISE'),('50% на 10.11 и 50% на 16.11','UNKNOWN'),('перенос на 11.11','UNKNOWN'),('брак 3 шт.','UNKNOWN'),('не отменён','UNKNOWN'),('частичная отмена 3 шт.','UNKNOWN')]:
            with self.subTest(comment=comment):
                self.db.execute('DELETE FROM production_metal_order')
                self.row(comment_text=comment)
                self.assertEqual(self.evaluate()['decision'],expected)

    def test_yearless_invalid_past_dates_and_invalid_quantities(self):
        for fields in [dict(confirmed_at_raw='10.11'),dict(confirmed_at_raw='31.11.26'),dict(confirmed_at_raw='05.11.26'),dict(requested_qty_raw='нет'),dict(delivered_qty_raw='?'),dict(requested_qty_raw='NaN'),dict(confirmed_at_raw='10.11',confirmed_at_iso='2026-11-10')]:
            with self.subTest(fields=fields):
                self.db.execute('DELETE FROM production_metal_order')
                self.row(**fields)
                self.assertEqual(self.evaluate()['decision'],'UNKNOWN')

    def test_all_stores_article_conflicts_and_cyrillic_casefold(self):
        self.row()
        self.db.execute("INSERT INTO product_listing VALUES ('wb','shop2','123456789','арт-1','Изделие')")
        self.db.commit()
        result=self.evaluate()
        self.assertEqual(result['decision'],'NO_RAISE')
        self.assertEqual(len(result['listings']),2)
        self.db.execute("UPDATE product_listing SET internal_article='другой' WHERE store='shop2'")
        self.db.commit()
        self.assertEqual(self.evaluate()['decision'],'UNKNOWN')
        self.assertEqual(self.evaluate(marketplace='oz',store='shop')['decision'],'NO_RAISE')

    def test_only_current_mp_rows_and_no_telegram_fallback(self):
        self.row(requester='РП')
        self.row(source='sewing',source_row=2,is_current=0)
        self.assertEqual(self.evaluate(text='Товар 1: Изделие_6_07.11.26 (Арт. 123456789)')['decision'],'RAISE')

    def test_original_utc_signal_date_converts_to_moscow_no_clock_fallback(self):
        self.row(confirmed_at_raw='13.11.26')
        result=self.evaluate(signal_date='2026-11-06T22:30:00Z')
        self.assertEqual(result['signal_date'],'2026-11-07')
        self.assertEqual(result['boundary'],'2026-11-13')
        self.assertEqual(result['decision'],'NO_RAISE')
        self.assertEqual(self.evaluate(signal_date=None)['decision'],'UNKNOWN')
        self.assertEqual(self.evaluate(signal_date='2026-11-06T12:00:00')['decision'],'UNKNOWN')

    def test_sellout_exception_and_weapons_excluded(self):
        self.db.execute("UPDATE product_listing SET marketplace_sku='366748699'")
        self.db.commit()
        result=self.evaluate(text='Товар 1: Держатель соусов_6_ (Арт. 366748699)')
        self.assertEqual(result['decision'],'NO_RAISE')
        self.assertIn('27.10.2026',result['exception_evidence'])
        self.db.execute("UPDATE product_listing SET product_name='Чехол для оружия'")
        self.db.commit()
        result=self.evaluate(text='Товар 1: Изделие_6_ (Арт. 366748699)')
        self.assertTrue(result['excluded'])
        self.assertEqual(result['decision'],'EXCLUDED')

    def test_weapon_unmapped_or_missing_data_is_still_excluded(self):
        self.db.execute('DELETE FROM product_listing')
        self.db.commit()
        result=self.evaluate(text='Товар 1: Чехол для ружья_6_ (Арт. 123456789)')
        self.assertTrue(result['excluded'])
        self.assertEqual(result['decision'],'EXCLUDED')

    def test_conflicting_duplicate_sku_blocks_are_not_guessed(self):
        self.row()
        result=self.m.evaluate('Товар 1: Изделие_1_ (123456789)\nТовар 2: Изделие_6_ (123456789)',date(2026,11,6),db_path=self.path,evaluation_date=date(2026,11,6))
        self.assertTrue(all(r['decision']=='UNKNOWN' for r in result))

    def test_blank_requested_is_unknown_even_if_stale_parsed_present(self):
        self.row(requested_qty_raw='',requested_qty_decimal='10')
        self.assertEqual(self.evaluate()['decision'],'UNKNOWN')

    def test_raw_quantity_and_parsed_conflict_is_unknown(self):
        self.row(requested_qty_raw='10',requested_qty_decimal='20')
        self.assertEqual(self.evaluate()['decision'],'UNKNOWN')

    def test_schema_error_and_readonly_missing_file(self):
        self.db.execute('DROP TABLE production_sewing_order')
        self.db.commit()
        self.assertEqual(self.evaluate()['decision'],'UNKNOWN')
        missing=self.path.parent/'missing.sqlite'
        result=self.m.evaluate('Товар 1: Изделие_6_ (123456789)',date(2026,11,6),db_path=missing)
        self.assertEqual(result[0]['decision'],'UNKNOWN')
        self.assertFalse(missing.exists())

    def test_overdelivery_and_metal_remainder_never_invent_future(self):
        self.db.execute('ALTER TABLE production_metal_order ADD COLUMN remainder_qty_raw TEXT')
        self.row(delivered_qty_raw='20',delivered_qty_decimal='20',remainder_qty_raw='100',comment_text='брак 34 шт.')
        result=self.evaluate()
        self.assertEqual(result['decision'],'RAISE')
        self.assertEqual(result['rows'][0]['remaining_qty'],'0')
        self.assertEqual(result['rows'][0]['assessment'],'completed')

    def test_multiple_orders_both_catalogs_all_late_or_one_known_early(self):
        self.row(confirmed_at_raw='13.11.26')
        self.row(source='sewing',source_row=10,confirmed_at_raw='20.11.26')
        result=self.evaluate()
        self.assertEqual(result['decision'],'RAISE')
        self.assertEqual(len(result['rows']),2)
        self.db.execute("UPDATE production_sewing_order SET confirmed_at_raw='11.11.26'")
        self.db.commit()
        self.assertEqual(self.evaluate()['decision'],'NO_RAISE')

    def test_stale_row_in_fresh_snapshot_is_unknown(self):
        self.row(last_seen_run=999)
        self.assertEqual(self.evaluate()['decision'],'UNKNOWN')

    def test_completed_comments_never_create_future_or_unknown(self):
        self.row(delivered_qty_raw='10',delivered_qty_decimal='10',comment_text='50% на 10.11 и 50% на 16.11',confirmed_at_raw='без даты')
        self.assertEqual(self.evaluate()['decision'],'RAISE')

    def test_moscow_day_freshness_uses_timezone_not_utc_prefix(self):
        self.row()
        self.db.execute("UPDATE production_import_run SET finished_at='2026-11-05T22:05:00Z'")
        self.db.commit()
        self.assertEqual(self.evaluate()['decision'],'NO_RAISE')

    def test_incomplete_source_row_count_still_blocks_claim_of_absent_order(self):
        self.db.execute('UPDATE production_import_run SET source_rows=present_rows+1')
        self.db.commit()
        self.assertEqual(self.evaluate()['decision'],'UNKNOWN')

    def test_unrelated_missing_article_rows_do_not_require_confirmation_of_absent_order(self):
        self.db.execute('UPDATE production_import_run SET missing_article_rows=1')
        self.db.commit()
        self.assertEqual(self.evaluate()['decision'],'RAISE')
        self.row()
        self.assertEqual(self.evaluate()['decision'],'NO_RAISE')

if __name__ == '__main__':
    unittest.main()

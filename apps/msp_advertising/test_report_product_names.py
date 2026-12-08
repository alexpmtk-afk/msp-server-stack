"""Product names are required in advertising reports, never inferred from IDs."""
import importlib.util
from pathlib import Path
import unittest
import sqlite3
import tempfile

ROOT = Path(__file__).parent


def reporter():
    spec = importlib.util.spec_from_file_location('report_product_names_test', ROOT/'daily_report.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ProductNames(unittest.TestCase):
    def test_selected_campaign_keeps_name_article_and_multigoods_scope(self):
        module = reporter()
        row = dict(campaign_id=21, cabinet='LM', sku=123, status='активна',
                   product_name='Тестовая вентиляционная решётка', article='TEST/2',
                   imported_skus=['123', '456'], spend=1400, orders_sum=6000, drr=.23)
        report = module.analyse([row], [], day='2026-12-03', month='2026-12')
        text = module.render(report)
        self.assertIn('Тестовая вентиляционная решётка', text)
        self.assertIn('TEST/2', text)
        self.assertIn('РК 21', text)
        self.assertIn('представитель', text)
        self.assertIn('2 SKU', text)

    def test_exact_readonly_catalog_enrichment_rejects_other_cabinets_and_duplicates(self):
        module = reporter()
        self.assertTrue(hasattr(module, 'enrich_products'), 'Names need an exact scoped source')
        with tempfile.TemporaryDirectory() as td:
            db = Path(td)/'catalog.sqlite3'
            with sqlite3.connect(db) as connection:
                connection.execute('CREATE TABLE product_listing(marketplace,store,marketplace_sku,internal_article,product_name)')
                connection.executemany('INSERT INTO product_listing VALUES(?,?,?,?,?)', [
                    ('wb','laser','123','TEST/2','Проверенное название'),
                    ('wb','novok','123','WRONG','Другой кабинет'),
                    ('oz','laser','123','WRONG','Другой маркетплейс'),
                    ('wb','laser','456','A','Неоднозначное название А'),
                    ('wb','laser','456','B','Неоднозначное название Б'),
                ])
            before = db.read_bytes()
            rows = [dict(cabinet='LM',sku=123),dict(cabinet='LM',sku=456,product_name='Непроверенное старое имя'),
                    dict(cabinet='UW',sku=123,product_name='Имя из чужого кабинета')]
            values = module.enrich_products(rows, mapping_db=db)
            self.assertEqual(values[0]['product_name'], 'Проверенное название')
            self.assertEqual(values[0]['article'], 'TEST/2')
            self.assertFalse(values[1].get('product_name'))
            self.assertFalse(values[2].get('product_name'))
            self.assertEqual(db.read_bytes(), before)
            self.assertNotIn('product_name', rows[0], 'Only report copies may be enriched')

    def test_real_context_enriches_names_without_writes_or_aggregation(self):
        from test_daily_google import load_adapter, Fake, grid
        from test_integrations import load_io, cell
        from test_snapshots import load as load_snapshots
        from datetime import datetime
        from unittest.mock import patch
        module = reporter()
        adapter, io, snapshots = load_adapter(), load_io(), load_snapshots()
        assert adapter and io and snapshots
        data = grid()
        rows = data['sheets'][0]['data'][0]['rowData']
        rows[0]['values'][7] = cell('sku (импорт)')
        rows[1]['values'][7] = cell(123)
        fake = Fake(data)
        google = adapter.PeriodGoogle(io.Google({'LM':2}, request=fake, headers={}), io)
        with tempfile.TemporaryDirectory() as td:
            db = Path(td)/'catalog.sqlite3'
            with sqlite3.connect(db) as connection:
                connection.execute('CREATE TABLE product_listing(marketplace,store,marketplace_sku,internal_article,product_name)')
                connection.execute('INSERT INTO product_listing VALUES(?,?,?,?,?)', ('wb','laser','123','TEST','Название из каталога'))
            original = module.enrich_products
            with patch.object(module, 'enrich_products', side_effect=lambda values: original(values, mapping_db=db)):
                items, _, _ = module.context(Path(td), google, snapshots, datetime.fromisoformat('2026-12-01T10:00:00+03:00'))
            self.assertEqual(items[0].get('product_name'), 'Название из каталога')
            self.assertEqual(fake.writes, [])

    def test_conflict_block_names_product_and_both_statuses(self):
        module = reporter()
        row = dict(campaign_id=21, cabinet='LM', sku=123, status='активна, без ФБО',
                   import_status='на паузе', product_name='Тестовый крепёж')
        report = module.analyse([row], [], day='2026-12-03', month='2026-12')
        text = module.render(report)
        self.assertIn('Тестовый крепёж', text)
        self.assertIn('РК 21', text)
        self.assertIn('активна, без ФБО', text)
        self.assertIn('на паузе', text)
        self.assertEqual(report['selected'], [])

    def test_existing_recovery_outcome_uses_exact_campaign_product_context(self):
        module = reporter()
        report = module.analyse([], [], day='2026-12-03', month='2026-12')
        report['source_items'] = [dict(campaign_id=21,cabinet='LM',sku=123,product_name='Тестовый подсумок'),
                                  dict(campaign_id=21,cabinet='НМБ',sku=456,product_name='Чужой товар')]
        report['resume'] = {'items':[dict(status='resumed',campaign_id=21,cabinet='LM',
                                        before_drr=.3,drr=.09,google_verified=True)]}
        text = module.render(report)
        self.assertIn('Возобновлена', text)
        self.assertIn('Тестовый подсумок', text)
        self.assertNotIn('Чужой товар', text)

    def test_long_names_fit_one_message_without_losing_recovery_or_statuses(self):
        module = reporter()
        rows = [dict(campaign_id=n,cabinet='LM',sku=n,status='активна',
                     product_name='Тестовый товар '+('я'*200),article='T'*100,
                     imported_skus=[str(n),'100'],spend=1400,orders_sum=6000,drr=.23) for n in range(1,6)]
        rows += [dict(campaign_id=n,cabinet='LM',sku=n,status='активна, без ФБО',
                      import_status='на паузе',product_name='Тестовый товар '+('я'*200),
                      article='T'*100) for n in range(6,9)]
        report = module.analyse(rows, [], day='2026-12-03', month='2026-12')
        for row in report['selected']:
            row['quality_note'] = 'Каталог жалоб: '+('тест '*35)
        report['source_items'] = rows
        report['resume'] = {'items':[dict(status='resumed',campaign_id=n,cabinet='LM',
                                        before_drr=.3,drr=.09,google_verified=True) for n in range(1,4)]}
        text = module.render(report)
        self.assertLessEqual(len(text), 3900)
        self.assertIn('Возобновлена', text)
        self.assertIn('Расхождение статусов', text)
        self.assertIn('Тестовый товар', text)

    def test_missing_name_is_explicit_and_untrusted_text_stays_one_line(self):
        module = reporter()
        label = module.product_label(dict(sku=123,product_name=None))
        self.assertIn('Название товара не установлено', label)
        self.assertIn('SKU 123', label)
        self.assertNotIn('\n', module.product_label(dict(sku=123,product_name='Товар\n\n другой',article='A\nB')))
        self.assertLess(len(module.product_label(dict(sku=123,product_name='X'*5000,article='A'*5000))), 200)

    def test_source_failure_keeps_recovery_with_explicit_unknown_product(self):
        module = reporter()
        text = module.render({'day':'2026-12-03','unavailable':True,
                              'resume':{'items':[dict(status='unknown',campaign_id=21,cabinet='LM')]}})
        self.assertIn('Исход запуска неизвестен', text)
        self.assertIn('Название товара не установлено', text)

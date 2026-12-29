"""Owner-approved export without a draft column; no source or business network writes."""
import ast
import tempfile
import unittest
from pathlib import Path
from test_msp_data_sync import m

HEADER = ['мп', 'магазин', 'market_article', 'артикул_наш_▼', 'наименование 1С',
          'Кол-во выкупов', 'Дата выкупа', 'Дата отзыва', 'Кол-во отзывов',
          'Ссылка на отзыв', '', 'ID записи реестра']
ROW = ['wb', 'laser', '123456789', 'INT', 'Товар', '5', '20.12.2026', '', '2', '', '', 'registry-1']


class CurrentHeaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.c = m.dbopen(Path(self.tmp.name) / 'data.db')
        catalog = [['мп','магазин','market_article','артикул_мп','артикул_наш','артикул_наш_▼','наименование 1С'],
                   ['wb','laser','123456789','A','INT','int','Товар']]
        m.product(self.c, catalog, m.begin_run(self.c, 'product_catalog'))
        self.c.commit()

    def tearDown(self):
        self.c.close(); self.tmp.cleanup()

    def run_rows(self, rows):
        result = m.selfbuy(self.c, rows, m.begin_run(self.c, 'self_purchase'), {})
        self.c.commit()
        return result

    def test_current_header_import_and_repeat(self):
        rows = [HEADER, ROW]
        first = self.run_rows(rows)
        self.assertEqual((first['inserted'], first['rejected']), (1, 0))
        second = self.run_rows(rows)
        self.assertEqual((second['inserted'], second['updated'], second['unchanged']), (0, 0, 1))
        self.assertIsNone(self.c.execute('select review_draft from self_purchase').fetchone()[0])
        self.assertEqual(self.c.execute('select planned_review_count from self_purchase_plan_metrics').fetchone()[0], 2)

    def test_absent_draft_preserves_completed_history(self):
        old = [HEADER[:10] + ['Черновик отзывов'], ROW[:10] + ['historical draft']]
        self.run_rows(old)
        self.run_rows([HEADER, ROW])
        self.assertEqual(self.c.execute('select review_draft from self_purchase').fetchone()[0], 'historical draft')

    def test_absent_draft_preserves_plan_but_not_another_sku(self):
        planned = ROW.copy(); planned[6] = ''
        self.run_rows([HEADER[:10] + ['Черновик отзывов'], planned[:10] + ['historical plan draft']])
        self.run_rows([HEADER, planned])
        self.assertEqual(self.c.execute('select review_draft from self_purchase_plan').fetchone()[0], 'historical plan draft')
        other = planned.copy(); other[2] = '987654321'
        self.run_rows([HEADER, other])
        self.assertIsNone(self.c.execute('select review_draft from self_purchase_plan').fetchone()[0])

    def test_monitor_ast_no_longer_requires_retired_column(self):
        assert m.__file__ is not None
        tree = ast.parse(Path(m.__file__).read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'selfbuy')
        call = next(n for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == 'cols')
        mapping = ast.literal_eval(call.args[1])
        normalized = [m.hdr(x) for x in HEADER]
        for aliases in mapping.values():
            self.assertTrue(any(m.hdr(a) in normalized for a in aliases), aliases)
        self.assertNotIn('draft', mapping)

    def test_promoted_plan_does_not_lose_historical_draft(self):
        planned = ROW.copy(); planned[6] = ''
        self.run_rows([HEADER[:10] + ['Черновик отзывов'], planned[:10] + ['saved plan draft']])
        self.run_rows([HEADER, ROW])
        self.assertEqual(self.c.execute('select review_draft from self_purchase').fetchone()[0], 'saved plan draft')

    def test_reordered_columns_still_match_names(self):
        order = list(reversed(range(len(HEADER))))
        result = self.run_rows([[HEADER[i] for i in order], [ROW[i] for i in order]])
        self.assertEqual((result['inserted'], result['rejected']), (1, 0))


if __name__ == '__main__': unittest.main()

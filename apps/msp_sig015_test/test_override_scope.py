"""Cabinet-scoped optional table checks must not masquerade as MCP failures."""
import unittest
from apps.msp_sig015_test import test_distribution_balance as fixtures
from apps.msp_sig015_test import test_real_stocks as table_fixtures
from apps.msp_sig015_test.real_stocks import RealStocksReader, allows_distribution, BOOK, GID, TITLE
from apps.msp_sig015_test import distribution_balance as balance


class OverrideScopeTests(unittest.TestCase):
    def setUp(self):
        self.flow = fixtures.DistributionFlowTests()
        self.flow.setUp()

    def tearDown(self):
        self.flow.tearDown()

    def test_laser_skips_foreign_table_and_completes_shared_balance(self):
        transport = table_fixtures.Transport([['EXACT.01', 'foreign company', 0]])
        self.flow.fx.worker.real_stocks = RealStocksReader(transport).lookup
        self.flow.finish()
        evidence = self.flow.fx.evidence()
        self.assertEqual(evidence['real_stocks_override']['state'], 'not_applicable')
        self.assertEqual(evidence['final_action'], balance.MESSAGE)
        self.assertTrue(evidence['distribution_balance']['confirmed'])
        self.assertNotIn('real_stocks', evidence['errors'])
        self.assertEqual(transport.calls, [])
        self.assertEqual(self.flow.fx.removes, [])
        self.assertEqual(self.flow.fx.journal.rows[0]['action'], balance.MESSAGE)
        self.assertEqual(len(self.flow.fx.f.sent), 2)
        for message in self.flow.fx.f.sent:
            self.assertNotIn('пригодные данные MCP', message['text'])

    def test_unverified_scope_skip_is_reported_as_table_problem_not_mcp(self):
        self.flow.fx.worker.real_stocks = lambda item, evidence: dict(state='not_applicable')
        self.flow.finish()
        evidence = self.flow.fx.evidence()
        self.assertEqual(evidence['result'], 'read_error')
        self.assertIn('таблицу «Реальные остатки»', evidence['final_action'])
        self.assertNotIn('MCP', evidence['final_action'])
        self.assertFalse(any(name == 'marketplaces_dimensions_preview' for name, args in self.flow.calls))
        self.assertEqual(self.flow.fx.removes, [])

    def test_invalid_table_response_returns_specific_failure(self):
        self.flow.fx.worker.real_stocks = lambda item, evidence: None
        self.flow.finish()
        evidence = self.flow.fx.evidence()
        self.assertEqual(evidence['result'], 'read_error')
        self.assertIn('таблицу «Реальные остатки»', evidence['final_action'])
        self.assertEqual(self.flow.fx.removes, [])

    def test_scoped_skip_without_allocated_stock_reaches_distribution_diagnosis(self):
        self.flow.values.update({99: 0, 88: 0})
        self.flow.fx.worker.real_stocks = RealStocksReader(table_fixtures.Transport([])).lookup
        self.flow.finish()
        evidence = self.flow.fx.evidence()
        self.assertIn('situation4', evidence['facts'])
        self.assertFalse(evidence['distribution_balance']['confirmed'])
        self.assertEqual(evidence['final_action'], 'Программа «Маркетплейсы» не распределила остаток по карточке.')
        self.assertEqual(self.flow.fx.removes, [])

    def test_scope_skip_never_bypasses_applicable_or_unknown_cabinet(self):
        override = dict(state='not_applicable', book=BOOK, sheet_id=GID, title=TITLE)
        for store in ('ultra', 'novok', 'unknown', '', None):
            with self.subTest(store=store):
                self.assertFalse(allows_distribution(dict(store=store), override))
        self.assertTrue(allows_distribution(dict(store='laser'), override))
        for field in ('book', 'sheet_id', 'title'):
            wrong = dict(override)
            wrong[field] = 'foreign'
            self.assertFalse(allows_distribution(dict(store='laser'), wrong))

    def test_applicable_tables_keep_zero_unknown_and_duplicate_guards(self):
        for store in ('ultra', 'novok'):
            for state in ('zero', 'unknown', 'ambiguous', 'not_applicable', None):
                with self.subTest(store=store, state=state):
                    self.assertFalse(allows_distribution(dict(store=store), dict(state=state)))
            for state in ('not_found', 'positive'):
                self.assertTrue(allows_distribution(dict(store=store), dict(state=state)))

    def test_scoped_skip_with_balance_disabled_keeps_plain_diagnosis(self):
        self.flow.fx.worker.settings['shared_distribution_balance'] = False
        self.flow.fx.worker.real_stocks = RealStocksReader(table_fixtures.Transport([])).lookup
        self.flow.finish()
        self.assertIn('не распределила остаток', self.flow.fx.evidence()['final_action'])
        self.assertFalse(any(name == 'marketplaces_dimensions_preview' for name, args in self.flow.calls))
        self.assertEqual(self.flow.fx.removes, [])


if __name__ == '__main__':
    unittest.main()

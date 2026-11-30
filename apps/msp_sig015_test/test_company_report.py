"""Company stock is shared only by exact article/company within one signal."""
import copy,json,unittest
from typing import Any
from apps.msp_sig015_test import test_live as fixtures

class CompanyReportTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.LiveTests();self.f.setUp();self.w=self.f.worker
        self.item=dict(signal_id=991,item_key='current',store='ultra')
        self.e: Any=dict(catalog=dict(internal_article='DON.0231'),actual={},errors=dict(company='MCP read unavailable'),accounted=dict(company=dict(quantity=0,assumed_zero=True)))
    def tearDown(self):self.f.tearDown()
    def add(self,block=13,article='DON.0231',signal=991,quantity=80,when='2026-11-18T23:59:38',store='novok'):
        e=dict(catalog=dict(internal_article=article),actual=dict(company=dict(blockid=block,quantity=quantity,source_updated_at=when,read_at=self.f.clock)),errors={})
        self.f.f.db.execute('INSERT INTO sig015_test_items(item_key,signal_id,marketplace,store,sku,positions_json,state,evidence_json) VALUES(?,?,?,?,?,?,?,?)',('peer'+str(self.f.f.db.total_changes),signal,'wb',store,'peer','[]','done',json.dumps(e)))
        self.f.f.db.commit()
    def test_fresh_shared_company80_is_not_replaced_by_assumed0(self):
        self.add();self.w.known_company_for_report(self.item,self.e)
        self.assertEqual(self.e['accounted']['company']['quantity'],80)
        self.assertFalse(self.e['accounted']['company']['assumed_zero'])
        self.assertEqual(self.e['actual'],{})
        self.assertIn('company',self.e['errors'])
        self.assertTrue(self.e['company_reference']['report_only'])
    def test_never_borrow_other_company_article_signal_or_stale(self):
        for kw in [dict(block=2,store='laser'),dict(article='OTHER'),dict(signal=990),dict(when='2026-11-17T23:59:38')]:
            with self.subTest(kw=kw):
                self.add(**kw);e=copy.deepcopy(self.e);self.w.known_company_for_report(self.item,e)
                self.assertTrue(e['accounted']['company']['assumed_zero'])
    def test_own_numeric_quantity_always_wins(self):
        self.add();self.e['actual']['company']=dict(quantity=1);self.w.known_company_for_report(self.item,self.e)
        self.assertNotIn('company_reference',self.e)

class AttributionTests(unittest.TestCase):
    def setUp(self):self.f=fixtures.LiveTests();self.f.setUp()
    def tearDown(self):self.f.tearDown()
    def test_missing_cell_history_is_explicit_not_guessed(self):
        e=dict(facts=['situation6'],real_stocks_override=dict(url='table-link'))
        self.assertIn('(автор и время изменения не установлены)',self.f.worker.action(e))
    def test_verified_exact_cell_history_has_author_and_time(self):
        e=dict(facts=['situation6'],real_stocks_override=dict(url='table-link',article='DON.0231',cell='C19',cell_edit_history=dict(state='verified',source='google_cell_edit_history',article='DON.0231',cell='C19',quantity=0,author='Менеджер-1',edited_at='2026-11-20T16:27:00+03:00')))
        self.assertIn('(Менеджер-1, 20.11.26 в 16:27 МСК)',self.f.worker.action(e))
    def test_file_editor_or_other_cell_is_not_cell_author(self):
        for source,cell in [('drive_last_modifying_user','C19'),('google_cell_edit_history','C20')]:
            e=dict(facts=['situation6'],real_stocks_override=dict(url='table-link',article='DON.0231',cell='C19',cell_edit_history=dict(state='verified',source=source,article='DON.0231',cell=cell,quantity=0,author='not-proven',edited_at='2026-11-20T16:27:00+03:00')))
            self.assertNotIn('not-proven',self.f.worker.action(e))
            self.assertIn('не установлены',self.f.worker.action(e))

if __name__=='__main__':unittest.main()

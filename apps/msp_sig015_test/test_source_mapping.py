"""Regression: a signal item must not disappear with its filtered Google row."""
import copy,json,unittest
from types import SimpleNamespace
from apps.msp_sig015_test import test_live as fixtures

class MissingSourceTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.LiveTests();self.f.setUp()
        original=self.f.journal.source_snapshot
        self.valid=original(dict(sku='123'))
        self.f.journal.source_snapshot=lambda item:dict(self.valid,state='unknown',reason='Source exact-match count: 0',row=None,values=None)
        self.lookup_calls=[]
        def lookup(item):
            self.lookup_calls.append(item['sku'])
            return dict(state='matched',source='full_master',book='102UCSV0KZ4zlA-D1siATWfnL_Jgf4XFMV1rO9ChqFGQ',title='импорт цен',identity=['oz','laser','123'],internal_article='EXACT.01',product_name='Товар',observed_at=self.f.clock)
        self.f.worker.mapping_reader=SimpleNamespace(lookup=lookup)
    def tearDown(self):self.f.tearDown()
    def test_missing_filtered_row_still_checks_all_stocks_and_reports_positive_fbs(self):
        self.f.f.q=7;self.f.removed=True;self.f.positive_after=False
        self.f.worker.cycle();e=self.f.evidence()
        self.assertEqual(e['actual']['fbs']['quantity'],7)
        self.assertIn('situation1',e['facts'])
        self.assertEqual(e['source_snapshot']['sheet_snapshot']['state'],'unknown')
        self.assertEqual(e['identity_resolution']['source'],'full_master')
        self.assertEqual(self.lookup_calls,['123'])
        self.assertEqual(self.f.removes,[])
        self.assertEqual(len(self.f.f.sent),2)
        self.assertIn('фактически 7 шт.',self.f.journal.rows[0]['action'])
        self.assertEqual({name for name,args in self.f.f.calls},{'marketplaces_stock_get','marketplaces_stock_fbo_get','stocks_1c'})
        self.assertEqual(self.f.f.catalog.execute('SELECT internal_article FROM product_listing').fetchone()[0],'EXACT.01')

    def test_google_import_read_failure_uses_same_full_master_path(self):
        old=self.f.journal.source_snapshot
        self.f.journal.source_snapshot=lambda item:dict(old(item),reason='Source read unavailable: RuntimeError')
        self.test_missing_filtered_row_still_checks_all_stocks_and_reports_positive_fbs()

    def test_missing_local_catalog_uses_fresh_full_master(self):
        self.f.f.catalog.execute('DELETE FROM product_listing');self.f.f.catalog.commit()
        self.f.f.q=7;self.f.removed=True;self.f.positive_after=False
        self.f.worker.cycle()
        self.assertEqual(self.f.evidence()['actual']['fbs']['quantity'],7)
        self.assertEqual(self.f.f.catalog.execute('SELECT COUNT(*) FROM product_listing').fetchone()[0],0)

    def test_partial_import_row_with_blank_article_uses_full_master(self):
        self.f.journal.source_snapshot=lambda item:dict(self.valid,values=['oz','laser','123','','Товар'])
        self.test_missing_filtered_row_still_checks_all_stocks_and_reports_positive_fbs_without_unknown_snapshot()

    def test_missing_filtered_row_still_checks_all_stocks_and_reports_positive_fbs_without_unknown_snapshot(self):
        self.f.f.q=7;self.f.removed=True;self.f.positive_after=False
        self.f.worker.cycle()
        self.assertEqual(self.f.evidence()['actual']['fbs']['quantity'],7)
        self.assertIn('фактически 7 шт.',self.f.f.sent[0]['text'])

    def test_source_duplicate_or_wrong_identity_never_uses_fallback(self):
        for case in ('duplicate','wrong_identity'):
            with self.subTest(case=case):
                source=dict(self.f.f.db.execute('SELECT * FROM signals').fetchone());self.f.worker.ingest(source)
                item=dict(self.f.f.db.execute('SELECT * FROM sig015_test_items').fetchone())
                snap=self.f.journal.source_snapshot(item)
                if case=='duplicate':snap['reason']='Source exact-match count: 2'
                else:snap['identity']=['oz','novok','123']
                self.f.worker._sheet_snapshots[item['item_key']]=snap
                e=self.f.worker.inspect(item,source)
                self.assertIn('identity',e['errors']);self.assertEqual(self.lookup_calls,[]);self.assertEqual(self.f.f.calls,[])

    def test_foreign_master_identity_or_duplicate_is_not_a_zero_quantity(self):
        for state in ('foreign','ambiguous'):
            with self.subTest(state=state):
                original=self.f.worker.mapping_reader.lookup
                self.f.worker.mapping_reader=SimpleNamespace(lookup=lambda item:dict(original(item),identity=['oz','novok','123']) if state=='foreign' else dict(original(item),state='ambiguous'))
                source=dict(self.f.f.db.execute('SELECT * FROM signals').fetchone());self.f.worker.ingest(source)
                item=dict(self.f.f.db.execute('SELECT * FROM sig015_test_items').fetchone())
                self.f.worker._sheet_snapshots[item['item_key']]=self.f.journal.source_snapshot(item)
                e=self.f.worker.inspect(item,source)
                self.assertIn('identity',e['errors']);self.assertEqual(e['actual'],{});self.assertEqual(self.f.f.calls,[])
                self.f.worker.mapping_reader=SimpleNamespace(lookup=original)

    def test_current_mcp_wrong_sku_stops_before_fbo_and_company(self):
        original=self.f.f.mutate_response
        def wrong(tool,r):
            r=original(tool,r)
            if tool=='marketplaces_stock_get':r['live_stock']['sku']=999
            return r
        self.f.f.mutate_response=wrong;self.f.worker.cycle()
        self.assertIn('identity',self.f.evidence()['errors'])
        self.assertTrue(self.f.f.calls)
        self.assertEqual({n for n,p in self.f.f.calls},{'marketplaces_stock_get'})
        self.assertEqual(self.f.removes,[])

    def test_zero_stock_with_verified_master_still_uses_existing_sale_matrix_once(self):
        self.f.worker.cycle()
        self.assertEqual(len(self.f.removes),1)
        self.assertIn('появление FBS подтверждено',self.f.evidence()['final_action'])
        self.assertGreaterEqual(len(self.lookup_calls),3)
        self.f.worker.cycle();self.assertEqual(len(self.f.removes),1)

    def test_authorized_correction_preserves_old_claim_and_uses_new_daily_upsert_key(self):
        reader=self.f.worker.mapping_reader;self.f.worker.mapping_reader=None
        self.f.worker.cycle()
        old=self.f.journal.rows[0]['key'];self.f.worker.mapping_reader=reader
        self.f.removed=True;self.f.positive_after=False;self.f.f.q=7
        item=dict(self.f.f.db.execute('SELECT * FROM sig015_test_items').fetchone())
        source=dict(self.f.f.db.execute('SELECT * FROM signals').fetchone())
        e=self.f.worker.inspect(item,source);obj=self.f.worker.load_operation(item['item_key'])
        obj['mapping_recovery']=dict(rule='SIG015_SIGNAL_ITEM_REQUIRED_V1_20261127')
        self.f.worker.finish(item,obj,e,self.f.worker.action(e),'already_equal')
        self.assertEqual(self.f.journal.rows[0]['key'],old)
        self.assertNotEqual(self.f.journal.rows[-1]['key'],old)
        self.assertIn('фактически 7 шт.',self.f.evidence()['final_action'])
        self.assertEqual(self.f.removes,[])

class MasterReaderTests(unittest.TestCase):
    def test_named_headers_reordered_extra_columns_and_exact_cabinet(self):
        from apps.msp_sig015_test.source_mapping import MasterMappingReader
        calls=[]
        headers=['лишняя'+str(n) for n in range(180)]+['магазин','market_article','артикул_наш_▼','мп','наименование 1С']
        def read(area):
            calls.append(area)
            if area=="'импорт цен'!1:1":return [headers]
            if area.endswith(':FZ'):return [['market_article'],['123'],['123']]
            if area.endswith('2:GC2'):return [['']*180+['novok','123','OTHER','oz','Чужой']]
            if area.endswith('3:GC3'):return [['']*180+['laser','123','EXACT.01','oz','Товар']]
            raise AssertionError(area)
        reader=MasterMappingReader(read=read,clock=lambda:'2026-11-27T08:00:00Z')
        result=reader.lookup(dict(marketplace='oz',store='laser',sku='123'))
        self.assertEqual(result['state'],'matched',result)
        self.assertEqual(result['internal_article'],'EXACT.01')
        self.assertEqual(result['row'],3)
        self.assertEqual(result['identity'],['oz','laser','123'])
        self.assertEqual(len(calls),4)

    def test_duplicate_headers_rows_and_literal_sku_are_not_guessed(self):
        from apps.msp_sig015_test.source_mapping import MasterMappingReader
        headers=['мп','магазин','market_article','артикул_наш_▼']
        for case in ('headers','rows','leadingzero','changed'):
            with self.subTest(case=case):
                def read(area):
                    if area.endswith('1:1'):return [headers+(['market_article'] if case=='headers' else [])]
                    if area.endswith('C:C'):return [['market_article'],['0123' if case=='leadingzero' else '123']]+([['123']] if case=='rows' else [])
                    return [['oz','laser','999' if case=='changed' else '123','EXACT.01']]
                r=MasterMappingReader(read=read).lookup(dict(marketplace='oz',store='laser',sku='123'))
                self.assertNotEqual(r['state'],'matched',r)

class MasterProjectionTests(unittest.TestCase):
    def test_verified_master_mapping_survives_registry_refresh_over_stale_catalog(self):
        from apps.msp_signal_registry import journal
        identity=['wb','novok','800041043']
        proof=dict(rule='SIG015_SIGNAL_ITEM_REQUIRED_V1_20261127',state='confirmed',source='full_master',
            snapshot=dict(state='unknown',identity=identity,values=None),
            master_mapping=dict(state='matched',identity=identity,internal_article='DON.0254',book='102UCSV0KZ4zlA-D1siATWfnL_Jgf4XFMV1rO9ChqFGQ',title='импорт цен'),
            query_article='DON.0254',listing_article='DON.0254',
            current_card=dict(target=dict(marketplace='wb',blockid=3,nmID=800041043,offer_id='DON.0254',card_ids=[77]),cards=[dict(id=77,blockid_id=3,nmID=800041043,vendorCode='DON.0254')]))
        subject=dict(signal_id=1,marketplace='wb',store_key='novok',sku='800041043',internal_article='DON.0203',product_name='Старое',resolution_state='resolved',evidence_json='{}')
        action=dict(id=1,signal_id=1,marketplace='wb',cabinet='novok',offer_id='DON.0254',status='already_equal',observed_at='2026-11-27T08:00:00Z',evidence_json=json.dumps(dict(evidence=dict(identity_resolution=proof,catalog=dict(product_name='Актуальное')))))
        sources=dict(signals=[dict(id=1,type='SIG-015')],actions=[action])
        for wrong in (True,False):
            test=copy.deepcopy(subject);p=copy.deepcopy(sources)
            if wrong:
                e=json.loads(p['actions'][0]['evidence_json']);e['evidence']['identity_resolution']['master_mapping']['book']='foreign'
                p['actions'][0]['evidence_json']=json.dumps(e)
            journal._current_card_mapping([test],p)
            self.assertEqual(test['internal_article'],'DON.0203' if wrong else 'DON.0254')

if __name__=='__main__':unittest.main()

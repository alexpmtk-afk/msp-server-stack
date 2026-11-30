"""Seller stock may be on KGT/SGT/RFBS/custom warehouses, not just general FBS."""
import copy,json,unittest
from typing import Any
from apps.msp_sig015_test.test_worker import WorkerTests

class WarehouseTests(unittest.TestCase):
    def setUp(self):
        self.f=WorkerTests();self.f.setUp();self.f.q=0
        self.original=self.f.rpc;self.extra_quantity=12;self.extra_error=None;self.extra_type='sgt'
        def rpc(name,args):
            r: Any=self.original(name,args)
            if name=='marketplaces_stock_get':
                r['warehouses'].append(dict(general=0,warehouse_id=17,warehouse_type=self.extra_type,name='КГТ / крупногабарит'))
                r['cached_stocks']=[dict(warehouse_id=17,present=12,date_stock='2026-11-19')]
                r['cards'][0]['exept_stock']=0
                if args.get('warehouse_id')==17:
                    r['live_stock'].update(warehouse_id=17,stock=self.extra_quantity)
                    r['live_error']=self.extra_error
            return r
        self.f.worker.mcp=rpc
    def tearDown(self):self.f.tearDown()
    def evidence(self):
        self.f.worker.cycle();return json.loads(self.f.item()['evidence_json'])
    def test_positive_kgt_is_independently_verified_not_reported_as_zero(self):
        e=self.evidence()
        self.assertEqual(e['actual']['fbs']['quantity'],12)
        self.assertIn('situation1',e['facts']);self.assertNotIn('situation4',e['facts'])
        checks=[a for n,a in self.f.calls if n=='marketplaces_stock_get' and a.get('warehouse_id')==17]
        self.assertEqual(len(checks),2);self.assertTrue(any('offer_id' not in a for a in checks))
        self.assertEqual(e['warehouse_scan']['rows'][1]['quantity'],12)
        self.assertIn('КГТ',e['proposed_journal']['action'])
        self.assertNotIn('14 шт.',e['proposed_journal']['action'])

    def test_missing_regular_fbs_does_not_prevent_live_kgt_read(self):
        original=self.f.worker.mcp
        def missing(name,args):
            r=original(name,args)
            if name=='marketplaces_stock_get' and args.get('warehouse_id')!=17:
                r['live_stock']=None;r['live_error']='Нет остатка выбранного склада'
            return r
        self.f.worker.mcp=missing;e=self.evidence()
        self.assertEqual(e['actual']['fbs']['quantity'],12)
        self.assertIn('situation1',e['facts'])
        self.assertNotIn('situation4',e['facts'])
    def test_cached_positive_is_not_live_but_blocks_no_distribution_diagnosis(self):
        self.extra_quantity=None;self.extra_error='not available'
        e=self.evidence();self.assertNotIn('situation4',e['facts']);self.assertNotIn('situation5',e['facts'])
        self.assertTrue(e['warehouse_scan']['known_positive']);self.assertFalse(e['warehouse_scan']['verified_positive'])
        self.assertEqual(e['warehouse_scan']['rows'][1]['cached_quantity'],12)
    def test_other_seller_types_and_names_are_not_ignored(self):
        for kind in ('rfbs','sgt_showcase','custom_delivery'):
            self.extra_type=kind
            e=self.f.worker.inspect(dict(item_key='test',positions_json=json.dumps([dict(diagnostic=None)]),marketplace='oz',store='laser',sku='123'),dict(text='signal'))
            self.assertIn('situation1',e['facts'],kind)
    def test_wrong_extra_sku_never_becomes_positive_stock(self):
        original=self.f.worker.mcp
        def wrong(name,args):
            r=original(name,args)
            if name=='marketplaces_stock_get' and args.get('warehouse_id')==17:r['live_stock']['sku']=999
            return r
        self.f.worker.mcp=wrong;e=self.evidence()
        self.assertIn('identity',e['errors']);self.assertNotIn('situation1',e['facts'])
    def test_all_zero_warehouses_keep_original_zero_branch(self):
        self.extra_quantity=0;e=self.evidence()
        self.assertTrue(e['warehouse_scan']['complete'])
        self.assertIn('situation4',e['facts'])
    def test_positive_stocks_are_not_summed(self):
        self.f.q=2;e=self.evidence()
        self.assertEqual(e['actual']['fbs']['quantity'],2)
        self.assertEqual([r['quantity'] for r in e['warehouse_scan']['rows']],[2,12])

    def test_explicit_fbo_is_not_a_seller_warehouse(self):
        self.extra_type='fbo';e=self.evidence()
        self.assertFalse(any(a.get('warehouse_id')==17 for n,a in self.f.calls))
        self.assertFalse(e['warehouse_scan']['known_positive'])
        self.assertIn('situation4',e['facts'])

    def test_all_five_missing_reads_do_not_override_cached_kgt_positive(self):
        from apps.msp_sig015_test.read_retry import exhausted_fbs_diagnosis
        self.extra_quantity=None;e=self.evidence()
        e['actual'].pop('fbs',None)
        e['accounted']['fbs']=dict(quantity=0,assumed_zero=True)
        e['read_retry']=dict(attempts=dict(fbs=5),exhausted=['fbs'],pending=[],blocked=[],history=[dict(attempts=dict(fbs=n),quantities={}) for n in range(1,6)])
        e=exhausted_fbs_diagnosis(self.f.worker,{},e)
        self.assertNotIn('situation4',e['facts'])
        self.assertNotIn('diagnostic_fbs_zero',e)

if __name__=='__main__':unittest.main()

"""Separate seller listing identity from company article; no live I/O."""
import unittest,json
from typing import Any
from apps.msp_sig015_test.test_worker import WorkerTests

class SellerIdentityTests(unittest.TestCase):
    def test_report_heading_is_signal_name_without_service_parts(self):
        from apps.msp_sig015_test.worker import chunks
        texts=chunks(['Карточка один','Карточка два'],166,limit=190)
        self.assertTrue(texts)
        for text in texts:
            self.assertTrue(text.startswith('Сигнал: Карточки с обнуленными остатками\n\n'))
            self.assertNotIn('часть',text)
            self.assertNotIn('сигнал 166',text)
    def setUp(self):
        self.f=WorkerTests();self.f.setUp()
        self.f.catalog.execute('ALTER TABLE product_listing ADD COLUMN marketplace_article')
        self.f.catalog.execute("UPDATE product_listing SET marketplace_article='EXACT.01/1'")
        self.f.catalog.commit()
        original=self.f.rpc
        def rpc(name,args):
            r: Any=original(name,args)
            if name in ('marketplaces_stock_get','marketplaces_stock_fbo_get'):
                offer=args.get('offer_id','EXACT.01/1');r['target']['offer_id']=offer
                if 'cards' in r:
                    r['cards'][0]['offer_id']=offer
                    r['live_stock']['sku']=123 if offer=='EXACT.01/1' else 999
                    r['live_stock']['stock']=7 if offer=='EXACT.01/1' else 3
            return r
        self.f.worker.mcp=rpc
    def tearDown(self):self.f.tearDown()
    def evidence(self):
        self.f.worker.cycle()
        return json.loads(self.f.db.execute('SELECT evidence_json FROM sig015_test_items').fetchone()[0])
    def test_suffix_listing_gets_own_seven_not_other_sku_three_or_assumed_zero(self):
        e=self.evidence()
        self.assertEqual(e['actual'].get('fbs',{}).get('quantity'),7)
        self.assertNotIn('fbs',e['errors'])
        self.assertEqual(e['catalog']['internal_article'],'EXACT.01')
        self.assertTrue(all(a['offer_id']=='EXACT.01/1' for n,a in self.f.calls if n in ('marketplaces_stock_get','marketplaces_stock_fbo_get') and 'offer_id' in a))
        self.assertTrue(all(a['offer_id']=='EXACT.01' for n,a in self.f.calls if n=='stocks_1c'))
        second=[a for n,a in self.f.calls if n=='marketplaces_stock_get' and 'warehouse_id' in a][0]
        self.assertEqual(second['product_id'],77)
    def test_independent_product_id_read_is_required_in_normal_processing(self):
        e=self.evidence()
        checks=[a for n,a in self.f.calls if n=='marketplaces_stock_get' and 'offer_id' not in a]
        self.assertEqual(checks,[dict(marketplace='ozon',blockid=2,product_id=77,warehouse_id=9,refresh=True)])
        self.assertEqual(e['fbs_verification']['state'],'confirmed')
        self.assertEqual(e['raw']['fbs_control']['live_stock']['stock'],7)
    def test_wrong_returned_sku_is_still_rejected(self):
        orig=self.f.worker.mcp
        def wrong(name,args):
            r=orig(name,args)
            if name=='marketplaces_stock_get':r['live_stock']['sku']=999
            return r
        self.f.worker.mcp=wrong;e=self.evidence()
        self.assertNotIn('fbs',e['actual'])
        self.assertIn('SKU',e['errors']['fbs'])
        self.assertIn('identity',e['errors'])
        self.assertFalse(any(n in ('stocks_1c','marketplaces_stock_fbo_get') for n,a in self.f.calls))
    def test_missing_seller_article_does_not_fall_back_to_company_article(self):
        self.f.catalog.execute("UPDATE product_listing SET marketplace_article=NULL")
        e=self.evidence()
        self.assertIn('identity',e['errors'])
        self.assertEqual(self.f.calls,[])
    def test_different_control_quantity_is_preserved_but_does_not_confirm_zero(self):
        orig=self.f.worker.mcp
        def changed(name,args):
            r=orig(name,args)
            if name=='marketplaces_stock_get' and 'offer_id' not in args:r['live_stock']['stock']=8
            return r
        self.f.worker.mcp=changed;e=self.evidence()
        self.assertEqual(e['actual']['fbs']['quantity'],8)
        self.assertFalse(e['accounted']['fbs']['assumed_zero'])
        self.assertNotIn('situation5',e['facts'])
        self.assertIn('различаются',e['errors']['fbs'])
    def test_fbo_different_product_id_cannot_be_accepted(self):
        orig=self.f.worker.mcp
        def wrong(name,args):
            r=orig(name,args)
            if name=='marketplaces_stock_fbo_get':r['target']['product_id']=999
            return r
        self.f.worker.mcp=wrong;e=self.evidence()
        self.assertNotIn('fbo',e['actual'])
        self.assertIn('fbo',e['errors'])

if __name__=='__main__':unittest.main()

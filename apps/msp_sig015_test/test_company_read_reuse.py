"""Same-signal company measurements, using the real retry/lifecycle coordinator."""
import copy,json,unittest
from typing import Any
from apps.msp_sig015_test import test_live as fixtures

SCOPE=dict(company_id=2,department_id=4,permission_set_id=56)


class CompanyReuseTests(unittest.TestCase):
    def setUp(self):
        self.f: Any=fixtures.LiveTests();self.f.setUp();self.addCleanup(self.f.tearDown)
        self.f.settings.update(stock_read_retry=True,company_read_reuse=True,available_stock_policy=True)
        self.f.f.q=2;self.f.removed=True
        self.f.f.catalog.execute("UPDATE product_listing SET marketplace='wb'")
        self.f.f.catalog.execute("INSERT INTO product_listing VALUES('wb','laser','456','EXACT.01','Товар2')")
        self.f.f.db.execute("UPDATE signals SET text='🚨 Карточки с обнуленными остатками\nwb_laser_123_Товар\nwb_laser_456_Товар2'");self.f.f.db.commit()
        def snapshot(item):
            if item['sku']=='456':self.f.clock='2026-11-18T21:02:00Z'
            identity=['wb','laser',item['sku']]
            return dict(state='matched',spreadsheet_id='1NhhwgWeIKx-A7WAXwBS39PBZzoS2w3MpsKoyb1yoIMo',sheet_id=1707372995,identity=identity,values=[*identity,'EXACT.01','Товар',4,0,0])
        self.f.journal.source_snapshot=snapshot
        original=self.f.rpc;self.scope=copy.deepcopy(SCOPE);self.company_calls=0
        def rpc(name,args):
            response: Any=original(name,args);response['qrsite_scope']=copy.deepcopy(self.scope)
            if name in ('marketplaces_stock_get','marketplaces_stock_fbo_get'):
                response['target'].update(nmID=args['nmID'])
                if 'cards' in response:
                    response['cards'][0].update(nmID=args['nmID'],vendorCode='EXACT.01',chrtID=7)
                    response['live_stock']['chrtID']=7
            if name=='stocks_1c':
                self.company_calls+=1;response.update(blockid=2,offer_id='EXACT.01',aggregate=False,date='2026-11-19')
            return response
        self.f.worker.mcp=rpc

    def evidences(self):return [json.loads(r[0]) for r in self.f.f.db.execute('select evidence_json from sig015_test_items order by sku')]

    def test_two_cards_share_one_real_company_measurement_without_new_timestamp(self):
        self.f.worker.cycle();a,b=self.evidences()
        self.assertEqual(self.company_calls,1)
        self.assertEqual(a['actual']['company'],b['actual']['company'])
        self.assertNotEqual(b['actual']['company']['read_at'],self.f.clock)
        self.assertFalse(b['company_read_reuse']['new_measurement'])
        self.assertEqual(b['company_read_reuse']['mcp_calls'],0)
        self.assertNotIn('company',b['read_retry']['attempts'])
        self.assertEqual(len(self.f.journal.rows),2);self.assertEqual(self.f.removes,[])

    def test_direct_precommand_and_postcommand_inspections_still_read_company(self):
        self.f.worker.cycle();self.f.f.company=9
        source=dict(self.f.f.db.execute('select * from signals').fetchone())
        item=dict(self.f.f.db.execute("select * from sig015_test_items where sku='456'").fetchone())
        for _ in range(2):
            evidence=self.f.worker.inspect(item,source)
            self.assertEqual(evidence['actual']['company']['quantity'],9)
            self.assertNotIn('company_read_reuse',evidence)
        self.assertEqual(self.company_calls,3)

    def test_missing_current_scope_uses_real_company_reads(self):
        self.scope={};self.f.worker.cycle();self.assertEqual(self.company_calls,2)

    def test_disabled_feature_uses_real_company_reads(self):
        self.f.settings['company_read_reuse']=False;self.f.worker.cycle();self.assertEqual(self.company_calls,2)

    def test_unknown_company_keeps_five_actual_attempts_per_card(self):
        original=self.f.f.mutate_response
        def missing(tool,response):
            response=original(tool,response)
            if tool=='stocks_1c':response['results'][0]['quantity']=None
            return response
        self.f.f.mutate_response=missing;self.f.worker.cycle()
        for minute in (4,6,8,10):
            self.f.clock='2026-11-18T21:'+str(minute).zfill(2)+':00Z';self.f.worker.cycle()
        self.assertEqual(self.company_calls,10)
        for evidence in self.evidences():
            self.assertEqual(evidence['read_retry']['attempts']['company'],5)
            self.assertTrue(evidence['accounted']['company']['assumed_zero'])

    def test_source_guards_reject_foreign_scope_signal_unknown_or_command(self):
        from apps.msp_sig015_test.company_read_reuse import lookup
        self.f.worker.cycle();db=self.f.f.db
        row=db.execute("select o.* from sig015_live_operations o join sig015_test_items i using(item_key) where i.sku='123'").fetchone()
        original=json.loads(row['payload_json']);item=dict(db.execute("select * from sig015_test_items where sku='456'").fetchone());source=dict(db.execute('select * from signals').fetchone())
        args=dict(blockid=2,offer_id='EXACT.01',aggregate=False,page_size=50)
        self.assertIsNotNone(lookup(self.f.worker,item,source,args,SCOPE))
        for case in ('foreign_scope','foreign_signal','assumed_zero','command','wrong_article','unknown','inflight'):
            obj=copy.deepcopy(original)
            if case=='foreign_scope':obj['before']['raw']['company']['qrsite_scope']['company_id']=9
            if case=='foreign_signal':obj['before']['source']['id']=8
            if case=='assumed_zero':obj['before']['accounted']['company']['assumed_zero']=True
            if case=='command':obj['request_key']='fixture-command'
            if case=='wrong_article':obj['before']['raw']['company']['results'][0]['offer_id']='EXACT.01/copy'
            if case=='unknown':obj['before']['raw']['company']['results'][0]['quantity']=None
            if case=='inflight':obj['read_retry']['inflight']=True
            db.execute('update sig015_live_operations set payload_json=? where item_key=?',(json.dumps(obj),row['item_key']));db.commit()
            self.assertIsNone(lookup(self.f.worker,item,source,args,SCOPE),case)

    def test_feature_flag_rejects_non_boolean(self):
        import tempfile
        from pathlib import Path
        from apps.msp_sig015_test import runtime
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.json';path.write_text(json.dumps(dict(self.f.settings,company_read_reuse='yes')))
            with self.assertRaises(ValueError):runtime.settings_for(path)

    def test_company_reuse_requires_the_initial_retry_coordinator(self):
        import tempfile
        from pathlib import Path
        from apps.msp_sig015_test import runtime
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.json';path.write_text(json.dumps(dict(self.f.settings,stock_read_retry=False)))
            with self.assertRaises(ValueError):runtime.settings_for(path)

    def test_confirmed_zero_is_shared_as_zero_not_unknown(self):
        self.f.f.company=0;self.f.worker.cycle()
        self.assertEqual(self.company_calls,1)
        for evidence in self.evidences():
            self.assertEqual(evidence['actual']['company']['quantity'],0)
            self.assertFalse(evidence['accounted']['company']['assumed_zero'])

    def test_company_access_failure_in_a_peer_prevents_reuse(self):
        from apps.msp_sig015_test.company_read_reuse import lookup
        self.f.worker.cycle();db=self.f.f.db
        row=db.execute("select o.* from sig015_live_operations o join sig015_test_items i using(item_key) where i.sku='456'").fetchone()
        obj=json.loads(row['payload_json']);obj['before']['errors']['company']='MCP access denied HTTP403'
        db.execute('update sig015_live_operations set payload_json=? where item_key=?',(json.dumps(obj),row['item_key']));db.commit()
        source=dict(db.execute('select * from signals').fetchone())
        self.assertIsNone(lookup(self.f.worker,dict(item_key='third'),source,dict(blockid=2,offer_id='EXACT.01',aggregate=False,page_size=50),SCOPE))

    def test_company_echo_and_slice_must_agree_with_the_confirmed_observation(self):
        from apps.msp_sig015_test.company_read_reuse import lookup
        self.f.worker.cycle();db=self.f.f.db
        row=db.execute("select o.* from sig015_live_operations o join sig015_test_items i using(item_key) where i.sku='123'").fetchone()
        original=json.loads(row['payload_json']);item=dict(db.execute("select * from sig015_test_items where sku='456'").fetchone());source=dict(db.execute('select * from signals').fetchone())
        args=dict(blockid=2,offer_id='EXACT.01',aggregate=False,page_size=50)
        for case in ('foreign_raw_block','different_slice'):
            obj=copy.deepcopy(original);data=obj['before']['raw']['company']
            if case=='foreign_raw_block':data['blockid']=13
            else:data['date']='2026-11-18'
            key=next(k for k in obj['read_retry']['cache'] if json.loads(k)[0]=='stocks_1c')
            obj['read_retry']['cache'][key]=copy.deepcopy(data)
            db.execute('update sig015_live_operations set payload_json=? where item_key=?',(json.dumps(obj),row['item_key']));db.commit()
            self.assertIsNone(lookup(self.f.worker,item,source,args,SCOPE),case)


if __name__=='__main__':unittest.main()

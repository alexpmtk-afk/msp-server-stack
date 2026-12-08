"""Hermetic production SIG-015 lifecycle tests; no live transports."""
import copy,json,unittest
from apps.msp_sig015_test import test_worker as fixtures
from apps.msp_sig015_test.live import LiveWorker

class Journal:
    def __init__(self):self.rows=[];self.state='confirmed'
    def source_snapshot(self,item):return dict(state='matched',spreadsheet_id='1NhhwgWeIKx-A7WAXwBS39PBZzoS2w3MpsKoyb1yoIMo',sheet_id=1707372995,identity=['oz','laser',item['sku']],values=['oz','laser',item['sku'],'EXACT.01','Товар',19,0,0])
    def append(self,item,evidence,action):
        self.rows.append(dict(key=item['item_key'],action=action,evidence=copy.deepcopy(evidence)))
        return dict(state=self.state,range="'журнал'!A610:J610")

class LiveTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.WorkerTests();self.f.setUp();self.clock='2026-11-18T21:01:00Z'
        self.settings=dict(self.f.settings,test_mode=False,live_mode=True,live_cutoff='2026-11-18T21:00:00Z',live_authorization='owner-approved-SIG015-live',poll_seconds=60)
        self.journal=Journal();self.removes=[];self.removed=False;self.lose_reply=False;self.status='completed';self.positive_after=True
        self.f.q=0
        def mutate(tool,r):
            if tool=='marketplaces_stock_get':
                r['cards'][0].update(exept_stock=0 if self.removed else 1,exept_const=1,comment='распродажа ФБО')
                if self.removed and self.positive_after:r['live_stock']['stock']=3
            return r
        self.f.mutate_response=mutate
        self.worker=self.make()
    def tearDown(self):self.f.tearDown()
    def rpc(self,name,args):
        if name=='marketplaces_stock_exception_remove':
            self.removes.append(copy.deepcopy(args));self.removed=True
            if self.lose_reply:raise TimeoutError('fixture lost reply')
            return dict(job_id='4241fa10-85af-4988-8d7b-6134eee53ea3')
        if name=='marketplaces_stock_job_status':
            return dict(job_id=args['job_id'],request_key=self.removes[-1]['request_key'],
                target=dict(marketplace='ozon',blockid=2,offer_id='EXACT.01',card_ids=[77],product_id=77),
                status=self.status,kind='exception_remove',result=dict(changed_card_ids=[77],stock_sent=False))
        return self.f.rpc(name,args)
    def make(self):return LiveWorker(self.f.db,self.f.catalog,self.settings,self.rpc,self.f.telegram,lambda _:500,self.f.worker.registry,journal=self.journal,clock=lambda:self.clock)
    def evidence(self):return json.loads(self.f.db.execute('SELECT evidence_json FROM sig015_test_items').fetchone()[0])
    def test_positive_fbs_one_short_message_for_journal_owner_and_original(self):
        self.f.q=2
        self.worker.cycle()
        expected='Обнулённый остаток FBS в таблице не подтверждён: фактически 2 шт. Проверка: 19.11.2026 в 00:00 МСК.'
        self.assertEqual(self.journal.rows[0]['action'],expected)
        self.assertEqual(self.evidence()['final_action'],expected)
        self.assertEqual(len(self.f.sent),2)
        for sent in self.f.sent:
            self.assertEqual(sent['text'].split('123 · EXACT.01 · Товар\n',1)[1],expected)
        self.assertEqual(self.removes,[])

    def test_remove_once_then_final_stocks_google_and_both_messages(self):
        self.worker.cycle()
        self.assertEqual(len(self.removes),1)
        self.assertEqual(len(self.journal.rows),1)
        self.assertIn('Исключение удалено',self.journal.rows[0]['action'])
        self.assertIn('1С — 4 шт.; FBS — 3 шт.; FBO — 0 шт.',self.f.sent[0]['text'])
        self.assertNotIn('снял бы',self.f.sent[0]['text'].lower())
        self.assertNotIn('ТЕСТ',self.f.sent[0]['text'])
        self.assertIn('Запись в журнал сделана.',self.f.sent[0]['text'])
        self.assertEqual(len(self.f.sent),2)
        self.worker=self.make();self.worker.cycle()
        self.assertEqual(len(self.removes),1);self.assertEqual(len(self.journal.rows),1);self.assertEqual(len(self.f.sent),2)

    def test_known_fbo_one_with_old_data_and_rate_error_never_removes_exception(self):
        original=self.f.mutate_response
        def saved_one(tool,r):
            r=original(tool,r)
            if tool=='marketplaces_stock_get':
                r['cards'][0]['comment']='SIG-016 FBO sale; permanent FBS zero; source 123'
            if tool=='marketplaces_stock_fbo_get':
                r.update(fbo_stock=1,status='positive')
                r['source'].update(updated_at='2020-01-01T00:00:00',update_state=dict(error='API rate limit'))
            return r
        self.f.mutate_response=saved_one
        self.worker.cycle()
        self.assertEqual(self.removes,[])
        self.assertEqual(self.evidence()['accounted']['fbo']['quantity'],1)
        self.assertFalse(self.evidence()['accounted']['fbo']['assumed_zero'])
        self.assertIn('На FBO ещё 1 шт. Ждём распродажи',self.f.sent[0]['text'])
        self.assertNotIn('situation5',self.evidence()['facts'])
    def test_distribution_action_is_exact_google_I_and_message(self):
        self.removed=True;self.positive_after=False
        self.worker.cycle()
        self.assertEqual(self.removes,[])
        self.assertEqual(self.journal.rows[0]['action'],'Программа «Маркетплейсы» не распределила остаток по карточке.')
        self.assertIn(self.journal.rows[0]['action'],self.f.sent[0]['text'])

    def test_missing_local_sku_uses_exact_sheet_mapping_then_validates_live_sku(self):
        self.f.catalog.execute('DELETE FROM product_listing');self.f.catalog.commit()
        self.removed=True;self.positive_after=False
        self.worker.cycle()
        self.assertEqual(self.journal.rows[0]['action'],'Программа «Маркетплейсы» не распределила остаток по карточке.')
        self.assertEqual(self.evidence()['identity_resolution']['source'],'exact_google_source_row')
        self.assertEqual(self.f.catalog.execute('SELECT count(*) FROM product_listing').fetchone()[0],0)

    def test_sheet_mapping_with_wrong_sku_never_becomes_a_mutation(self):
        self.f.catalog.execute('DELETE FROM product_listing');self.f.catalog.commit()
        original=self.journal.source_snapshot
        def bad(item):
            snapshot=original(item);snapshot['values'][2]='999';return snapshot
        self.journal.source_snapshot=bad
        self.worker.cycle()
        self.assertEqual(self.removes,[]);self.assertEqual(self.f.calls,[])
        self.assertEqual(self.evidence()['result'],'read_error')
    def test_stale_wb_catalog_is_checked_by_nmid_before_any_article_stock(self):
        self.f.catalog.execute("UPDATE product_listing SET marketplace='wb',store='novok',marketplace_sku='800041043',internal_article='DON.0203'")
        self.f.db.execute("UPDATE signals SET text='🚨 Карточки с обнуленными остатками\nwb_novok_800041043_Грязный снег'")
        self.journal.source_snapshot=lambda item:dict(state='matched',spreadsheet_id='1NhhwgWeIKx-A7WAXwBS39PBZzoS2w3MpsKoyb1yoIMo',sheet_id=1707372995,identity=['wb','novok','800041043'],values=['wb','novok','800041043','don.0254','Грязный снег',41,0,0])
        def exact(name,args):
            self.f.calls.append((name,copy.deepcopy(args)))
            if name=='stocks_1c':
                self.assertEqual(args['offer_id'],'DON.0254')
                return dict(ost_type='1c',count=1,next_arguments=None,results=[dict(offer_id='DON.0254',blockid=13,quantity=41)],stock_actuality=[dict(blockid=13,updated_at=self.clock)])
            self.assertNotEqual(args.get('offer_id'),'DON.0203')
            target=dict(marketplace='wb',blockid=3,nmID=800041043,offer_id='DON.0254',card_ids=[77])
            if name=='marketplaces_stock_fbo_get':return dict(target=target,fbo_stock=0,source=dict(updated_at=self.clock))
            if getattr(self,'fail_address',False) and 'warehouse_id' in args:raise RuntimeError('temporary addressed read failure')
            return dict(target=target,cards=[dict(id=77,blockid_id=3,nmID=800041043,vendorCode='DON.0254',chrtID=7,exept_stock=0)],warehouses=[dict(general=1,warehouse_type='fbs',warehouse_id=9)],live_stock=dict(stock=18,warehouse_id=9,chrtID=7),live_error=None,live_checked_at=self.clock,timezone='UTC')
        self.worker.mcp=exact;self.worker.cycle();e=self.evidence()
        self.assertEqual(self.f.calls[0],('marketplaces_stock_get',dict(marketplace='wb',blockid=3,nmID=800041043,refresh=True)))
        self.assertEqual(e['catalog']['internal_article'],'DON.0254')
        self.assertEqual(e['actual']['fbs']['quantity'],18)
        self.assertEqual(e['actual']['company']['quantity'],41)
        self.assertEqual(e['identity_resolution']['catalog_before']['internal_article'],'DON.0203')
        self.assertEqual(self.f.catalog.execute('SELECT internal_article FROM product_listing').fetchone()[0],'DON.0203')
        self.assertEqual(self.removes,[])

    def test_preflight_known_quantity_is_not_lost_on_later_read_failure(self):
        self.fail_address=True
        self.test_stale_wb_catalog_is_checked_by_nmid_before_any_article_stock()
        e=self.evidence()
        self.assertIn('fbs',e['errors'])
        self.assertEqual(e['accounted']['fbs']['quantity'],18)
        self.assertFalse(e['accounted']['fbs']['assumed_zero'])

    def test_confirmed_wb_mapping_supplies_discovery_without_duplicate_rpc(self):
        self.worker.settings['initial_read_reuse']=True
        self.test_stale_wb_catalog_is_checked_by_nmid_before_any_article_stock()
        discovery=[args for name,args in self.f.calls if name=='marketplaces_stock_get' and 'warehouse_id' not in args]
        self.assertEqual(len(discovery),1,'A confirmed mapping response should supply metadata discovery')
        proof=self.evidence()['initial_read_reuse'][0]
        self.assertFalse(proof['new_measurement'])
        self.assertEqual(proof['observed_at'],self.clock)

    def test_mapping_reuse_never_replaces_next_inspections_fresh_reads(self):
        self.worker.settings['initial_read_reuse']=True
        self.test_stale_wb_catalog_is_checked_by_nmid_before_any_article_stock()
        item=dict(self.f.db.execute('SELECT * FROM sig015_test_items').fetchone())
        source=dict(self.f.db.execute('SELECT * FROM signals WHERE id=?',(item['signal_id'],)).fetchone())
        self.f.calls.clear()
        for _ in range(2):self.worker.inspect(item,source)
        preflights=[args for name,args in self.f.calls if name=='marketplaces_stock_get' and 'warehouse_id' not in args]
        addressed=[args for name,args in self.f.calls if name=='marketplaces_stock_get' and 'warehouse_id' in args]
        self.assertEqual(len(preflights),2)
        self.assertTrue(all('offer_id' not in args for args in preflights))
        self.assertEqual(len(addressed),2)

    def test_conflicting_ozon_mapping_stops_before_wrong_company_read(self):
        self.f.catalog.execute("UPDATE product_listing SET internal_article='STALE'")
        self.worker.cycle();self.assertEqual(self.f.calls,[]);self.assertEqual(self.removes,[])
        self.assertIn('identity',self.evidence()['errors'])

    def test_invalid_sheet_identity_is_not_ignored_when_catalog_exists(self):
        original=self.journal.source_snapshot
        def bad(item):
            snapshot=original(item);snapshot['values'][2]='999';return snapshot
        self.journal.source_snapshot=bad;self.worker.cycle()
        self.assertEqual(self.f.calls,[]);self.assertEqual(self.removes,[])
        self.assertIn('identity',self.evidence()['errors'])
    def test_unknown_mutation_never_replayed_including_restart(self):
        self.lose_reply=True
        self.worker.cycle();self.assertEqual(len(self.removes),1);self.assertEqual(self.f.sent,[])
        self.worker=self.make();self.clock='2026-11-18T21:03:00Z';self.worker.cycle();self.assertEqual(len(self.removes),1)
        self.clock='2026-11-18T22:03:00Z';self.worker.cycle()
        self.assertEqual(len(self.removes),1);self.assertEqual(len(self.f.sent),2)
        self.assertIn('не подтвержд',self.f.sent[0]['text'])
    def test_journal_unknown_is_not_claimed_written(self):
        self.removed=True;self.positive_after=False;self.journal.state='uncertain'
        self.worker.cycle()
        self.assertNotIn('Запись в журнал сделана.',self.f.sent[0]['text'])
        self.assertIn('Запись в журнал не подтверждена',self.f.sent[0]['text'])
    def test_old_source_cannot_become_a_live_mutation(self):
        self.settings['live_cutoff']='2026-11-18T21:00:02Z';self.worker=self.make();self.worker.cycle()
        self.assertEqual(self.removes,[]);self.assertEqual(self.journal.rows,[]);self.assertEqual(self.f.sent,[])
    def test_wait_then_followup_uses_final_values_without_resending_remove(self):
        self.positive_after=False;self.worker.cycle()
        self.assertEqual(len(self.removes),1);self.assertEqual(self.f.sent,[])
        self.clock='2026-11-18T21:03:00Z';self.positive_after=True
        # Fixture stock timestamps follow the controlled clock.
        original=self.f.mutate_response
        def fresh(tool,r):
            r=original(tool,r)
            if tool=='marketplaces_stock_get':r['live_checked_at']=self.clock
            return r
        self.f.mutate_response=fresh;self.worker.cycle()
        self.assertEqual(len(self.removes),1);self.assertEqual(len(self.f.sent),2)

if __name__=='__main__':unittest.main()

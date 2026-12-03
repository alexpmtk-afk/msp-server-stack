"""Cross-platform allocation balance; read-only diagnosis, not physical stock."""
import unittest
import copy
from datetime import datetime,timedelta
from apps.msp_sig015_test import test_live as fixtures
from apps.msp_sig015_test import distribution_balance as balance

class BalanceTests(unittest.TestCase):
    def test_all_platforms_and_cabinets_are_summed_together(self):
        rows=[dict(marketplace='wb',blockid=1,product_id=1,warehouse_id=10,chrtID=1,quantity=3),
              dict(marketplace='ozon',blockid=3,product_id=2,warehouse_id=20,chrtID=None,quantity=3)]
        result=balance.assess(6,rows)
        self.assertTrue(result['confirmed']);self.assertEqual(result['allocated'],6)
        self.assertEqual(result['difference'],0)

    def test_shortfall_at_most_two_or_any_excess_is_confirmed(self):
        for q,expected in ((6,True),(5,True),(4,True),(3,False),(7,True),(13,True),(100,True),(0,False)):
            with self.subTest(q=q):
                row=dict(marketplace='wb',blockid=1,product_id=1,warehouse_id=10,chrtID=1,quantity=q)
                self.assertEqual(balance.assess(6,[row])['confirmed'],expected)

    def test_same_observation_is_counted_once_but_different_warehouses_remain(self):
        row=dict(marketplace='wb',blockid=1,product_id=1,warehouse_id=10,chrtID=1,quantity=3)
        other=dict(row,warehouse_id=11)
        self.assertEqual(balance.assess(6,[row,row,other])['allocated'],6)

    def test_conflicting_duplicates_or_unknown_numbers_do_not_confirm(self):
        row=dict(marketplace='wb',blockid=1,product_id=1,warehouse_id=10,chrtID=1,quantity=6)
        for rows in ([row,dict(row,quantity=5)],[dict(row,quantity=None)],[dict(row,quantity=-1)]):
            with self.subTest(rows=rows):self.assertFalse(balance.assess(6,rows)['confirmed'])

class DistributionFlowTests(unittest.TestCase):
    def setUp(self):
        self.fx=fixtures.LiveTests();self.fx.setUp();self.fx.removed=True;self.fx.positive_after=False
        self.fx.settings['shared_distribution_balance']=True
        self.targets=[dict(marketplace='ozon',blockid=2,product_id=77,offer_id='EXACT.01',offer_id_mp='EXACT.01'),
                      dict(marketplace='wb',blockid=1,product_id=99,offer_id='EXACT.01',offer_id_mp='EXACT.01/copy'),
                      dict(marketplace='ozon',blockid=3,product_id=88,offer_id='EXACT.01',offer_id_mp='EXACT.01/copy')]
        self.calls=[];self.values={77:0,99:2,88:2};self.bad_identity=False;self.missing=False
        self.fx.worker=self.fx.make();original=self.fx.worker.mcp
        def rpc(name,args):
            self.calls.append((name,copy.deepcopy(args)))
            if name=='marketplaces_dimensions_preview':return dict(status='ready',offer_id='EXACT.01',targets=copy.deepcopy(self.targets))
            pid=args.get('product_id',args.get('nmID'))
            if name=='marketplaces_stock_get' and pid in (99,88):
                market='wb' if pid==99 else 'ozon';wid=10 if pid==99 else 20
                target=dict(marketplace=market,blockid=args['blockid'],offer_id='EXACT.01/copy',**({'nmID':pid} if market=='wb' else {'product_id':pid}))
                if self.bad_identity:target['blockid']=999
                card=dict(blockid_id=args['blockid'],**(dict(nmID=pid,vendorCode='EXACT.01/copy',chrtID=1) if market=='wb' else dict(product_id=pid,offer_id='EXACT.01/copy')))
                return dict(target=target,cards=[card],warehouses=[dict(warehouse_id=wid,warehouse_type='fbs',general=1,name='fixture')],cached_stocks=[],live_stock=None if self.missing else dict(stock=self.values[pid],warehouse_id=wid,**({'chrtID':1} if market=='wb' else {'sku':888})),live_error=None,live_checked_at=self.fx.clock)
            return original(name,args)
        self.fx.worker.mcp=rpc
        self.fx.worker.real_stocks=lambda item,e:dict(state='not_found')
    def tearDown(self):self.fx.tearDown()
    def scoped_reads(self):
        original=self.fx.worker.mcp
        def scoped(name,args):
            data=original(name,args)
            if isinstance(data,dict):data['qrsite_scope']=dict(company_id=2,department_id=4,permission_set_id=56)
            return data
        self.fx.worker.mcp=scoped;self.fx.worker.settings['stock_read_retry']=True

    def test_initial_read_reuse_keeps_independent_ozon_control(self):
        self.scoped_reads();self.fx.worker.settings['initial_read_reuse']=True
        self.finish()
        source_calls=[args for name,args in self.calls if name=='marketplaces_stock_get' and args.get('product_id')==77]
        self.assertFalse(any(args.get('refresh') is False for args in source_calls),'Metadata discovery should reuse the initial response')
        addressed=[args for args in source_calls if 'warehouse_id' in args and 'offer_id' in args]
        controls=[args for args in source_calls if 'warehouse_id' in args and 'offer_id' not in args]
        self.assertEqual(len(addressed),1)
        self.assertEqual(len(controls),2,'Initial and allocation phases both retain independent Ozon control')
        self.assertEqual(self.fx.evidence()['final_action'],balance.MESSAGE)
        self.assertEqual(self.fx.removes,[])

    def test_reuse_is_not_applied_retroactively_to_started_scan(self):
        self.scoped_reads();self.fx.worker.cycle()
        self.fx.worker.settings['initial_read_reuse']=True;self.finish()
        import json
        state=json.loads(self.fx.f.db.execute('SELECT payload_json FROM sig015_distribution_scans').fetchone()[0])
        self.assertFalse(any(h.get('outcome')=='reused_initial' for h in state['history']))

    def test_reuse_keeps_five_actual_unknown_reads_per_warehouse(self):
        self.scoped_reads();self.fx.worker.settings['initial_read_reuse']=True
        self.test_unknown_quantities_use_five_persisted_attempts_and_keep_raw_unknown()
        for pid in (99,88):
            actual=[args for name,args in self.calls if name=='marketplaces_stock_get' and args.get('product_id',args.get('nmID'))==pid and 'warehouse_id' in args]
            self.assertEqual(len(actual),5)
    def test_larger_bounded_slice_finishes_ready_reads_in_one_cycle(self):
        self.fx.worker.settings['distribution_slice_reads']=24
        self.fx.worker.cycle()
        self.assertEqual(self.fx.f.db.execute("SELECT state FROM sig015_test_items").fetchone()[0],'done')
        self.assertEqual(self.fx.removes,[])
        controls=[args for name,args in self.calls if name=='marketplaces_stock_get' and args.get('warehouse_id') and args.get('product_id') in (77,88) and 'offer_id' not in args]
        self.assertTrue(controls,'Independent Ozon control must not disappear')

    def test_confirmed_cache_hits_do_not_spend_network_slice_slots(self):
        self.scoped_reads();self.fx.worker.settings.update(initial_read_reuse=True,distribution_slice_reads=7)
        self.fx.worker.cycle()
        self.assertEqual(self.fx.f.db.execute('select state from sig015_test_items').fetchone()[0],'done')
        self.assertEqual(self.fx.evidence()['final_action'],balance.MESSAGE)
        self.assertEqual(self.fx.removes,[])

    def test_slice_elapsed_budget_yields_without_spending_an_attempt(self):
        self.fx.worker.cycle()
        item=dict(self.fx.f.db.execute('SELECT * FROM sig015_test_items LIMIT 1').fetchone())
        source=dict(self.fx.f.db.execute('SELECT * FROM signals WHERE id=?',(item['signal_id'],)).fetchone())
        e=self.fx.worker.load_operation(item['item_key'])['before'];times=iter((0,121))
        before=len(self.calls)
        self.assertIsNone(balance.step(self.fx.worker,item,source,e,monotonic=lambda:next(times)))
        self.assertEqual(len(self.calls),before)

    def test_fast_slice_preserves_five_unknown_attempts(self):
        self.fx.worker.settings['distribution_slice_reads']=24
        self.test_unknown_quantities_use_five_persisted_attempts_and_keep_raw_unknown()

    def finish(self):
        for _ in range(20):
            self.fx.worker.cycle()
            if self.fx.f.db.execute("SELECT count(*) FROM sig015_test_items WHERE state='pending'").fetchone()[0]==0:return
            self.fx.clock=(datetime.fromisoformat(self.fx.clock.replace('Z','+00:00'))+timedelta(seconds=121)).isoformat()
        self.fail('Diagnosis did not finish')
    def test_confirmed_phrase_reaches_google_registry_and_exact_original(self):
        self.finish()
        e=self.fx.evidence()
        self.assertEqual(e['final_action'],balance.MESSAGE)
        self.assertEqual(e['distribution_balance']['allocated'],4)
        self.assertEqual(self.fx.journal.rows[0]['action'],balance.MESSAGE)
        self.assertEqual(len(self.fx.f.sent),2)
        for message in self.fx.f.sent:
            self.assertIn(balance.MESSAGE,message['text']);self.assertNotIn('EXACT.01/copy',message['text'])
        self.assertEqual(self.fx.removes,[])

    def test_restart_reuses_scan_and_never_repeats_finished_reads(self):
        self.fx.worker.cycle()
        rpc=self.fx.worker.mcp;self.fx.worker=self.fx.make();self.fx.worker.mcp=rpc
        self.fx.worker.real_stocks=lambda item,e:dict(state='not_found')
        self.finish()
        self.assertEqual(sum(name=='marketplaces_dimensions_preview' for name,args in self.calls),1)
        before=len(self.calls);self.fx.worker.cycle();self.assertEqual(len(self.calls),before)
        import json
        self.assertEqual(json.loads(self.fx.f.sent[1]['reply_parameters'])['message_id'],500)

    def test_completed_shared_scan_rechecks_every_consumer_card(self):
        self.finish();e=self.fx.evidence();item=dict(self.fx.f.db.execute('SELECT * FROM sig015_test_items LIMIT 1').fetchone());source=dict(self.fx.f.db.execute('SELECT * FROM signals LIMIT 1').fetchone())
        import json
        state=json.loads(self.fx.f.db.execute('SELECT payload_json FROM sig015_distribution_scans').fetchone()[0])
        state['targets']=[t for t in state['targets'] if t['product_id']!=77]
        self.fx.f.db.execute('UPDATE sig015_distribution_scans SET payload_json=?',(json.dumps(state),));self.fx.f.db.commit()
        before=len(self.calls);result=balance.step(self.fx.worker,item,source,e)
        self.assertFalse(result['confirmed']);self.assertEqual(result['state'],'unknown')
        self.assertEqual(len(self.calls),before)

    def test_active_sale_exception_keeps_previous_wait_branch(self):
        self.fx.removed=False;self.fx.f.fbo=2
        self.finish()
        self.assertFalse(any(name=='marketplaces_dimensions_preview' for name,args in self.calls))
        self.assertEqual(self.fx.removes,[])

    def test_identity_validates_article_inside_card_not_only_target(self):
        target=self.targets[1]
        wrong=dict(target=dict(marketplace='wb',blockid=1,nmID=99,offer_id='EXACT.01/copy'),cards=[dict(blockid_id=1,nmID=99,chrtID=1,vendorCode='FOREIGN')])
        with self.assertRaises(ValueError):balance.identity(wrong,target)

    def test_journal_failure_is_not_hidden_by_compact_phrase(self):
        self.fx.journal.state='uncertain';self.finish()
        self.assertEqual(self.fx.evidence()['outcome_status'],'unknown')
        self.assertIn('Запись в журнал не подтверждена',self.fx.f.sent[1]['text'])

    def test_fbo_warehouse_never_enters_fbs_sum_even_if_cached(self):
        original=self.fx.worker.mcp
        def with_fbo(name,args):
            data=original(name,args)
            if name=='marketplaces_stock_get':
                data['warehouses'].append(dict(warehouse_id=999,warehouse_type='fbo',name='FBO'))
                data.setdefault('cached_stocks',[]).append(dict(warehouse_id=999,present=50))
            return data
        self.fx.worker.mcp=with_fbo;self.finish()
        self.assertTrue(self.fx.evidence()['distribution_balance']['confirmed'])
        self.assertFalse(any(args.get('warehouse_id')==999 for name,args in self.calls))

    def test_comment_is_not_lost_when_owner_delivery_is_uncertain(self):
        original=self.fx.worker.api
        def uncertain(method,args):
            if args['chat_id']==fixtures.fixtures.w.OWNER:raise TimeoutError('lost owner send')
            return original(method,args)
        self.fx.worker.api=uncertain;self.finish()
        self.assertEqual(len(self.fx.f.sent),1)
        self.assertIn(balance.MESSAGE,self.fx.f.sent[0]['text'])

    def test_excess_total_confirms_other_card_allocation(self):
        self.values[99]=3;self.values[88]=3
        self.finish()
        self.assertTrue(self.fx.evidence()['distribution_balance']['confirmed'])
        self.assertEqual(self.fx.evidence()['final_action'],balance.MESSAGE)

    def test_table_zero_and_active_exception_never_start_related_scan(self):
        self.fx.worker.real_stocks=lambda item,e:dict(state='zero',url='https://example.invalid/table')
        self.finish()
        self.assertFalse(any(name=='marketplaces_dimensions_preview' for name,args in self.calls))
        self.assertIn('таблицы',self.fx.evidence()['final_action'])

    def test_wrong_related_identity_is_not_a_distribution_confirmation(self):
        self.bad_identity=True;self.finish()
        self.assertFalse(self.fx.evidence()['distribution_balance']['confirmed'])
        self.assertIn('Проверка не завершена',self.fx.evidence()['final_action'])

    def test_unknown_warehouses_do_not_block_first_reads_of_other_cards(self):
        self.missing=True
        self.fx.worker.cycle();self.fx.worker.cycle()
        import json
        state=json.loads(self.fx.f.db.execute('SELECT payload_json FROM sig015_distribution_scans').fetchone()[0])
        missing_jobs=[j for j in state['jobs'] if j['kind']=='stock' and j['target']['product_id'] in (99,88)]
        self.assertEqual([j.get('attempt') for j in missing_jobs],[1,1])
        before=len(self.calls);self.fx.worker.cycle();self.assertEqual(len(self.calls),before)

    def test_unknown_quantities_use_five_persisted_attempts_and_keep_raw_unknown(self):
        self.missing=True;self.finish()
        result=self.fx.evidence()['distribution_balance']
        self.assertFalse(result['confirmed'])
        missing=[r for r in result['rows'] if r['assumed_zero']]
        self.assertEqual(len(missing),2)
        self.assertTrue(all(r['attempts']==5 and r['raw']['live_stock'] is None for r in missing))

    def test_catalog_connection_failure_uses_existing_five_check_gate(self):
        self.fx.worker.settings['mcp_failure_retry']=True
        original=self.fx.worker.mcp;attempts=[]
        def refused(name,args):
            if name=='marketplaces_dimensions_preview':attempts.append(args);raise PermissionError('denied')
            return original(name,args)
        self.fx.worker.mcp=refused;self.finish()
        self.assertEqual(len(attempts),5)
        self.assertEqual(len(self.fx.f.sent),2)
        self.assertIn('после 5 проверок',self.fx.f.sent[1]['text'])
        self.assertNotIn(balance.MESSAGE,self.fx.f.sent[1]['text'])

if __name__=='__main__':unittest.main()

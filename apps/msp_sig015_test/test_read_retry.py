"""Durable read retry tests; no network, sleeps, or external writes."""
import unittest,json
from typing import Any
from apps.msp_sig015_test import test_live as fixtures

class ReadRetryTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.LiveTests();self.f.setUp();self.f.removed=True;self.f.positive_after=False
        self.f.settings['stock_read_retry']=True
        self.clock='2026-11-18T21:01:00Z';self.f.clock=self.clock
        self.failures=1;self.calls=[];self.original=self.f.worker.mcp
        def rpc(name,args):
            self.calls.append(name)
            if name=='marketplaces_stock_fbo_get' and self.failures:
                self.failures-=1;raise RuntimeError('MCP read unavailable: RuntimeError')
            return self.original(name,args)
        self.f.worker.mcp=rpc
    def tearDown(self):self.f.tearDown()
    def tick(self,minute):self.f.clock='2026-11-18T21:'+str(minute).zfill(2)+':00Z';self.f.worker.clock=lambda:self.f.clock;self.f.worker.cycle()
    def test_failure_waits_two_minutes_then_only_failed_indicator_is_read(self):
        self.f.worker.cycle();self.assertEqual(self.f.f.sent,[]);self.assertEqual(self.f.journal.rows,[])
        before=list(self.calls);self.tick(2);self.assertEqual(self.calls,before)
        self.tick(3);self.assertEqual(self.calls,before+['marketplaces_stock_fbo_get'])
        self.assertEqual(len(self.f.f.sent),2);self.assertEqual(self.f.evidence()['read_retry']['attempts']['fbo'],2)
    def test_five_total_attempts_then_one_final_report(self):
        self.failures=99;self.f.worker.cycle()
        for minute in (3,5,7):self.tick(minute);self.assertEqual(self.f.f.sent,[])
        self.tick(9)
        self.assertEqual(self.calls.count('marketplaces_stock_fbo_get'),5)
        self.assertEqual(len(self.f.f.sent),2);self.assertIn('5',self.f.f.sent[0]['text'])
        self.assertTrue(self.f.evidence()['accounted']['fbo']['assumed_zero'])
        self.tick(11);self.assertEqual(self.calls.count('marketplaces_stock_fbo_get'),5)
    def test_confirmed_zero_and_one_are_not_retried(self):
        self.failures=0;self.f.f.fbo=1;self.f.worker.cycle();before=list(self.calls)
        self.tick(3);self.assertEqual(self.calls,before);self.assertEqual(self.f.evidence()['accounted']['fbo']['quantity'],1)

    def test_fbo_wait_over_ten_minutes_preserves_successful_positive_fbs_message(self):
        self.failures=99;self.f.f.q=18
        self.f.worker.cycle()
        for minute in (4,7,10,13):self.tick(minute)
        e=self.f.evidence()
        expected='Обнулённый остаток FBS в таблице не подтверждён: фактически 18 шт. Проверка: 19.11.2026 в 00:00 МСК.'
        self.assertEqual(e['final_action'],expected)
        self.assertNotIn('fbs',e['errors'])
        self.assertIn('situation1',e['facts'])
        self.assertEqual(e['accounted']['fbo']['quantity'],0)
        self.assertTrue(e['accounted']['fbo']['assumed_zero'])
        self.assertEqual(e['read_retry']['attempts'],dict(fbs=1,fbo=5,company=1))
        self.assertEqual(self.f.journal.rows[0]['action'],expected)
        for sent in self.f.f.sent:
            self.assertEqual(sent['text'].split('123 · EXACT.01 · Товар\n',1)[1],expected)
        self.assertEqual(self.f.removes,[])

    def test_restart_preserves_attempt_count_and_next_time(self):
        self.failures=99;self.f.worker.cycle();rpc=self.f.worker.mcp
        self.f.worker=self.f.make();self.f.worker.mcp=rpc
        self.tick(2);self.assertEqual(self.calls.count('marketplaces_stock_fbo_get'),1)
        self.tick(3);self.assertEqual(self.calls.count('marketplaces_stock_fbo_get'),2)
    def test_control_timeout_retries_fbs_without_erasing_known_quantity(self):
        self.failures=0;self.f.f.q=7;original=self.f.worker.mcp;controls=[]
        def timeout_once(name,args):
            if name=='marketplaces_stock_get' and 'offer_id' not in args:
                controls.append(dict(args))
                if len(controls)==1:raise RuntimeError('MCP timeout')
            return original(name,args)
        self.f.worker.mcp=timeout_once
        self.f.worker.cycle()
        self.assertEqual(self.f.f.sent,[])
        saved=self.f.worker.load_operation(self.f.f.item()['item_key'])
        self.assertEqual(saved['before']['accounted']['fbs']['quantity'],7)
        self.assertEqual(saved['read_retry']['pending'],['fbs'])
        self.tick(3)
        self.assertEqual(self.f.evidence()['fbs_verification']['state'],'confirmed')
        self.assertEqual(self.f.evidence()['read_retry']['attempts']['fbs'],2)
        self.assertEqual(self.f.evidence()['actual']['fbs']['quantity'],7)
        self.assertEqual(self.f.removes,[])
    def test_access_error_is_not_retried(self):
        self.f.worker.mcp=lambda name,args: (_ for _ in ()).throw(PermissionError('MCP access denied HTTP403'))
        self.f.worker.cycle();self.assertEqual(len(self.f.f.sent),2)
        self.assertFalse(self.f.evidence()['read_retry']['pending'])
        self.assertNotIn('1С — 0 шт.',self.f.f.sent[0]['text'])
    def test_missing_fbs_enters_table_chain_only_after_five_attempts(self):
        self.failures=0;original=self.f.worker.mcp;lookups=[]
        def missing(name,args):
            r=original(name,args)
            if name=='marketplaces_stock_get':
                r.update(live_stock=None,live_error='Нет остатка выбранного склада; это не означает ноль')
            return r
        self.f.worker.mcp=missing
        self.f.worker.real_stocks=lambda i,e:lookups.append(e) or dict(state='not_found')
        self.f.worker.cycle()
        for minute in (3,5,7):self.tick(minute);self.assertEqual(lookups,[]);self.assertEqual(self.f.f.sent,[])
        self.tick(9);e=self.f.evidence()
        self.assertEqual(len(lookups),1)
        self.assertEqual(e['final_action'],'Программа «Маркетплейсы» не распределила остаток по карточке.')
        self.assertNotIn('fbs',e['actual'])
        self.assertTrue(e['accounted']['fbs']['assumed_zero'])
        self.assertEqual(e['read_retry']['attempts']['fbs'],5)
        self.assertTrue(e['exception_check']['verified']);self.assertFalse(e['exception_check']['active'])
        self.assertEqual(self.f.removes,[])
    def test_null_response_is_retried_and_success_preserves_other_reads(self):
        self.failures=0;original=self.f.worker.mcp;seen=[]
        def null_once(name,args):
            response=original(name,args)
            if name=='stocks_1c':
                seen.append(name)
                if len(seen)==1:response['results'][0]['quantity']=None
            return response
        self.f.worker.mcp=null_once
        self.f.worker.cycle();self.assertEqual(self.f.f.sent,[])
        self.tick(3);self.assertEqual(len(seen),2);self.assertEqual(self.f.evidence()['accounted']['company']['quantity'],4)
    def test_exhausted_diagnosis_does_not_skip_table_zero_error_or_active_exception(self):
        from apps.msp_sig015_test.read_retry import exhausted_fbs_diagnosis
        import copy
        e: Any=dict(source_snapshot={},actual=dict(company=dict(quantity=4,source_updated_at='2026-11-19T00:00:00')),
            accounted=dict(fbs=dict(quantity=0,assumed_zero=True),fbo=dict(quantity=0)),
            exception_check=dict(verified=True,active=False,read_at=self.clock),errors=dict(fbs='no stock'),facts=[],
            read_retry=dict(attempts=dict(fbs=5),exhausted=['fbs'],pending=[],blocked=[],
                history=[dict(attempts=dict(fbs=n),quantities={}) for n in range(1,6)]))
        for change in ('active','unverified','four_attempts','wrong_identity','known_number'):
            b=copy.deepcopy(e)
            if change=='active':b['exception_check']['active']=True
            if change=='unverified':b['exception_check']['verified']=False
            if change=='four_attempts':b['read_retry']['attempts']['fbs']=4
            if change=='wrong_identity':b['read_retry']['blocked']=['fbs']
            if change=='known_number':b['actual']['fbs']=dict(quantity=1)
            self.assertNotIn('diagnostic_fbs_zero',exhausted_fbs_diagnosis(self.f.worker,{},b),change)
        for table,expected in [('zero','situation6'),('unknown',None),('ambiguous',None),('not_found','situation4')]:
            self.f.worker.real_stocks=lambda i,x,state=table:dict(state=state,url='verified-table')
            b=exhausted_fbs_diagnosis(self.f.worker,{},copy.deepcopy(e))
            self.f.worker.ingest(dict(self.f.f.db.execute('SELECT * FROM signals').fetchone()))
            item=dict(self.f.f.item());obj=dict(before=b,state='checked',sheet_snapshot={})
            self.f.worker.save(item,obj,'checked')
            self.f.worker.advance(item,b.get('source',{}))
            final=self.f.evidence()
            if expected:self.assertIn(expected,final['facts'])
            else:self.assertEqual(final['result'],'read_error');self.assertNotIn('situation4',final['facts'])
        self.assertEqual(self.f.removes,[])
    def test_interrupted_read_retains_spent_attempt_and_waits(self):
        self.failures=99;self.f.worker.cycle()
        row=self.f.f.db.execute('SELECT item_key,payload_json FROM sig015_live_operations').fetchone()
        obj=json.loads(row['payload_json']);obj['read_retry']['inflight']=True
        self.f.f.db.execute('UPDATE sig015_live_operations SET payload_json=?',(json.dumps(obj),));self.f.f.db.commit()
        self.tick(3);self.assertEqual(self.calls.count('marketplaces_stock_fbo_get'),1)
        self.tick(5);self.assertEqual(self.calls.count('marketplaces_stock_fbo_get'),2)

if __name__=='__main__':unittest.main()

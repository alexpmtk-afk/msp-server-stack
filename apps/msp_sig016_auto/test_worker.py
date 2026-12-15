"""Offline TDD tests. Never opens production databases or uses network."""
import importlib.util
import pathlib
import tempfile
import sqlite3
import unittest

HERE = pathlib.Path(__file__).parent

def load():
    spec = importlib.util.spec_from_file_location('sig016_worker', HERE / 'worker.py')
    assert spec is not None and spec.loader is not None
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m

class Parsing(unittest.TestCase):
    def test_real_multi_product_comma_separator(self):
        self.assertEqual(load().parse_items('oz_laser_ABC-1, oz_ultra_X-2'),
                         [('ozon','laser','ABC-1'),('ozon','ultra','X-2')])
    def test_strict_tokens_preserve_case(self):
        m = load()
        self.assertEqual(m.parse_items('Товары:\noz_laser_трн.02.039.9005.00.10\nwb_ultra_ABC-1'),
                         [('ozon','laser','трн.02.039.9005.00.10'), ('wb','ultra','ABC-1')])
        with self.assertRaises(ValueError):
            m.parse_items('oz_laser_A_extra')
        with self.assertRaises(ValueError):
            m.parse_items('oz_laser_A,garbage')

class Execution(unittest.TestCase):
    def setUp(self):
        self.m = load()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.db.execute('CREATE TABLE signals(id INTEGER PRIMARY KEY,type,received_at,text,source_url,message_id)')
        self.cat = sqlite3.connect(':memory:')
        self.cat.row_factory = sqlite3.Row
        self.cat.execute('CREATE TABLE product_listing(marketplace,store,internal_article,marketplace_sku,product_name)')
        self.cat.execute("INSERT INTO product_listing VALUES('oz','laser','ABC-1','123','Product')")
        self.db.execute("INSERT INTO signals VALUES(1,'SIG-016','2026-11-17T02:00:00Z','oz_laser_abc-1','https://t.me/c/3375632914/1',1)")
        self.db.commit()
        self.addCleanup(self.db.close)
        self.addCleanup(self.cat.close)
        self.calls, self.actions, self.sent = [], [], []
        self.stock = 9
        self.jobstate = 'confirmed'
        self.settings = dict(enabled=True, cutoff='2026-11-16T21:00:00Z',allowed_marketplaces=['ozon'],owner_authorization='Owner 2026-11-17 new SIG-016 and today missed')
    def live(self):
        return dict(target=dict(marketplace='ozon',blockid=2,offer_id='ABC-1',product_id=456),cards=[dict(id=456,blockid_id=2,offer_id='ABC-1',exept_stock=1,exept_const=1,exept_temp=0,auto_del=0)],warehouses=[dict(warehouse_id=99,general=1,warehouse_type='fbs')],live_stock=dict(stock=self.stock,sku=123,warehouse_id=99),live_error=None,live_checked_at='2026-11-17T10:00:00',timezone='Europe/Moscow')
    def rpc(self,name,args):
        self.calls.append((name,args))
        if name.endswith('stock_get'): return self.live()
        if name.endswith('fbs_zero'):
            self.stock = 0
            return dict(job_id='11111111-1111-1111-1111-111111111111',status='accepted')
        return dict(job_id='11111111-1111-1111-1111-111111111111',status=self.jobstate,target=dict(marketplace='ozon',blockid=2,offer_id='ABC-1',warehouse_id=99),result=dict(stock_confirmed=True,currently_matches=True))
    def worker(self, rpc=None, send=None, readback=None):
        return self.m.Worker(self.db,self.cat,self.settings,rpc or self.rpc,send or self.send,readback or (lambda mid,text: True),lambda *a,**kw:self.actions.append((a,kw)),pathlib.Path(self.tmp.name))
    def send(self,text):
        self.sent.append(text)
        return 42
    def state(self):
        return self.db.execute('SELECT state FROM sig016_auto_jobs ORDER BY signal_id').fetchone()[0]
    def test_real_registry_adapter_validates_structured_fields_offline(self):
        spec=importlib.util.spec_from_file_location('_registry_test','/home/hermes/.local/share/msp/signal-registry/registry.py')
        assert spec is not None and spec.loader is not None
        registry=importlib.util.module_from_spec(spec); spec.loader.exec_module(registry)
        db=sqlite3.connect(':memory:'); db.row_factory=sqlite3.Row
        self.addCleanup(db.close)
        db.executescript(registry.DDL)
        db.execute("INSERT INTO signals(chat_id,message_id,type,received_at,first_read_at,last_read_at,text,source_url) VALUES('source',1,'SIG-016','2026-11-17T02:00:00Z','now','now','oz_laser_abc-1','link')"); db.commit()
        w=self.m.Worker(db,self.cat,self.settings,self.rpc,self.send,lambda m,t:True,registry.record_action,pathlib.Path(self.tmp.name))
        w.cycle()
        row=db.execute('SELECT status,evidence_json FROM actions').fetchone()
        self.assertEqual(row['status'],'updated')
        import json
        details=json.loads(row['evidence_json'])['structured_details']
        self.assertEqual(details['stock_before'],9); self.assertEqual(details['stock_after'],0)
        self.assertEqual(details['external_job_id'],'11111111-1111-1111-1111-111111111111')
        self.assertTrue(details['verification_at'].endswith('+00:00'))

    def test_live_read_timestamp_requires_timezone_even_with_offset(self):
        def rpc(n,p):
            value=self.live(); value.pop('timezone'); value['live_checked_at']='2026-11-17T10:00:00+03:00'
            return value
        w=self.worker(rpc=rpc)
        for _ in range(3): w.cycle()
        self.assertEqual(self.state(),'failed')
        self.assertFalse(any(n.endswith('fbs_zero') for n,p in self.calls))

    def test_concurrent_cycle_cannot_reopen_claim(self):
        entered=[False]
        def rpc(n,p):
            if not entered[0]:
                entered[0]=True
                self.worker().cycle()
            return self.rpc(n,p)
        self.worker(rpc=rpc).cycle()
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)
        self.assertEqual(self.state(),'confirmed')

    def test_duplicate_and_restart_mutate_send_once(self):
        self.worker().cycle(); self.worker().cycle(); self.worker().cycle()
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)
        self.assertEqual(len(self.sent),1)

    def test_comment_hook_does_not_send_before_stock_settlement(self):
        from unittest.mock import Mock
        w=self.worker(); self.jobstate='accepted'
        comments=Mock(); w.comments=comments
        w.cycle()
        comments.deliver.assert_not_called()
        self.assertFalse(self.sent)

    def test_comment_hook_after_settlement_including_already_sent_owner_outbox(self):
        from unittest.mock import Mock
        w=self.worker(); w.cycle()
        comments=Mock()
        w.comments=comments
        w.cycle()
        comments.recover.assert_called_once()
        self.assertEqual(comments.deliver.call_count,1)
        self.assertEqual(len(self.sent),1)
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)

    def test_confirmed_audit_receipt_keeps_real_request_and_local_key(self):
        import json
        w=self.worker()
        w.audit_receipts=pathlib.Path(self.tmp.name)/'audit'
        w.cycle()
        files=list(w.audit_receipts.glob('*.json'))
        self.assertEqual(len(files),1)
        data=json.loads(files[0].read_text())
        self.assertEqual(data['local_operation_key'],self.db.execute('SELECT key FROM sig016_auto_jobs').fetchone()[0])
        self.assertIn('marketplaces_stock_get',data['verification'])
        self.assertEqual(data['arguments']['request_key'],'sig016-'+data['local_operation_key'])

    def test_confirmed_report_groups_human_market_store(self):
        self.worker().cycle()
        self.assertIn('Обнулены остатки FBS:\n\nOzon\nЛазер-мастер\n',self.sent[0])
        self.assertIn('123 (abc-1) — Product: было 9, стало 0 шт.',self.sent[0])

    def test_after_timestamp_before_before_never_confirms(self):
        def rpc(n,p):
            value=self.rpc(n,p)
            if n.endswith('stock_get') and self.stock==0:
                value['live_checked_at']='2026-11-16T10:00:00'
            return value
        w=self.worker(rpc=rpc)
        for _ in range(3):w.cycle()
        self.assertEqual(self.state(),'uncertain')

    def test_accepted_restart_status_only_no_premature_failure(self):
        self.jobstate='accepted'; self.worker().cycle()
        self.assertEqual(self.state(),'accepted'); self.assertFalse(self.sent)
        self.jobstate='confirmed'; self.worker().cycle()
        self.assertEqual(self.state(),'confirmed'); self.assertEqual(len(self.sent),1)
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)

    def test_independent_after_nonzero_never_positive(self):
        def rpc(n,p):
            result=self.rpc(n,p)
            if n.endswith('job_status'): self.stock=9
            return result
        w=self.worker(rpc=rpc)
        for _ in range(3): w.cycle()
        self.assertEqual(self.state(),'uncertain')
        self.assertNotIn('стало 0',self.sent[0])
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)

    def test_mcp_error_cannot_become_success(self):
        def rpc(n,p): return {'success':True,'data':{'isError':True,'structuredContent':self.live()}}
        w=self.worker(rpc=rpc)
        for _ in range(3): w.cycle()
        self.assertEqual(self.state(),'failed'); self.assertNotIn('стало 0',self.sent[0])
        with self.assertRaises(ValueError): self.m.unwrap({'success':False,'data':self.live()})
        self.assertEqual(self.m.unwrap({'content':[{'type':'text','text':'{"stock":0}'}]}),{'stock':0})

    def test_mutation_uncertainty_holds_later_signal_same_scope(self):
        def rpc(n,p):
            if n.endswith('fbs_zero'):
                self.calls.append((n,p)); raise TimeoutError()
            return self.rpc(n,p)
        self.worker(rpc=rpc).cycle()
        self.assertEqual(self.state(),'uncertain')
        self.db.execute("INSERT INTO signals VALUES(2,'SIG-016','2026-11-17T03:00:00Z','oz_laser_ABC-1','link',2)"); self.db.commit()
        self.worker().cycle()
        self.assertEqual(self.db.execute('SELECT state FROM sig016_auto_jobs WHERE signal_id=2').fetchone()[0],'held')
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)

    def test_submitting_restart_never_replays(self):
        self.jobstate='accepted'; self.worker().cycle()
        self.db.execute("UPDATE sig016_auto_jobs SET state='submitting'"); self.db.commit()
        self.worker().cycle()
        self.assertEqual(self.state(),'uncertain')
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)

    def test_cutoff_and_type_filter(self):
        self.db.execute("UPDATE signals SET received_at='2026-11-16T20:59:59Z'"); self.db.commit()
        w=self.worker(); w.cycle(); self.assertFalse(self.calls)
        self.db.execute("UPDATE signals SET received_at='2026-11-16T21:00:00Z', type='SIG-015'"); self.db.commit()
        w.cycle(); self.assertFalse(self.calls)
        self.db.execute("UPDATE signals SET type='SIG-016'"); self.db.commit()
        w.cycle(); self.assertEqual(self.state(),'confirmed')

    def test_exact_store_never_aliases_lm(self):
        self.db.execute("UPDATE signals SET text='oz_lm_abc-1'"); self.db.commit()
        self.worker().cycle(); self.assertEqual(self.state(),'unsupported'); self.assertFalse(self.calls)

    def test_mixed_unsupported_wb_one_honest_partial_report(self):
        self.db.execute("UPDATE signals SET text='oz_laser_abc-1\nwb_laser_abc-1'"); self.db.commit()
        self.worker().cycle()
        self.assertEqual(len(self.sent),1)
        self.assertIn('стало 0',self.sent[0]); self.assertIn('обнуление не подтверждено',self.sent[0])
        self.assertTrue(all(p.get('marketplace','ozon')=='ozon' for n,p in self.calls))

    def test_already_equal_permanent_flags_no_synthetic_job(self):
        self.stock=0; self.worker().cycle()
        self.assertEqual(self.state(),'already_equal')
        self.assertFalse(any(n.endswith('fbs_zero') for n,p in self.calls))
        import json
        job=json.loads(self.db.execute('SELECT payload FROM sig016_auto_jobs').fetchone()[0])
        self.assertNotIn('job_id',job)
        self.assertIn('Уже совпадает',self.sent[0])

    def test_ambiguous_catalog_no_mutation(self):
        self.cat.execute("INSERT INTO product_listing VALUES('ozon','laser','abc-1','999','Other')")
        w=self.worker()
        for _ in range(3): w.cycle()
        self.assertEqual(self.state(),'failed'); self.assertFalse(self.calls)

    def test_wrong_live_sku_never_mutates(self):
        def rpc(n,p):
            v=self.live(); v['live_stock']['sku']=999
            return v
        w=self.worker(rpc=rpc)
        for _ in range(3): w.cycle()
        self.assertEqual(self.state(),'failed')

    def test_sending_restart_becomes_uncertain_no_resend(self):
        self.worker().cycle()
        self.db.execute("UPDATE sig016_auto_outbox SET state='sending'"); self.db.commit()
        self.worker().cycle()
        self.assertEqual(self.db.execute('SELECT state FROM sig016_auto_outbox').fetchone()[0],'uncertain')
        self.assertEqual(len(self.sent),1)

    def test_outbox_uncertain_never_resends(self):
        def send(text): self.sent.append(text); raise TimeoutError()
        self.worker(send=send).cycle(); self.worker().cycle()
        self.assertEqual(len(self.sent),1)
        self.assertEqual(self.db.execute('SELECT state FROM sig016_auto_outbox').fetchone()[0],'uncertain')

    def test_outbox_readback_false_never_sent_or_resent(self):
        self.worker(readback=lambda mid,text:False).cycle(); self.worker().cycle()
        self.assertEqual(len(self.sent),1)
        row=self.db.execute('SELECT state,message_id FROM sig016_auto_outbox').fetchone()
        self.assertEqual(tuple(row),('uncertain',42))

    def test_receipt_failure_after_claim_never_reopens_mutation(self):
        w=self.worker(); original=w.receipt
        def fail_once(key,phase,payload):
            if phase=='submitting': raise OSError('fsync failed')
            return original(key,phase,payload)
        w.receipt=fail_once; w.cycle(); self.worker().cycle()
        self.assertEqual(self.state(),'uncertain')
        self.assertFalse(any(n.endswith('fbs_zero') for n,p in self.calls))

    def test_unknown_job_status_is_terminal_uncertain(self):
        self.jobstate='unknown'; self.worker().cycle()
        self.assertEqual(self.state(),'uncertain')
        self.assertNotIn('стало 0',self.sent[0])

    def test_restart_after_before_read_rechecks_and_finishes(self):
        w=self.worker(); self.jobstate='accepted'; w.cycle()
        row=self.db.execute('SELECT key,payload FROM sig016_auto_jobs').fetchone()
        import json
        job=json.loads(row['payload']); job.pop('job_id'); job['state']='read_before'
        self.db.execute("UPDATE sig016_auto_jobs SET state='read_before',payload=?",(json.dumps(job),)); self.db.commit()
        self.stock=9; self.jobstate='confirmed'; self.calls.clear()
        self.worker().cycle()
        self.assertEqual(self.state(),'confirmed')
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)

    def test_runtime_adapters_contract_offline(self):
        calls=[]
        class Result:
            returncode=0
            stdout='{"success":true,"data":{"structuredContent":{"ok":true}}}'
        def run(argv,**kw): calls.append(argv); return Result()
        self.assertEqual(self.m.real_mcp('marketplaces_stock_get',{'refresh':True},run=run),{'ok':True})
        self.assertEqual(calls[0][:3],['/home/hermes/.local/bin/hermes-qrsite','call','marketplaces_stock_get'])
        with self.assertRaises(ValueError): self.m.real_mcp('tools',{},run=run)
        def api(n,p): raise RuntimeError('Bad Request: message is not modified')
        self.assertTrue(self.m.telegram_readback(42,'text',api=api))
        self.assertFalse(self.m.telegram_readback(42,'text',api=lambda n,p:dict(message_id=42,chat=dict(id=-9),text='text')))

    def test_read_failure_retries_bounded_across_cycles(self):
        attempts = [0]
        def flaky(n,p):
            if n.endswith('stock_get'):
                attempts[0] += 1
                if attempts[0] < 3: raise RuntimeError('read timeout')
            return self.rpc(n,p)
        w=self.worker(rpc=flaky)
        w.cycle(); self.assertEqual(self.state(),'new'); self.assertFalse(self.sent)
        w.cycle(); self.assertEqual(self.state(),'new')
        w.cycle(); self.assertEqual(self.state(),'confirmed')

    def test_confirmed_full_roundtrip(self):
        w = self.worker(); w.cycle(); w.cycle()
        self.assertEqual(self.state(),'confirmed')
        self.assertEqual(len(self.sent),1)
        self.assertIn('было 9, стало 0',self.sent[0])
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)
        self.assertEqual(sum(n.endswith('stock_get') for n,p in self.calls),3)
        self.assertTrue(self.actions)
        self.assertTrue(list(pathlib.Path(self.tmp.name).glob('*.json')))

if __name__ == '__main__':
    unittest.main()

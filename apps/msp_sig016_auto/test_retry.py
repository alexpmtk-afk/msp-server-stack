"""Offline durable retry acceptance: in-memory SQLite, injected MCP/clock/delivery."""
import copy
import json
import pathlib
import sys
import unittest
from datetime import datetime, timedelta, timezone
from typing import Any, cast

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import test_worker as fixtures


class Comments:
    def __init__(self):
        self.notices = {}
        self.finals = []
        self.flushes = 0
    def recover(self):
        pass
    def deliver_notice(self, signal, notice_key, text):
        old = self.notices.setdefault(notice_key, text)
        assert old == text
    def flush_notices(self, signal):
        self.flushes += 1
    def deliver(self, signal):
        if signal['id'] not in self.finals:
            self.finals.append(signal['id'])


class Retry(unittest.TestCase):
    # Attributes initialized by the existing isolated Execution fixture.
    m: Any
    db: Any
    cat: Any
    tmp: Any
    calls: list[Any]
    actions: list[Any]
    sent: list[str]
    settings: dict[str, Any]
    jobstate: str
    stock: int
    setUp = fixtures.Execution.setUp
    send = fixtures.Execution.send
    state = fixtures.Execution.state

    def live(self) -> dict[str, Any]:
        return fixtures.Execution.live(cast(Any,self))

    def setup_retry(self, articles=('ABC-1',)):
        self.now = datetime(2026, 11, 18, tzinfo=timezone.utc)
        self.settings['retry_policy'] = dict(enabled=True, max_attempts=10,
            pause_seconds=300, activation_at='2026-11-18T00:00:00Z')
        self.db.execute("UPDATE signals SET received_at='2026-11-18T00:00:00Z',text=?",
                        ('\n'.join('oz_laser_'+a for a in articles),))
        for index, article in enumerate(articles[1:], 2):
            self.cat.execute('INSERT INTO product_listing VALUES(?,?,?,?,?)',
                             ('oz','laser',article,str(index*123),'Product '+article))
        self.db.commit()
        self.quantities = {a: 9 for a in articles}
        self.skus = {a: str((i+1)*123) for i,a in enumerate(articles)}
        self.jobs = {}
        self.bad = set()
        self.failure = lambda: TimeoutError('do not publish raw exception')
        self.comments = Comments()

    def rpc(self, name, params) -> dict[str, Any]:
        self.calls.append((name, copy.deepcopy(params)))
        article = params.get('offer_id') or self.jobs[params['job_id']]
        if article in self.bad:
            raise self.failure()
        if name.endswith('stock_get'):
            value = self.live()
            value['target']['offer_id'] = article
            value['cards'][0]['offer_id'] = article
            value['live_stock'].update(stock=self.quantities[article],sku=self.skus[article])
            return value
        if name.endswith('fbs_zero'):
            self.quantities[article] = 0
            job_id = '11111111-1111-1111-1111-'+str(len(self.jobs)+1).zfill(12)
            self.jobs[job_id] = article
            return dict(job_id=job_id,status='accepted')
        return dict(job_id=params['job_id'],status=self.jobstate,
            target=dict(marketplace='ozon',blockid=2,offer_id=article,warehouse_id=99),
            result=dict(stock_confirmed=True,currently_matches=True))

    def worker(self, rpc=None, send=None):
        return self.m.Worker(self.db,self.cat,self.settings,rpc or self.rpc,send or self.send,
            lambda m,t:True,lambda *a,**kw:self.actions.append((a,kw)),
            pathlib.Path(self.tmp.name),comments=self.comments,clock=lambda:self.now)

    def cycle_row(self):
        return self.db.execute('SELECT * FROM sig016_retry_cycles WHERE signal_id=1').fetchone()

    def test_structural_cli_and_envelope_classification(self):
        import subprocess
        from types import SimpleNamespace
        technical = [
            {'success':False,'error':'QRsite HTTP 503'},
            {'success':False,'error':'QRsite 429: Rate limit'},
            {'success':False,'error':'QRsite transport unavailable'},
            {'isError':True,'content':[{'type':'text','text':'{"status_code":502,"detail":"upstream"}'}]},
            {'isError':True,'structuredContent':{'status_code':503,'detail':'upstream'}},
            {'status':'uncertain','error':'Ozon не вернул точную пару товар–склад'},
        ]
        for value in technical:
            with self.subTest(value=value), self.assertRaises(self.m.MCPTechnicalError):
                self.m.unwrap(value)
        for value in [
            {'success':False,'error':'QRsite HTTP 403'},
            {'success':False,'error':'MCP tool execution failed'},
            {'success':False,'error':'unknown timeout-like failure'},
            {'isError':True,'content':[{'type':'text','text':'{"status_code":400,"detail":"business"}'}]},
        ]:
            with self.subTest(value=value), self.assertRaises(ValueError) as exc:
                self.m.unwrap(value)
            self.assertNotIsInstance(exc.exception,self.m.MCPTechnicalError)
        def run(argv,**kwargs):
            return SimpleNamespace(returncode=1,stdout=json.dumps(technical[0]),stderr='secret')
        with self.assertRaises(self.m.MCPTechnicalError) as exc:
            self.m.real_mcp('marketplaces_stock_get',{},run=run)
        self.assertNotIn('secret',str(exc.exception))
        def timeout(argv,**kwargs):
            raise subprocess.TimeoutExpired(argv,110,output='secret')
        with self.assertRaises(self.m.MCPTechnicalError) as exc:
            self.m.real_mcp('marketplaces_stock_get',{},run=timeout)
        self.assertNotIn('secret',str(exc.exception))
        def unknown(argv,**kwargs):
            return SimpleNamespace(returncode=1,stdout='',stderr='secret')
        with self.assertRaises(RuntimeError):
            self.m.real_mcp('marketplaces_stock_get',{},run=unknown)

    def test_uncertain_mutation_response_preserves_uuid_and_reconciles_without_resend(self):
        self.setup_retry()
        def rpc(n,p):
            value=self.rpc(n,p)
            if n.endswith('fbs_zero'):
                self.quantities['ABC-1']=9
                value.update(status='uncertain',error='Ozon не вернул точную пару товар–склад')
            return value
        self.worker(rpc=rpc).cycle()
        row=self.db.execute('SELECT * FROM sig016_auto_jobs').fetchone()
        job=json.loads(row['payload'])
        self.assertEqual(row['state'],'retry_wait')
        self.assertEqual(job['mutation_status'],'uncertain')
        self.assertIn('job_id',job)
        self.assertNotIn('accepted',job['detail'].lower())
        self.now+=timedelta(seconds=300)
        self.quantities['ABC-1']=0
        self.worker().cycle()
        self.assertEqual(self.state(),'confirmed')
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)

    def test_unknown_mutation_timeout_never_replays_and_live_is_not_before(self):
        self.setup_retry()
        def rpc(n,p):
            if n.endswith('fbs_zero'):
                self.calls.append((n,p)); raise TimeoutError('unknown mutation')
            return self.rpc(n,p)
        self.worker(rpc=rpc).cycle()
        self.assertIn('актуальный остаток неизвестен',next(iter(self.comments.notices.values())))
        self.assertNotIn('осталось 9',next(iter(self.comments.notices.values())))
        self.now+=timedelta(seconds=300)
        self.worker(rpc=rpc).cycle()
        self.assertEqual(self.state(),'retry_wait')
        self.assertIn('осталось 9',list(self.comments.notices.values())[-1])
        self.now+=timedelta(seconds=300); self.quantities['ABC-1']=0
        self.worker(rpc=rpc).cycle()
        self.assertEqual(self.state(),'already_equal')
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)
        job=json.loads(self.db.execute('SELECT payload FROM sig016_auto_jobs').fetchone()[0])
        self.assertNotIn('job_id',job)
        self.assertEqual(job['before'],9)
        self.assertEqual(job['request_key'],'sig016-'+job['key'])

    def test_known_uuid_status_outage_still_reads_live_and_settles_observed_zero(self):
        self.setup_retry()
        def rpc(n,p):
            if n.endswith('job_status'):
                self.calls.append((n,p)); raise TimeoutError()
            return self.rpc(n,p)
        self.worker(rpc=rpc).cycle()
        self.assertEqual(self.state(),'already_equal')
        self.assertEqual(len(self.sent),1)
        self.assertFalse(self.comments.notices)
        self.assertEqual(sum(n.endswith('stock_get') for n,p in self.calls),3)
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)

    def test_pending_accepted_is_not_failed_and_does_not_consume_rounds(self):
        self.setup_retry(); self.jobstate='pending'
        def rpc(n,p):
            value=self.rpc(n,p)
            if n.endswith('fbs_zero'):
                self.quantities['ABC-1']=9
            return value
        for _ in range(12):
            self.worker(rpc=rpc).cycle(); self.now+=timedelta(seconds=15)
        self.assertEqual(self.state(),'accepted')
        self.assertEqual(self.cycle_row()['attempt'],1)
        self.assertFalse(self.comments.notices); self.assertFalse(self.sent)
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)
        self.jobstate='confirmed'; self.quantities['ABC-1']=0
        self.worker().cycle()
        self.assertEqual(self.state(),'confirmed')
        self.assertEqual(len(self.sent),1)

    def test_ten_total_rounds_full_tenth_title_and_one_owner_no_eleventh(self):
        self.setup_retry(('ABC-1','B','C')); self.bad={'B','C'}
        for n in range(10):
            self.worker().cycle()
            self.assertEqual(self.cycle_row()['attempt'],n+1)
            self.now+=timedelta(seconds=300)
        self.assertEqual(len(self.comments.notices),10)
        self.assertEqual(len(self.sent),1)
        final=list(self.comments.notices.values())[-1]
        self.assertEqual(self.sent[0],final)
        title=final.splitlines()[0]
        for value in ('246 (B)','369 (C)','обнуление FBS не подтверждено'):
            self.assertIn(value,title)
        self.assertIn('123 (ABC-1)',final)
        self.assertNotIn('123 (ABC-1)',title)
        self.assertFalse(self.comments.finals)
        count=len(self.calls)
        for _ in range(4): self.worker().cycle()
        self.assertEqual(len(self.calls),count)
        self.assertEqual(len(self.sent),1); self.assertEqual(len(self.comments.notices),10)
        rounds=self.db.execute('SELECT * FROM sig016_retry_rounds ORDER BY attempt').fetchall()
        self.assertEqual(len(rounds),10)
        for row in rounds[:-1]:
            self.assertGreaterEqual(self.m.timestamp(row['next_due_at']),self.m.timestamp(row['completed_at'])+timedelta(seconds=300))
        self.assertIsNone(rounds[-1]['next_due_at'])

    def test_early_recovery_stops_and_one_final_comment(self):
        self.setup_retry(('ABC-1','B')); self.bad={'B'}
        self.worker().cycle(); self.now+=timedelta(seconds=300); self.bad.clear()
        self.worker().cycle()
        self.assertEqual(self.cycle_row()['state'],'success')
        count=len(self.calls)
        self.now+=timedelta(days=2); self.worker().cycle()
        self.assertEqual(len(self.calls),count)
        self.assertEqual(len(self.comments.notices),1)
        self.assertEqual(self.comments.finals,[1])
        self.assertEqual(len(self.sent),1)

    def test_pause_measured_after_rpc_completion_not_start(self):
        self.setup_retry()
        start=self.now
        def rpc(n,p):
            self.now+=timedelta(seconds=47)
            raise TimeoutError()
        self.worker(rpc=rpc).cycle()
        row=self.cycle_row()
        self.assertEqual(self.m.timestamp(row['first_at']),start)
        self.assertEqual(self.m.timestamp(row['next_due_at']),self.now+timedelta(seconds=300))
        self.now+=timedelta(seconds=299); self.worker().cycle()
        self.assertEqual(self.cycle_row()['attempt'],1)
        self.now+=timedelta(seconds=1); self.worker().cycle()
        self.assertEqual(self.cycle_row()['attempt'],2)

    def test_new_signal_cannot_reset_retry_wait_or_exhaustion(self):
        self.setup_retry(); self.bad={'ABC-1'}
        self.worker().cycle()
        self.db.execute("INSERT INTO signals VALUES(2,'SIG-016','2026-11-18T01:00:00Z','oz_laser_abc-1','link',2)")
        self.db.commit(); count=len(self.calls)
        self.worker().cycle()
        self.assertEqual(len(self.calls),count)
        self.assertEqual(self.db.execute('SELECT state FROM sig016_auto_jobs WHERE signal_id=2').fetchone()[0],'held')
        for _ in range(9):
            self.now+=timedelta(seconds=300); self.worker().cycle()
        self.db.execute("INSERT INTO signals VALUES(3,'SIG-016','2026-11-18T02:00:00Z','oz_laser_ABC-1','link',3)")
        self.db.commit(); count=len(self.calls); self.worker().cycle()
        self.assertEqual(len(self.calls),count)
        self.assertEqual(self.db.execute('SELECT state FROM sig016_auto_jobs WHERE signal_id=3').fetchone()[0],'held')
        self.assertEqual(self.cycle_row()['attempt'],10)

    def test_nontechnical_failures_never_get_mcp_round_notices(self):
        self.setup_retry()
        self.bad={'ABC-1'}; self.failure=lambda:PermissionError('rights')
        self.worker().cycle()
        self.assertEqual(self.state(),'failed')
        self.assertFalse(self.comments.notices)
        self.assertEqual(len(self.sent),1)
        self.assertNotIn('Сбой MCP QRsite',self.sent[0])

    def test_unsupported_market_never_calls_mcp_or_has_technical_notice(self):
        self.setup_retry(); self.db.execute("UPDATE signals SET text='wb_laser_ABC-1'"); self.db.commit()
        self.worker().cycle()
        self.assertEqual(self.state(),'unsupported')
        self.assertFalse(self.calls); self.assertFalse(self.comments.notices)

    def test_historical_delivered_owner_and_comment_never_reopen(self):
        self.setup_retry()
        self.settings.pop('retry_policy')
        self.m.Worker(self.db,self.cat,self.settings,self.rpc,self.send,lambda m,t:True,
            lambda *a,**kw:None,pathlib.Path(self.tmp.name)).cycle()
        self.setup_retry()
        # Historical state is sacrosanct even if an old payload is nonterminal.
        self.db.execute("UPDATE sig016_auto_jobs SET state='new'")
        self.db.commit(); count=len(self.calls)
        self.worker().cycle()
        self.assertEqual(len(self.calls),count)
        self.assertEqual(len(self.sent),1)
        self.assertEqual(self.db.execute('SELECT count(*) FROM sig016_retry_cycles').fetchone()[0],0)

    def test_local_receipt_timeout_is_not_mcp_failure(self):
        self.setup_retry(); w=self.worker(); original=w.receipt
        def receipt(key,phase,payload):
            if phase.startswith('retry_rpc_'): raise TimeoutError('local fs timeout')
            return original(key,phase,payload)
        w.receipt=receipt; w.cycle()
        self.assertFalse(self.comments.notices)
        self.assertEqual(self.state(),'failed')
        self.assertNotIn('Сбой MCP QRsite',self.sent[0])

    def test_incomplete_successful_response_is_technical_not_wrong_identity(self):
        self.setup_retry()
        self.worker(rpc=lambda n,p:{}).cycle()
        self.assertEqual(self.state(),'retry_wait')
        self.assertEqual(len(self.comments.notices),1)

    def test_wrong_identity_business_and_catalog_do_not_retry_as_technical(self):
        self.setup_retry(('ABC-1','B','C'))
        self.cat.execute("DELETE FROM product_listing WHERE internal_article='B'")
        def rpc(n,p):
            if p.get('offer_id')=='C':
                return {'success':False,'error':'QRsite 400: Business restriction'}
            value=self.rpc(n,p)
            value['target']['blockid']=1
            return value
        self.worker(rpc=rpc).cycle()
        self.assertFalse(self.comments.notices)
        self.assertFalse(any(n.endswith('fbs_zero') for n,p in self.calls))
        self.assertEqual(len(self.sent),1)
        self.assertNotIn('Сбой MCP QRsite',self.sent[0])

    def test_saved_integration_error_in_status_with_positive_live_retries_no_write(self):
        self.setup_retry()
        def rpc(n,p):
            value=self.rpc(n,p)
            if n.endswith('fbs_zero'): self.quantities['ABC-1']=9
            if n.endswith('job_status'):
                value.update(status='uncertain',error='Ozon не вернул точную пару товар–склад',stock_sent=None)
            return value
        for n in range(10):
            self.worker(rpc=rpc).cycle()
            self.assertEqual(len(self.comments.notices),n+1)
            self.now+=timedelta(seconds=300)
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)
        self.assertEqual(sum(n.endswith('job_status') for n,p in self.calls),10)
        self.assertIn('FBS не обнулён',self.sent[0].splitlines()[0])
        self.assertIn('осталось 9',self.sent[0])
        self.assertIn('Ozon не вернул точную пару товар–склад',self.sent[0])
        self.assertEqual(len(self.sent),1)

    def test_crash_after_mutation_claim_never_sends_on_restart(self):
        self.setup_retry()
        class Crash(BaseException): pass
        w=self.worker(); original=w.save
        def save(job,state,detail=''):
            original(job,state,detail)
            if state=='submitting': raise Crash()
        w.save=save
        with self.assertRaises(Crash): w.cycle()
        self.assertEqual(self.state(),'submitting')
        self.assertFalse(self.comments.notices)
        self.worker().cycle()
        self.assertFalse(any(n.endswith('fbs_zero') for n,p in self.calls))
        self.assertEqual(self.cycle_row()['attempt'],1)
        self.assertFalse(self.comments.notices)
        self.assertEqual(self.state(),'uncertain')

    def test_crash_mid_round_resumes_same_round_skips_completed_success(self):
        self.setup_retry(('ABC-1','B'))
        class Crash(BaseException): pass
        w=self.worker(); original=w.save
        def save(job,state,detail=''):
            original(job,state,detail)
            if state=='confirmed': raise Crash()
        w.save=save
        with self.assertRaises(Crash): w.cycle()
        self.assertEqual(self.cycle_row()['attempt'],1)
        self.assertFalse(self.comments.notices)
        self.bad={'B'}; self.worker().cycle()
        self.assertEqual(self.cycle_row()['attempt'],1)
        self.assertEqual(len(self.comments.notices),1)
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)

    def test_crash_after_round_commit_before_notice_recovers_without_inventing_attempt(self):
        self.setup_retry(); self.bad={'ABC-1'}
        class Crash(BaseException): pass
        original=self.comments.deliver_notice
        self.comments.deliver_notice=lambda *args: (_ for _ in ()).throw(Crash())
        with self.assertRaises(Crash): self.worker().cycle()
        due=self.cycle_row()['next_due_at']
        self.assertEqual(self.cycle_row()['state'],'retry_wait')
        self.assertFalse(self.comments.notices)
        self.comments.deliver_notice=original
        count=len(self.calls); self.worker().cycle()
        self.assertEqual(len(self.calls),count)
        self.assertEqual(len(self.comments.notices),1)
        self.assertEqual(self.cycle_row()['attempt'],1)
        self.assertEqual(self.cycle_row()['next_due_at'],due)

    def test_comment_transport_failure_does_not_change_mcp_counter_or_block_next_due(self):
        self.setup_retry(); self.bad={'ABC-1'}
        self.comments.deliver_notice=lambda *args: (_ for _ in ()).throw(TimeoutError('telegram'))
        self.worker().cycle()
        self.assertEqual(self.cycle_row()['attempt'],1)
        self.now+=timedelta(seconds=300); self.worker().cycle()
        self.assertEqual(self.cycle_row()['attempt'],2)

    def test_partial_technical_round_completes_even_if_other_item_is_accepted_pending(self):
        self.setup_retry(('ABC-1','B')); self.bad={'B'}; self.jobstate='pending'
        def rpc(n,p):
            value=self.rpc(n,p)
            if n.endswith('fbs_zero'): self.quantities['ABC-1']=9
            return value
        self.worker(rpc=rpc).cycle()
        self.assertEqual(self.cycle_row()['state'],'retry_wait')
        self.assertEqual(len(self.comments.notices),1)
        count=len(self.calls); self.now+=timedelta(seconds=299)
        self.worker(rpc=rpc).cycle(); self.assertEqual(len(self.calls),count)
        self.now+=timedelta(seconds=1); self.worker(rpc=rpc).cycle()
        self.assertEqual(len(self.comments.notices),2)
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)

    def test_confirmed_retry_retains_legacy_audit_and_original_action_key(self):
        self.setup_retry(); w=self.worker()
        w.audit_receipts=pathlib.Path(self.tmp.name)/'audit'
        w.cycle()
        data=json.loads(next(w.audit_receipts.glob('*.json')).read_text())
        job=json.loads(self.db.execute('SELECT payload FROM sig016_auto_jobs').fetchone()[0])
        self.assertEqual(data['local_operation_key'],job['key'])
        self.assertEqual(data['arguments']['request_key'],job['request_key'])
        self.assertEqual(data['verification']['marketplaces_stock_job_status']['status'],'confirmed')
        self.assertEqual(data['verification']['marketplaces_stock_get']['live_stock']['stock'],0)

    def test_pre_activation_unstarted_signals_stay_legacy_no_retry_backfill(self):
        self.setup_retry()
        self.db.execute("UPDATE signals SET received_at='2026-11-17T02:00:00Z'"); self.db.commit()
        self.worker().cycle()
        self.assertEqual(self.db.execute('SELECT count(*) FROM sig016_retry_cycles').fetchone()[0],0)
        self.assertEqual(self.state(),'confirmed')
        self.assertFalse(self.comments.notices)

    def test_old_comment_outbox_alone_prevents_reopen(self):
        self.setup_retry()
        self.db.executescript('CREATE TABLE sig016_auto_comments(signal_id INTEGER PRIMARY KEY,state TEXT); INSERT INTO sig016_auto_comments VALUES(1,\'sent\');')
        self.worker().cycle()
        self.assertFalse(self.calls); self.assertFalse(self.sent)
        self.assertFalse(self.comments.notices)
        self.assertEqual(self.db.execute('SELECT count(*) FROM sig016_retry_cycles').fetchone()[0],0)

    def test_technical_exhaustion_final_owner_unknown_send_is_never_resent(self):
        self.setup_retry(); self.bad={'ABC-1'}
        def send(text):
            self.sent.append(text); raise TimeoutError('telegram unknown')
        for _ in range(10):
            self.worker(send=send).cycle(); self.now+=timedelta(seconds=300)
        for _ in range(3): self.worker().cycle()
        self.assertEqual(len(self.sent),1)
        self.assertEqual(len(self.comments.notices),10)
        self.assertEqual(self.db.execute('SELECT state FROM sig016_auto_outbox').fetchone()[0],'uncertain')
        self.assertEqual(self.cycle_row()['attempt'],10)
        self.assertFalse(self.comments.finals)

    def test_mutation_claim_is_durable_before_receipt_or_network(self):
        self.setup_retry(); w=self.worker(); original=w.receipt; observed=[]
        def receipt(key,phase,payload):
            if phase=='submitting' and 'job_id' not in payload:
                row=self.db.execute('SELECT state,payload FROM sig016_auto_jobs WHERE key=?',(key,)).fetchone()
                observed.append((row['state'],json.loads(row['payload']).get('mutation_claimed')))
            return original(key,phase,payload)
        w.receipt=receipt; w.cycle()
        self.assertEqual(observed,[('submitting',True)])
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)

    def test_each_item_snapshot_has_step_completion_in_partial_round(self):
        self.setup_retry(('ABC-1','B')); self.bad={'B'}; self.jobstate='pending'
        def rpc(n,p):
            value=self.rpc(n,p)
            if n.endswith('fbs_zero'): self.quantities['ABC-1']=9
            return value
        self.worker(rpc=rpc).cycle()
        rows=self.db.execute('SELECT * FROM sig016_retry_items').fetchall()
        self.assertEqual(len(rows),2)
        self.assertTrue(all(r['completed_at'] and r['payload'] for r in rows))

    def test_status_identity_mismatch_cannot_become_technical_or_success(self):
        self.setup_retry()
        def rpc(n,p):
            value=self.rpc(n,p)
            if n.endswith('job_status'):
                value.update(status='uncertain',error='Ozon не вернул точную пару товар–склад')
                value['target']['warehouse_id']=100
            return value
        self.worker(rpc=rpc).cycle()
        self.assertEqual(self.state(),'uncertain')
        self.assertFalse(self.comments.notices)
        self.assertNotIn('стало 0',self.sent[0])

    def test_missing_uuid_is_bounded_technical_and_reconcile_only(self):
        self.setup_retry()
        def rpc(n,p):
            value=self.rpc(n,p)
            if n.endswith('fbs_zero'):
                value.pop('job_id')
                value.update(status='uncertain',error='Ozon не вернул точную пару товар–склад')
            return value
        self.worker(rpc=rpc).cycle()
        self.assertEqual(self.state(),'retry_wait')
        job=json.loads(self.db.execute('SELECT payload FROM sig016_auto_jobs').fetchone()[0])
        self.assertEqual(job['mutation_status'],'uncertain')
        self.assertNotIn('job_id',job)
        self.now+=timedelta(seconds=300); self.worker(rpc=rpc).cycle()
        self.assertEqual(self.state(),'already_equal')
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)

    def test_business_mutation_rejection_without_uuid_is_not_a_technical_retry(self):
        self.setup_retry()
        def rpc(n,p):
            if n.endswith('fbs_zero'):
                self.calls.append((n,p))
                return dict(status='failed',error='Business restriction')
            return self.rpc(n,p)
        self.worker(rpc=rpc).cycle()
        self.assertEqual(self.state(),'failed')
        self.assertFalse(self.comments.notices)
        self.assertEqual(len(self.sent),1)
        self.assertNotIn('Сбой MCP QRsite',self.sent[0])

    def test_final_notice_has_immutable_owner_outbox_before_delivery(self):
        self.setup_retry(); self.bad={'ABC-1'}
        original=self.comments.deliver_notice; observed=[]
        def notice(signal,notice_key,text):
            if notice_key.endswith('-round-10'):
                row=self.db.execute('SELECT text FROM sig016_auto_outbox WHERE signal_id=1').fetchone()
                observed.append(bool(row and row['text']==text))
            return original(signal,notice_key,text)
        self.comments.deliver_notice=notice
        for _ in range(10):
            self.worker().cycle(); self.now+=timedelta(seconds=300)
        self.assertTrue(observed)
        self.assertTrue(all(observed))

    def test_tenth_title_distinguishes_same_article_in_different_cabinets(self):
        self.setup_retry(); worker=self.worker()
        rows=[]
        for store in ('laser','ultra'):
            job=dict(market='ozon',store=store,article='ABC-1',sku='123',name='Product')
            rows.append(dict(state='retry_wait',payload=json.dumps(job)))
        signal=dict(source_url='source')
        cycle=dict(attempt=10,first_at=self.now.isoformat())
        title=worker.retry_notice(signal,cycle,rows,self.now.isoformat()).splitlines()[0]
        self.assertIn('Лазер-мастер',title)
        self.assertIn('ИП Дмитриева (ULTRA)',title)
        self.assertEqual(title.count('123 (ABC-1)'),2)

    def test_partial_round_waits_durably_and_skips_successes(self):
        self.setup_retry(('ABC-1','B','C')); self.bad={'C'}
        self.worker().cycle()
        self.assertFalse(self.sent)
        self.assertEqual(len(self.comments.notices),1)
        text = next(iter(self.comments.notices.values()))
        for value in ('1/10','123 (ABC-1)','246 (B)','369 (C)','Успешно','Не подтверждено','Ozon','Лазер-мастер'):
            self.assertIn(value,text)
        row=self.cycle_row()
        self.assertEqual(row['attempt'],1)
        self.assertEqual(row['state'],'retry_wait')
        self.assertGreaterEqual(self.m.timestamp(row['next_due_at']),self.now+timedelta(seconds=300))
        first=row['first_at']; count=len(self.calls)
        self.now+=timedelta(seconds=299); self.worker().cycle()
        self.assertEqual(len(self.calls),count)
        self.now+=timedelta(seconds=1); self.worker().cycle()
        self.assertEqual(self.cycle_row()['attempt'],2)
        self.assertEqual(self.cycle_row()['first_at'],first)
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),2)
        self.assertEqual(len(self.comments.notices),2)


if __name__ == '__main__':
    unittest.main()

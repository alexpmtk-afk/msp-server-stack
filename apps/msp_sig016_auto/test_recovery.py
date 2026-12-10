"""Recovery policy regressions; real worker with isolated SQLite and clock."""
import json
import unittest
from datetime import timedelta
try:
    from .test_retry import Retry
except ImportError:
    from test_retry import Retry


class Recovery(Retry):
    def setup_recovery(self):
        self.setup_retry()
        self.settings['retry_policy'].update(recovery_rule='SIG016_RECOVERY_10X60_V1_20261210',pause_seconds=60,quiet=True)

    def test_opaque_before_write_gets_ten_quiet_spaced_attempts(self):
        self.setup_recovery()
        def rpc(n,p):
            self.calls.append((n,p))
            return {'success':False,'error':'MCP tool execution failed'}
        for number in range(1,11):
            self.worker(rpc=rpc).cycle()
            self.assertEqual(self.cycle_row()['attempt'],number)
            if number<10:
                self.assertFalse(self.sent)
                self.assertFalse(self.comments.notices)
                due=self.m.timestamp(self.cycle_row()['next_due_at'])
                self.assertGreaterEqual(due,self.now+timedelta(seconds=60))
                self.now+=timedelta(seconds=59)
                self.worker(rpc=rpc).cycle()
                self.assertEqual(self.cycle_row()['attempt'],number)
                self.now+=timedelta(seconds=1)
        self.assertEqual(len(self.sent),1)
        self.assertEqual(len(self.comments.notices),1)
        self.assertNotIn('Сбой MCP QRsite сохраняется',self.sent[0])
        self.assertNotIn('fbs_zero',[n for n,p in self.calls])
        calls=len(self.calls)
        self.worker(rpc=rpc).cycle()
        self.assertEqual(len(self.calls),calls)
        self.assertEqual(self.cycle_row()['attempt'],10)

    def test_lost_mutation_reply_reconciles_without_second_write(self):
        self.setup_recovery()
        def rpc(n,p):
            if n.endswith('fbs_zero'):
                self.calls.append((n,p))
                return {'success':False,'error':'MCP tool execution failed'}
            return self.rpc(n,p)
        self.worker(rpc=rpc).cycle()
        self.assertEqual(self.state(),'retry_wait')
        self.assertFalse(self.sent)
        self.now+=timedelta(seconds=60)
        self.worker(rpc=rpc).cycle()
        self.assertEqual(self.state(),'retry_wait')
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)
        job=json.loads(self.db.execute('SELECT payload FROM sig016_auto_jobs').fetchone()[0])
        self.assertEqual(job['round_live']['stock'],9)
        self.quantities['ABC-1']=0
        self.now+=timedelta(seconds=60)
        self.worker(rpc=rpc).cycle()
        self.assertEqual(self.state(),'already_equal')
        self.assertEqual(len(self.sent),1)
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)
        self.assertFalse(self.comments.notices)


    def test_authorization_uses_scheduled_checks_not_inner_probe_loop(self):
        self.setup_recovery()
        def rpc(n,p):
            self.calls.append((n,p))
            return {'success':False,'error':'QRsite HTTP 403'}
        w=self.worker(rpc=rpc)
        w.authorization_probe=lambda: self.fail('unexpected immediate authorization probe')
        w.cycle()
        self.assertEqual(self.state(),'retry_wait')
        self.assertEqual(len(self.calls),1)
        self.assertFalse(self.sent)
        self.now+=timedelta(seconds=60)
        self.worker(rpc=rpc).cycle()
        self.assertEqual(self.cycle_row()['attempt'],2)

    def test_pending_job_is_paced_and_bounded_without_resubmit(self):
        self.setup_recovery(); self.jobstate='pending'
        def rpc(n,p):
            v=self.rpc(n,p)
            if n.endswith('fbs_zero'): self.quantities['ABC-1']=9
            return v
        for number in range(1,11):
            self.worker(rpc=rpc).cycle()
            self.assertEqual(self.cycle_row()['attempt'],number)
            self.now+=timedelta(seconds=60)
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.calls),1)
        self.assertEqual(len(self.sent),1)


    def test_cli_error_receipt_is_preserved_before_classification(self):
        import subprocess
        from types import SimpleNamespace
        self.setup_recovery()
        envelope={'success':False,'error':'MCP tool execution failed','error_meta':{'retry_after':180}}
        def run(*a,**kw): return SimpleNamespace(returncode=1,stdout=json.dumps(envelope),stderr='sensitive')
        value=self.m.real_mcp('marketplaces_stock_get',{},run=run,preserve_errors=True)
        self.assertEqual(value,envelope)

    def test_server_cooldown_dominates_minute_pause(self):
        self.setup_recovery()
        def rpc(n,p):
            return {'success':False,'error':'MCP tool execution failed','error_meta':{'retry_after':180}}
        self.worker(rpc=rpc).cycle()
        self.assertGreaterEqual(self.m.timestamp(self.cycle_row()['next_due_at']),self.now+timedelta(seconds=180))

    def test_due_recovery_bypasses_idle_gate_only_at_scheduled_time(self):
        self.setup_recovery(); self.bad={'ABC-1'}
        w=self.worker(); w.cycle()
        self.assertFalse(w.recovery_due())
        self.now+=timedelta(seconds=60)
        self.assertTrue(w.recovery_due())


    def test_opaque_job_status_still_performs_independent_live_read(self):
        self.setup_recovery()
        def rpc(n,p):
            if n.endswith('job_status'):
                self.calls.append((n,p))
                return {'success':False,'error':'MCP tool execution failed'}
            return self.rpc(n,p)
        self.worker(rpc=rpc).cycle()
        self.assertEqual(self.state(),'already_equal')
        self.assertEqual(sum(n.endswith('stock_get') for n,p in self.calls),3)


    def test_metadata_envelope_keeps_uuid_and_fractional_cooldown(self):
        self.setup_recovery()
        job_id='12345678-1234-4234-8234-123456789abc'
        def rpc(n,p):
            if n.endswith('fbs_zero'):
                self.calls.append((n,p))
                return {'success':False,'error':'MCP tool execution failed: safe metadata',
                        'error_meta':{'boundary':'tools/call','opaque':True,'uncertain':True,'job_id':job_id,'retry_after':180.5}}
            if n.endswith('job_status'):
                self.fail('first failed response must end this logical attempt')
            return self.rpc(n,p)
        self.worker(rpc=rpc).cycle()
        self.assertEqual(self.state(),'retry_wait')
        job=json.loads(self.db.execute('SELECT payload FROM sig016_auto_jobs').fetchone()[0])
        self.assertEqual(job['job_id'],job_id)
        self.assertGreaterEqual(self.m.timestamp(self.cycle_row()['next_due_at']),self.now+timedelta(seconds=180.5))

    def test_recovery_cli_is_isolated_from_shared_sdk(self):
        from types import SimpleNamespace
        self.setup_recovery()
        def run(argv,**kw):
            self.assertTrue(argv[1].endswith('/qrsite_client.py'))
            self.assertNotIn('/home/hermes/.local/bin/hermes-qrsite',argv)
            return SimpleNamespace(returncode=0,stdout='{"success":true,"data":{}}')
        self.m.real_mcp('marketplaces_stock_get',{},run=run,preserve_errors=True)

    def test_pause_starts_after_supplemental_fbo_read_finishes(self):
        self.setup_recovery()
        def rpc(n,p):
            if n.endswith('fbs_zero'):
                self.calls.append((n,p))
                return {'success':False,'error':'MCP tool execution failed'}
            if n.endswith('fbo_get'):
                self.now+=timedelta(seconds=47)
                return {'target':{'marketplace':'ozon','blockid':2,'offer_id':'ABC-1','product_id':456},'fbo_stock':1}
            return self.rpc(n,p)
        self.worker(rpc=rpc).cycle()
        self.assertGreaterEqual(self.m.timestamp(self.cycle_row()['next_due_at']),self.now+timedelta(seconds=60))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(Recovery(name) for name in sorted(Recovery.__dict__) if name.startswith('test_'))


if __name__=='__main__':
    unittest.main()

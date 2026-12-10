"""FBO is report-only: no stock-command retries or historical sends."""
import json, unittest
from apps.msp_sig016_auto.test_worker import Execution

class FBOReportTests(unittest.TestCase):
    def setUp(self):
        self.f=Execution();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.quantity=12;self.read_failed=False;self.fbo_calls=[]
        def rpc(name,args):
            if name=='marketplaces_stock_fbo_get':
                self.fbo_calls.append(dict(args))
                if self.read_failed:raise RuntimeError('FBO read failed')
                return dict(target=self.f.live()['target'],fbo_stock=self.quantity,source=dict(updated_at='2026-11-17T10:00:00',update_state=dict(error='rate limit')))
            return self.f.rpc(name,args)
        self.w=self.f.worker(rpc=rpc)
    def test_final_contains_exact_fbo_and_restart_does_not_repeat_reads_or_sends(self):
        self.w.cycle()
        self.assertIn('Остаток FBO: 12 шт.',self.f.sent[0])
        self.assertEqual(self.fbo_calls,[dict(marketplace='ozon',blockid=2,offer_id='ABC-1',product_id=456)])
        self.w.cycle()
        self.assertEqual(len(self.fbo_calls),1)
        self.assertEqual(len(self.f.sent),1)
        self.assertEqual(sum(n.endswith('fbs_zero') for n,a in self.f.calls),1)
        job=json.loads(self.f.db.execute('SELECT payload FROM sig016_auto_jobs').fetchone()[0])
        self.assertEqual(job['fbo_report']['quantity'],12)
        self.assertFalse(job['fbo_report']['assumed_zero'])
    def test_unknown_fbo_does_not_cancel_fbs_success_or_fake_measured_zero(self):
        self.read_failed=True;self.w.cycle()
        self.assertEqual(self.f.state(),'confirmed')
        self.assertIn('Остаток FBO: 0 шт. — принято по правилу, источник не подтвердил количество',self.f.sent[0])
        self.assertIn('стало 0 шт.',self.f.sent[0])
    def test_fbo_wrong_product_is_not_transferred_to_current_card(self):
        original=self.w.mcp
        def wrong(n,a):
            r=original(n,a)
            if n=='marketplaces_stock_fbo_get':r['target']['product_id']=999
            return r
        self.w.mcp=wrong;self.w.cycle()
        self.assertNotIn('FBO: 12',self.f.sent[0])
        self.assertIn('источник не подтвердил количество',self.f.sent[0])

if __name__=='__main__':unittest.main()

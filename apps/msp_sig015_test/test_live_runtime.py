"""Production-mode admission and one-shot transport boundaries, offline."""
import contextlib,io,json,subprocess,tempfile,unittest
from pathlib import Path
from apps.msp_sig015_test import runtime

class LiveRuntimeTests(unittest.TestCase):
    def test_read_access_error_keeps_safe_status_without_secret(self):
        def fail(*a,**k):return subprocess.CompletedProcess(a,1,stdout='',stderr='HTTP 403 forbidden secret-sentinel')
        with self.assertRaises(RuntimeError) as error:runtime.real_mcp('stocks_1c',{},run=fail)
        self.assertIn('HTTP403',str(error.exception));self.assertNotIn('secret-sentinel',str(error.exception))
    def settings(self,**kw):
        d=dict(enabled=True,test_mode=False,live_mode=True,cutoff='2026-11-18T21:00:00Z',live_cutoff='2026-11-20T12:00:00Z',live_authorization='owner-authorized-20261120')
        d.update(kw);return d
    def test_live_requires_new_cutoff_authorization_and_no_test_flag(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'settings.json'
            for change in (dict(test_mode=True),dict(live_cutoff=None),dict(live_authorization=None),dict(live_cutoff='2026-11-17T00:00:00Z')):
                p.write_text(json.dumps(self.settings(**change)))
                with self.assertRaises(ValueError):runtime.settings_for(p)
            p.write_text(json.dumps(self.settings()));self.assertTrue(runtime.settings_for(p)['live_mode'])
    def test_live_mutation_is_single_call_and_does_not_leak_failure(self):
        calls=[]
        def fail(*a,**k):calls.append(a);raise subprocess.TimeoutExpired('secret-sentinel',1)
        with self.assertRaises(RuntimeError) as error:runtime.live_mcp('marketplaces_stock_exception_remove',{},run=fail)
        self.assertEqual(len(calls),1);self.assertNotIn('secret-sentinel',str(error.exception))
    def test_stock_and_price_writes_remain_outside_live_scope(self):
        for name in ('marketplaces_stock_update','marketplaces_stock_fbs_zero','marketplaces_prices_update','orgobot_price_decide'):
            with self.assertRaises(ValueError):runtime.live_mcp(name,{})
        with self.assertRaises(ValueError):runtime.real_mcp('marketplaces_stock_exception_remove',{})
    def test_live_check_and_future_guard_do_not_open_db_or_network(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'settings.json';p.write_text(json.dumps(self.settings(registry_db=str(Path(td)/'not-created.sqlite3'))))
            out=io.StringIO()
            with contextlib.redirect_stdout(out):runtime.main(['--settings',str(p),'--check'],clock=lambda:'2026-11-20T11:00:00Z')
            self.assertEqual(json.loads(out.getvalue())['mode'],'LIVE')
            out=io.StringIO()
            with contextlib.redirect_stdout(out):runtime.main(['--settings',str(p),'--once'],clock=lambda:'2026-11-20T11:00:00Z')
            self.assertEqual(json.loads(out.getvalue())['guard'],'before_cutoff')
            self.assertFalse((Path(td)/'not-created.sqlite3').exists())

if __name__=='__main__':unittest.main()

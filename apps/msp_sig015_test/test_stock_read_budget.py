"""Conservative stock lane: <=20/60s plus unchanged legacy <=10/60s."""
import importlib.util,unittest,tempfile,json,os,types
from pathlib import Path


class BudgetTests(unittest.TestCase):
    def test_corrupt_or_missing_previous_state_is_not_reset(self):
        from apps.msp_sig015_test.stock_read_budget import StockReadBudget
        for raw in ('invalid','[] garbage','[true]','[NaN]','[1001,1000]'):
            with tempfile.TemporaryDirectory() as directory:
                path=Path(directory)/'sig015-stock-rate.json';path.write_text(raw);path.chmod(0o600)
                budget=StockReadBudget(folder=Path(directory),clock=lambda:1000)
                with self.assertRaises((ValueError,RuntimeError)):budget.acquire()
                self.assertEqual(path.read_text(),raw)
        with tempfile.TemporaryDirectory() as directory:
            budget=StockReadBudget(folder=Path(directory),clock=lambda:1000);budget.acquire()
            (Path(directory)/'sig015-stock-rate.json').unlink()
            with self.assertRaises(RuntimeError):budget.acquire()

    def test_symlink_or_insecure_state_is_rejected(self):
        from apps.msp_sig015_test.stock_read_budget import StockReadBudget
        with tempfile.TemporaryDirectory() as directory:
            target=Path(directory)/'target';target.write_text('[]');target.chmod(0o600)
            state=Path(directory)/'sig015-stock-rate.json';state.symlink_to(target)
            with self.assertRaises(OSError):StockReadBudget(folder=Path(directory)).acquire()
            self.assertEqual(target.read_text(),'[]')
            state.unlink();state.write_text('[]');state.chmod(0o644)
            with self.assertRaises(PermissionError):StockReadBudget(folder=Path(directory)).acquire()

    def test_stock_lane_stays_inside_twenty_per_rolling_minute(self):
        self.assertIsNotNone(importlib.util.find_spec('apps.msp_sig015_test.stock_read_budget'),'Stock read budget is missing')
        from apps.msp_sig015_test.stock_read_budget import StockReadBudget
        with tempfile.TemporaryDirectory() as directory:
            now=[1000.0]
            def sleep(seconds):now[0]+=seconds
            budget=StockReadBudget(folder=Path(directory),clock=lambda:now[0],sleep=sleep)
            admitted=[]
            for _ in range(61):budget.acquire();admitted.append(now[0])
            for end in admitted:self.assertLessEqual(sum(end-60<t<=end for t in admitted),20)
            self.assertTrue(all(b-a>=3.049 for a,b in zip(admitted,admitted[1:])))
            # Restart must honor the same persisted admissions, not reset them.
            restarted=StockReadBudget(folder=Path(directory),clock=lambda:now[0],sleep=sleep)
            restarted.acquire();self.assertGreaterEqual(now[0]-admitted[-1],3.049)
            self.assertEqual((Path(directory)/'sig015-stock-rate.json').stat().st_mode&0o777,0o600)
            legacy=[1000+60.1*cycle+1.05*i for cycle in range(4) for i in range(10)]
            combined=sorted(admitted+legacy)
            for end in combined:
                self.assertLessEqual(sum(end-60<t<=end for t in combined),30)
                self.assertLessEqual(sum(end-1<t<=end for t in combined),2)


class RouteTests(unittest.TestCase):
    def test_only_documented_stock_calls_use_new_lane(self):
        from apps.msp_sig015_test import stock_read_budget as b
        self.assertTrue(hasattr(b,'install_lane'),'Stock-only routing is missing')
        calls=[];module=types.SimpleNamespace(pace=lambda:calls.append('legacy'))
        class Budget:
            def acquire(self):calls.append('stock')
        class Client:
            def tools(self):return [dict(name=name,annotations=dict(readOnlyHint=True),description='Лимит: до 2 запросов за любую секунду и до 30 за любые 60 секунд') for name in b.STOCK_TOOLS]
            def rpc(self,method,params=None,notification=False):module.pace();return dict(method=method)
        c=Client();b.install_lane(module,c,budget=Budget())
        c.rpc('initialize');c.rpc('notifications/initialized',notification=True);c.rpc('tools/list')
        for name in ('stocks_1c','marketplaces_stock_get','marketplaces_stock_fbo_get'):c.rpc('tools/call',dict(name=name,arguments={}))
        for name in ('marketplaces_dimensions_preview','marketplaces_stock_exception_remove','unknown'):c.rpc('tools/call',dict(name=name,arguments={}))
        self.assertEqual(calls,['legacy']*3+['stock']*3+['legacy']*3)

    def test_unverified_or_lower_server_limit_keeps_legacy_lane(self):
        from apps.msp_sig015_test import stock_read_budget as b
        self.assertTrue(hasattr(b,'install_lane'),'Stock-only routing is missing')
        for text,readonly in (('',True),('Лимит: до 1 запросов за любую секунду и до 10 за любые 60 секунд',True),('Лимит: до 2 запросов за любую секунду и до 30 за любые 60 секунд',False)):
            calls=[];module=types.SimpleNamespace(pace=lambda:calls.append('legacy'))
            class Budget:
                def acquire(self):raise AssertionError('Unverified budget was admitted')
            class Client:
                def tools(self):return [dict(name='stocks_1c',annotations=dict(readOnlyHint=readonly),description=text)]
                def rpc(self,method,params=None,notification=False):module.pace()
            c=Client();b.install_lane(module,c,budget=Budget());c.rpc('tools/call',dict(name='stocks_1c',arguments={}))
            self.assertEqual(calls,['legacy'])


if __name__=='__main__':unittest.main()

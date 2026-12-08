"""Exercise real installed run_cycle with isolated DB and forbidden network sends."""
import sys,unittest,copy,importlib
from typing import Any
from pathlib import Path
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo
ROOT=Path('/home/hermes/.local/share/msp-daily-reports')
@unittest.skipUnless((ROOT/'tests/test_cost_gate.py').exists(),'installed sender integration only')
class InstalledCompletenessTests(unittest.TestCase):
    db:Any
    root:Any
    dbpath:Any
    def setUp(self):
        sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'tests'))
        fixture=importlib.import_module('test_cost_gate')
        self.fixture=fixture;fixture.CostGateTests.setUp(self)
        self.instant=datetime(2026,12,4,9,25,tzinfo=ZoneInfo('Europe/Moscow'))
        runner=importlib.import_module('runner');private_comparison=importlib.import_module('private_comparison');approval=importlib.import_module('approval')
        self.runner=runner;self.approval=approval
        patch.object(approval,'COMPARISON_ROOT',self.root).start()
        rows=fixture.plan_rows();rows[0][1]='03.12.2026'
        patch.object(fixture,'plan_rows',return_value=rows).start()
        patch.object(runner,'check_report_month',return_value={'status':'READY'}).start()
        self.value={'source_error':None,'report':{'schema':1,'report_date':'2026-12-03','period_from':'2026-12-01','period_to':'2026-12-03','status':'WARNING','reasons':[],
            'rows':[{'key':k,'api':'1','reasons':[]} for k in ('wb_dmitrieva','wb_novokshenov','ozon_dmitrieva','ozon_novokshenov','wb_laser_master','ozon_laser_master')],
            'totals':[{'key':'ultra','api':'1234567','google':'1234567','status':'OK','reasons':[]},{'key':'laser','api':'90000','google':'100000','status':'WARNING','reasons':[]}]}}
        patch.object(private_comparison,'prepare',side_effect=lambda *a:('Сверка тест\nОтправить в основной чат?',copy.deepcopy(self.value))).start()
        self.photos=[]
        def photo(path,proposal_token=None,private_caption=None):
            self.photos.append(path)
            return {'message_id':500,'chat':{'id':runner.CHAT},'message_thread_id':runner.THREAD,'is_topic_message':True,'photo':[{'file_id':'test-photo'}],'caption':private_caption,'reply_markup':approval.keyboard(proposal_token)}
        patch.object(runner,'telegram_send',side_effect=photo).start()
    def cycle(self,minutes=0):return self.fixture.CostGateTests.cycle(self,minutes)
    def test_exact_today_warning_with_unknown_ultra_sends_no_financial_photo_or_buttons(self):
        self.value['report']['totals'][0].update(status='UNKNOWN',api=None,reasons=['api_components_incomplete'])
        result=self.cycle()
        self.assertEqual(self.photos,[])
        self.assertEqual(result['status'],'waiting_comparison')
        self.assertEqual(self.db.execute('select count(*) from report_approval').fetchone()[0] if self.db.execute("select 1 from sqlite_master where name='report_approval'").fetchone() else 0,0)
    def test_exception_in_comparison_never_sends_photo(self):
        private_comparison=importlib.import_module('private_comparison')
        with patch.object(private_comparison,'prepare',side_effect=RuntimeError('test')):
            self.assertEqual(self.cycle()['status'],'waiting_comparison')
        self.assertEqual(self.photos,[])
    def test_retry_after_recovery_preserves_warning_and_sends_only_once(self):
        self.value['report']['totals'][0].update(status='UNKNOWN',api=None)
        self.assertEqual(self.cycle()['status'],'waiting_comparison')
        self.value['report']['totals'][0].update(status='OK',api='1234567')
        self.assertEqual(self.cycle(10)['status'],'sent')
        self.assertEqual(self.cycle(20)['status'],'already_sent')
        self.assertEqual(len(self.photos),1)
    def test_manual_approval_creation_without_exact_ready_proof_is_refused(self):
        with self.assertRaises(self.approval.Refused):self.approval.prepare(self.dbpath,'2026-12-03',999)
if __name__=='__main__':unittest.main()

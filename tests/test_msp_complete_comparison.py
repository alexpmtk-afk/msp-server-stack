import copy,unittest
from typing import Any
from datetime import date
from apps.msp_daily_reports import comparison_gate

KEYS=('wb_dmitrieva','wb_novokshenov','ozon_dmitrieva','ozon_novokshenov','wb_laser_master','ozon_laser_master')
def comparison()->dict[str,Any]:
    return {'report':{'schema':1,'report_date':'2026-12-03','period_from':'2026-12-01','period_to':'2026-12-03','status':'OK','reasons':[],
        'rows':[{'key':k,'api':'1','reasons':[]} for k in KEYS],
        'totals':[{'key':k,'api':'2','google':'2','status':'OK','reasons':[]} for k in ('ultra','laser')]}}
class CompleteTests(unittest.TestCase):
    def test_complete_comparison_allows_verified_discrepancies(self):
        c=comparison();c['report']['totals'][1].update(status='WARNING',google='3');c['report']['status']='WARNING'
        self.assertTrue(comparison_gate.assess(c,'2026-12-03')['ready'])
    def test_exact_incident_warning_masks_unknown_ultra_but_must_not_allow_send(self):
        c=comparison();c['report']['status']='WARNING';c['report']['totals'][0].update(status='UNKNOWN',api=None,reasons=['api_components_incomplete']);c['report']['totals'][1]['status']='WARNING'
        self.assertFalse(comparison_gate.assess(c,'2026-12-03')['ready'])
    def test_every_required_component_is_mandatory(self):
        for k in KEYS:
            c=comparison();next(x for x in c['report']['rows'] if x['key']==k)['api']=None
            with self.subTest(key=k):self.assertFalse(comparison_gate.assess(c,'2026-12-03')['ready'])
    def test_missing_duplicate_period_error_and_audit_failure_never_allow_send(self):
        for mode in ('empty','duplicate','period','exception','audit','reason','nan'):
            c=comparison()
            if mode=='empty':c={}
            if mode=='duplicate':c['report']['totals'][1]=copy.deepcopy(c['report']['totals'][0])
            if mode=='period':c['report']['period_to']='2026-12-02'
            if mode=='exception':c['fallback_code']='COMPARISON_WORKER_UNAVAILABLE'
            if mode=='audit':c['audit_persist_error']='AUDIT_WRITE_UNAVAILABLE'
            if mode=='reason':c['report']['rows'][0]['reasons']=['api_component_stale_or_unavailable']
            if mode=='nan':c['report']['totals'][0]['api']='NaN'
            with self.subTest(mode=mode):self.assertFalse(comparison_gate.assess(c,'2026-12-03')['ready'])
if __name__=='__main__':unittest.main()

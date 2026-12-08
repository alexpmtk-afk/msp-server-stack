import unittest
import copy
import tempfile
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from apps.msp_daily_reports import cost_guard


def rows():
    return [['экономика мп',*cost_guard.HEADERS],[],[],[],[],[],['СЕБЕСТОИМОСТЬ',*['100']*9]]


class ManualReadinessTests(unittest.TestCase):
    def test_exact_telegram_legacy_call_cannot_label_negative_invalid_without_proof(self):
        data=rows();data[6][3]='-18'
        with self.assertRaisesRegex(RuntimeError,'NEGATIVE_COST_PROOF_REQUIRED'):
            cost_guard.invalid_cost_cells(data)

    def test_manual_check_collects_fresh_negative_proof_three_times_without_sending(self):
        from apps.msp_daily_reports import readiness
        data=rows();data[6][3]='-18'
        capture={'selector':{'serial':(date(2026,12,1)-date(1899,12,30)).days},'summary':data,'plan_cells':{'B1':'01.12.2026'}}
        client=SimpleNamespace(book='source',capture=lambda:copy.deepcopy(capture))
        proof={'rule':'MSP_VERIFIED_RETURN_COGS_V1_20261202','source_id':'source','report_date':'2026-12-01','cells':{
            'D7':{'header':'WB Новокшенов','market':'wb','shop':'novok','basis':'себестоимось','period_month':'2026-12','displayed':'-18','raw':'-18.45','chain_verified':True,'rows':[{'sku':'1','quantity':'-1','unit_cost':'18.45'}]}}}
        with tempfile.TemporaryDirectory() as tmp,patch.object(readiness.cost_returns,'collect',return_value=proof) as collect:
            result=readiness.assess(client,'2026-12-01',Path(tmp))
            self.assertEqual(result['status'],'READY_FOR_REPORT_GENERATION')
            self.assertEqual(result['invalid_cells'],[])
            self.assertEqual(collect.call_count,3)
            self.assertEqual(len(list(Path(tmp).glob('*.json'))),3)
            self.assertFalse(result['report_sent'])

    def test_unverified_chain_wrong_month_and_audit_failure_never_return_ready(self):
        from apps.msp_daily_reports import readiness
        data=rows();data[6][3]='-18'
        capture={'selector':{'serial':(date(2026,12,1)-date(1899,12,30)).days},'summary':data,'plan_cells':{'B1':'01.12.2026'}}
        client=SimpleNamespace(book='source',capture=lambda:copy.deepcopy(capture))
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(readiness.cost_returns,'collect',side_effect=ValueError('private detail')):
                result=readiness.assess(client,'2026-12-01',Path(tmp))
                self.assertEqual(result['status'],'UNKNOWN')
                self.assertNotIn('private detail',str(result))
            with patch.object(readiness.cost_returns,'collect',return_value={}):
                self.assertEqual(readiness.assess(client,'2026-12-01',Path(tmp))['status'],'NOT_READY')
            capture['selector']['serial']=(date(2026,11,1)-date(1899,12,30)).days
            with patch.object(readiness.cost_returns,'collect') as collect:
                self.assertEqual(readiness.assess(client,'2026-12-01',Path(tmp))['status'],'UNKNOWN')
                collect.assert_not_called()
            with patch.object(readiness,'atomic',side_effect=OSError('disk')):
                with self.assertRaises(OSError):readiness.assess(client,'2026-12-01',Path(tmp))

    def test_raw_change_blocks_even_when_negative_display_is_unchanged(self):
        from apps.msp_daily_reports import readiness
        data=rows();data[6][3]='-18'
        capture={'selector':{'serial':(date(2026,12,1)-date(1899,12,30)).days},'summary':data,'plan_cells':{'B1':'01.12.2026'}}
        client=SimpleNamespace(book='source',capture=lambda:copy.deepcopy(capture))
        def proof(raw):
            return {'rule':'MSP_VERIFIED_RETURN_COGS_V1_20261202','source_id':'source','report_date':'2026-12-01','cells':{
                'D7':{'header':'WB Новокшенов','market':'wb','shop':'novok','basis':'себестоимось','period_month':'2026-12','displayed':'-18','raw':raw,'chain_verified':True,'rows':[{'sku':'1','quantity':'-1','unit_cost':raw.lstrip('-')}]}}}
        with tempfile.TemporaryDirectory() as tmp,patch.object(readiness.cost_returns,'collect',side_effect=[proof('-18.45'),proof('-18.46')]):
            self.assertEqual(readiness.assess(client,'2026-12-01',Path(tmp))['status'],'CHANGING')


if __name__=='__main__':unittest.main()

import copy,csv,io,json,unittest
from collections import Counter
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from apps.msp_daily_reports import api_metrics


def money(value):return {'amount':str(value),'currency':'RUB'}
def record():
    return {'date':'2026-12-02','accrual_id':1,'accrued_category':'POSTING','total_amount':money('70'),
            'posting':{'products':[{'quantity':1,'commission':{'sale_price':money('100'),'bonus':money('0'),'coinvestment':money('0'),'sale_amount':money('100'),'sale_commission':None,'commission':money('-20')},'delivery':{'services':[{'type_id':32,'accrued':money('-10')}]}}]}}


class CommissionAliasTests(unittest.TestCase):
    def test_real_source_alternate_commission_is_used_once_with_full_row_control(self):
        data=record();before=copy.deepcopy(data)
        result=api_metrics.ozon_metrics([data],'2026-12-01','2026-12-02')
        self.assertEqual(result['net_realization_including_bonus_and_coinvestment'],'100')
        self.assertEqual(result['net_accrual_after_all_returned_expenses'],'70')
        self.assertTrue(result['all_selected_row_components_equal_total_amount'])
        self.assertEqual(data,before)

    def test_matching_aliases_are_not_added_twice_and_conflicts_are_rejected(self):
        data=record();c=data['posting']['products'][0]['commission'];c['sale_commission']=money('-20')
        self.assertEqual(api_metrics.ozon_metrics([data],'2026-12-01','2026-12-02')['net_accrual_after_all_returned_expenses'],'70')
        c['commission']=money('-21')
        with self.assertRaises(ValueError):api_metrics.ozon_metrics([data],'2026-12-01','2026-12-02')

    def test_missing_fees_currency_and_control_mismatch_remain_unavailable(self):
        for change in ('missing','foreign','control','quantity'):
            data=record();p=data['posting']['products'][0];c=p['commission']
            if change=='missing':c['commission']=None
            if change=='foreign':c['commission']['currency']='USD'
            if change=='control':data['total_amount']=money('71')
            if change=='quantity':p['quantity']=2
            with self.subTest(change=change),self.assertRaises(ValueError):api_metrics.ozon_metrics([data],'2026-12-01','2026-12-02')

    def test_sale_amount_is_not_a_second_revenue_component_or_required_equal_to_bonus_total(self):
        data=record();data['posting']['products'][0]['commission']['bonus']=money('5');data['total_amount']=money('75')
        result=api_metrics.ozon_metrics([data],'2026-12-01','2026-12-02')
        self.assertEqual(result['net_realization_including_bonus_and_coinvestment'],'105')


class ArchiveRecoveryTests(unittest.TestCase):
    def inputs(self):
        old={'schema':1,'report_date':'2026-12-02','period_from':'2026-12-01','period_to':'2026-12-02','status':'PARTIAL','components':{'ozon_dmitrieva':{'rows':1,'currency':'RUB','as_of':'2026-12-03T09:00:00+03:00','realization':None,'net_payable':'70','metric_status':{'realization':'UNAVAILABLE','net_payable':'OK'},'errors':['OZON_REALIZATION_COMPONENT_CONTROL_UNAVAILABLE']}}}
        archive={'schema':1,'report_date':'2026-12-02','period_from':'2026-12-01','period_to':'2026-12-02','host_namespace':True,'components':{'ozon_dmitrieva':{'rows':1,'currency':'RUB','as_of':'2026-12-03T08:20:00+03:00','realization':'100','net_payable':'70','generation':'a'*32,'csv_sha256':'b'*64,'coverage_days':['2026-12-01','2026-12-02']}}}
        archive['components']['ozon_dmitrieva']['all_row_components_equal_total']=True
        return old,archive,datetime.fromisoformat('2026-12-03T09:35:00+03:00')

    def test_verified_archive_recovers_only_failed_realization_without_mutating_original(self):
        from apps.msp_daily_reports import archive_api_recovery as recovery
        old,archive,now=self.inputs();before=copy.deepcopy(old)
        result=recovery.apply_archive(old,archive,now)
        self.assertEqual(result['components']['ozon_dmitrieva']['realization'],'100')
        self.assertEqual(result['components']['ozon_dmitrieva']['metric_status']['realization'],'OK')
        self.assertEqual(result['components']['ozon_dmitrieva']['net_payable'],'70')
        self.assertEqual(old,before)

    def test_stale_wrong_period_missing_coverage_and_conflicting_control_are_not_recovered(self):
        from apps.msp_daily_reports import archive_api_recovery as recovery
        for field in ('stale','period','rows','net','coverage','namespace','provider_error','financial_control'):
            old,archive,now=self.inputs();c=archive['components']['ozon_dmitrieva']
            if field=='stale':c['as_of']='2026-12-02T08:20:00+03:00'
            if field=='period':archive['period_from']='2026-11-01'
            if field=='rows':c['rows']=2
            if field=='net':c['net_payable']='71'
            if field=='coverage':c['coverage_days']=['2026-12-02']
            if field=='namespace':archive['host_namespace']=False
            if field=='provider_error':old['components']['ozon_dmitrieva']['errors']=['HTTP_403']
            if field=='financial_control':c['all_row_components_equal_total']=False
            with self.subTest(field=field):self.assertIsNone(recovery.apply_archive(old,archive,now)['components']['ozon_dmitrieva']['realization'])


class ArchiveReadTests(unittest.TestCase):
    def read(self,missing_coverage=False):
        from apps.msp_daily_reports import archive_api_recovery as recovery
        cab='ozon_dmitrieva';r=record();stream=io.StringIO()
        columns=['cabinet','date','accrual_id','currency','total_amount','_raw_json']
        writer=csv.DictWriter(stream,fieldnames=columns,delimiter=';');writer.writeheader()
        writer.writerow(dict(zip(columns,[cab,r['date'],str(r['accrual_id']),'RUB','70',json.dumps(r)])))
        active={'generation':'a'*32,'manifest_sha256':'b'*64,'files':{'data.csv':stream.getvalue().encode(),'data.csv.meta.json':json.dumps({'dataset':'ozon_current_accruals','cabinet':cab,'period':'2026-12','updated_at_utc':'2026-12-03T08:20:00+03:00'}).encode()}}
        calls=Counter()
        def raw(path):
            calls[path.name]+=1
            if path.name=='CURRENT.json':return b'{}'
            day=path.name.removeprefix('daily-').removesuffix('.json')
            return json.dumps({'kind':'daily','day':day,'items':[{'cabinet':cab,'status':'UNKNOWN' if missing_coverage and day=='2026-12-01' else 'VERIFIED','start':day,'end':day,'last_checked_at':'2026-12-03T08:20:00+03:00'}]}).encode()
        with patch.object(recovery,'trusted'),patch.object(recovery.pwd,'getpwnam',return_value=SimpleNamespace(pw_uid=42)),patch.object(Path,'read_bytes',raw),patch.object(Path,'read_text',lambda path,*a,**kw:raw(path).decode()):
            result=recovery.read_cabinet(cab,'2026-12-02',datetime.fromisoformat('2026-12-03T09:35:00+03:00'),lambda *a:active)
        return result,calls

    def test_hash_exact_checked_receipt_bytes_once_not_a_second_observation(self):
        result,calls=self.read()
        self.assertEqual(result['realization'],'100')
        self.assertTrue(result['all_row_components_equal_total'])
        self.assertEqual(calls['daily-2026-12-01.json'],1)
        self.assertEqual(calls['daily-2026-12-02.json'],1)

    def test_missing_one_daily_coverage_blocks_an_otherwise_valid_metric(self):
        with self.assertRaises(ValueError):self.read(missing_coverage=True)


if __name__=='__main__':unittest.main()

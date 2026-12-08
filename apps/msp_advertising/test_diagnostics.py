"""Offline contracts for the prepared diagnostic tool; no production API calls."""
import importlib.util
from pathlib import Path
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace

ROOT=Path(__file__).parent


def load():
    path=ROOT/'diagnostics.py'
    if not path.exists():return None
    spec=importlib.util.spec_from_file_location('tested_ad_diagnostics',path)
    assert spec and spec.loader
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    setattr(module,'datetime',SimpleNamespace(now=lambda zone:datetime(2026,12,5,12,tzinfo=zone),fromisoformat=datetime.fromisoformat))
    return module


class ReadPlan(unittest.TestCase):
    def test_machine_contract_matches_routes_basis_and_unchanged_control_rules(self):
        import json
        module=load();assert module is not None
        repo=ROOT.parents[1]
        contract=json.loads((repo/'config/msp-data/semantics/advertising_analysis.json').read_text())
        self.assertEqual(contract['reads'],{name:{'method':method,'path':path} for name,(method,path) in module.READS.items()})
        self.assertEqual(contract['daily_report']['daily_growth_strictly_greater_pp'],5)
        # Owner06.12 approved the symmetric informational5pp filter.
        self.assertEqual(contract['daily_report']['multiday_new_numeric_delta_threshold'],5)
        self.assertFalse(contract['new_advertising_mutations_authorized'])
        original=json.loads((repo/'config/msp-data/semantics/advertising.json').read_text())
        self.assertEqual((original['rules']['SIG-021']['drr_gt'],original['rules']['SIG-021']['spend_gt']),(.1,3000))
        self.assertEqual((original['rules']['SIG-022']['drr_gt'],original['rules']['SIG-022']['spend_gt']),(.25,1000))
        self.assertTrue((repo/contract['reference']).is_file())

    def test_import_summary_cli_assesses_supplied_file_without_live_verification(self):
        import contextlib,io,json,tempfile
        module=load();assert module is not None
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'synthetic.json'
            path.write_text(json.dumps({'observed_at':'2026-12-05T12:00:00+03:00','rows':[dict(cabinet='wb_laser_master',campaign_id=21,sku=123,spend=100,views=1000,clicks=10,carts=1,ordered_units=1,ordered_amount=500)]}))
            out=io.StringIO()
            with contextlib.redirect_stdout(out),contextlib.redirect_stderr(io.StringIO()):
                try:code=module.main(['import-summary','--cabinet','wb_laser_master','--campaign-id','21','--from','2026-12-01','--to','2026-12-04','--input',str(path)])
                except SystemExit as error:code=error.code
            self.assertEqual(code,0);self.assertFalse(json.loads(out.getvalue())['source_verified_live'])

    def test_catalog_cli_has_no_required_identity_or_network_and_matches_documented_routes(self):
        import contextlib,io,json
        module=load();assert module is not None
        out=io.StringIO()
        with contextlib.redirect_stdout(out),contextlib.redirect_stderr(io.StringIO()):
            try:code=module.main(['catalog'])
            except SystemExit as error:code=error.code
        self.assertEqual(code,0)
        result=json.loads(out.getvalue());self.assertEqual(set(result['reads']),set(module.READS))
        self.assertFalse(result['built_in_live_authorization']);self.assertEqual(result['provider_calls'],0)

    def test_collection_can_keep_cabinet_cost_response_private_and_export_only_target(self):
        import inspect
        module=load();assert module is not None
        self.assertIn('include_costs',inspect.signature(module.collect).parameters)
        responses=iter([{'adverts':[{'advertId':21,'currency':'RUB','settings':{'paymentType':'cpc'},'nms':[{'nmId':123}]}],'next':''},
                        {'rows':[flat()]},{'items':[{'advertId':21,'nmId':123,'dailyStats':[]}]},
                        [{'advertId':21,'updSum':100},{'advertId':22,'updSum':200},{}]])
        evidence=[]
        result=module.collect('wb_laser_master',21,'2026-12-01','2026-12-04',transport=lambda plan:next(responses),evidence_writer=evidence.append,include_costs=True)
        self.assertEqual(len(result['cost_history']['rows']),1)
        self.assertEqual(result['cost_history']['unidentified_rows'],1)
        self.assertEqual(evidence[-1]['visibility'],'cabinet-private')
        self.assertFalse(result['cost_history']['reconciled_with_statistics'])

    def test_import_invalid_counter_and_false_spend_are_unknown_not_measured_zero(self):
        module=load();assert module is not None
        row=dict(cabinet='wb_laser_master',campaign_id=21,sku=123,spend=False,views=100,clicks=0,carts=1,ordered_units=.5,ordered_amount=500)
        result=module.assess_import('wb_laser_master',21,'2026-12',[row],observed_at='2026-12-05T12:00:00+03:00')
        self.assertIsNone(result['totals']['spend']);self.assertIsNone(result['totals']['ordered_units'])
        self.assertEqual(result['cart_skus_without_paid_clicks'],[])
        for rows in ([dict(row,campaign_id=22)],[dict(row,cabinet='wb_dmitrieva')],[row,row]):
            with self.assertRaises(ValueError):module.assess_import('wb_laser_master',21,'2026-12',rows,observed_at='2026-12-05T12:00:00+03:00')

    def test_monthly_import_keeps_units_attribution_and_unknown_cutoff(self):
        module=load();assert module is not None
        self.assertTrue(hasattr(module,'assess_import'),'Shared monthly import assessment is missing')
        rows=[dict(cabinet='wb_laser_master',campaign_id=21,sku=123,spend=100,views=1000,clicks=10,carts=1,ordered_units=1,ordered_amount=500),
              dict(cabinet='wb_laser_master',campaign_id=21,sku=456,spend=0,views=0,clicks=0,carts=1,ordered_units=0,ordered_amount=0)]
        totals=dict(spend=100,views=1000,clicks=10,carts=2,ordered_units=1,ordered_amount=500)
        result=module.assess_import('wb_laser_master',21,'2026-12',rows,observed_at='2026-12-05T12:00:00+03:00',expected_totals=totals)
        self.assertEqual(result['status'],'PARTIAL')
        self.assertEqual(result['metrics']['raw_spend_order_ratio_percent'],'20.00')
        self.assertEqual(result['metrics']['carts_per_100_clicks'],'20.00')
        self.assertEqual(result['totals']['ordered_units'],1)
        self.assertEqual(result['cart_skus_without_paid_clicks'],[456])
        self.assertFalse(result['live_membership_verified']);self.assertFalse(result['source_verified_live'])
        self.assertEqual(result['reconciliation'],'MATCH')

    def test_bad_identity_and_incomplete_day_are_rejected(self):
        module=load();assert module is not None
        for cabinet,cid,start,end,members in [('other',21,'2026-12-01','2026-12-04',[123]),
                ('wb_laser_master',True,'2026-12-01','2026-12-04',[123]),
                ('wb_laser_master',21,'2026-12-01','2026-12-04',[True]),
                ('wb_laser_master',21,'2026-12-01','2026-12-04',[123,123]),
                ('wb_laser_master',21,'2026-10-01','2026-12-04',[123]),
                ('wb_laser_master',21,'2099-01-01','2099-01-02',[123])]:
            with self.subTest(case=(cabinet,cid,start,end,members)),self.assertRaises(ValueError):
                module.request_plan('clusters',cabinet,cid,start,end,members)

    def test_only_fixed_documented_reads_no_campaign_mutations(self):
        module=load()
        self.assertIsNotNone(module,'The diagnostic request builder is missing')
        assert module is not None
        for operation in ('start','pause','set-minus','set-bids','http://example.test'):
            with self.assertRaises(ValueError):
                module.request_plan(operation,'wb_laser_master',21,'2026-12-01','2026-12-04',[123])
        value=module.request_plan('clusters','wb_laser_master',21,'2026-12-01','2026-12-04',[123])
        self.assertEqual(value['method'],'POST')
        self.assertEqual(value['path'],'/adv/v1/normquery/stats')
        self.assertEqual(value['body']['items'],[{'advertId':21,'nmId':123}])
        self.assertNotIn('Authorization',str(value))


def flat(nm=123,kind='direct',**changes):
    value=dict(advertId=21,nmId=nm,date='2026-12-04',placement='search',
               conversionType=kind,currency='RUB',views=100,clicks=5,
               sum=100,atbs=1,orders=1,shks=1,sumPrice=500,canceled=0)
    value.update(changes)
    return value


class FlatStatistics(unittest.TestCase):
    def test_missing_zero_duplicate_and_foreign_rows_are_distinct(self):
        module=load();assert module is not None
        self.assertIsNone(module.analyse_statistics({'rows':[]},21,[123],'2026-12-01','2026-12-04')['spend'])
        zero=module.analyse_statistics({'rows':[flat(sum=0,sumPrice=0)]},21,[123],'2026-12-01','2026-12-04')
        self.assertEqual(zero['spend'],'0.00');self.assertIsNone(zero['raw_attributed_drr_percent'])
        for rows in ([flat(),flat()], [flat(advertId=22)], [flat(nm=999)],
                     [flat(currency='RUB'),flat(456,currency='USD')],
                     [flat(sum=None)], [flat(sum=True)], [flat(orders=.5)],
                     [flat(789,'associated',clicks=0,sum=1)], [flat(date='2026-11-30')]):
            with self.subTest(rows=rows),self.assertRaises(ValueError):
                module.analyse_statistics({'rows':rows},21,[123,456],'2026-12-01','2026-12-04')

    def test_flat_rows_keep_attribution_and_do_not_average_percentages(self):
        module=load();assert module is not None
        self.assertTrue(hasattr(module,'analyse_statistics'))
        rows=[flat(),flat(456,sum=50,sumPrice=0,orders=0,shks=0),
              flat(789,'associated',views=0,clicks=0,sum=0,sumPrice=300)]
        result=module.analyse_statistics({'rows':rows},21,[123,456],'2026-12-01','2026-12-04')
        self.assertEqual(result['spend'],'150.00')
        self.assertEqual(result['attributed_order_sum'],'800.00')
        self.assertEqual(result['raw_attributed_drr_percent'],'18.75')
        self.assertEqual(result['conversion_types']['associated']['order_sum'],'300.00')
        self.assertFalse(result['is_profit'])


class ClusterStatistics(unittest.TestCase):
    def test_fractional_and_invalid_counters_are_not_silently_truncated(self):
        module=load();assert module is not None
        def payload(**changes):
            row=dict(normQuery='Fixture',views=None,clicks=2,atbs=1,orders=0,spend=10)
            row.update(changes)
            return {'items':[{'advertId':21,'nmId':123,'dailyStats':[{'date':'2026-12-04','stat':row}]}]}
        for field in ('views','clicks','atbs','orders'):
            for value in (.5,True,-1):
                with self.subTest(field=field,value=value),self.assertRaises(ValueError):
                    module.analyse_clusters(payload(**{field:value}),21,[123],'2026-12-01','2026-12-04')
        mixed=payload();mixed['items'][0]['dailyStats'].append({'date':'2026-12-03','stat':dict(normQuery='Fixture',views=-1,clicks=1,atbs=0,orders=0,spend=1)})
        with self.assertRaises(ValueError):module.analyse_clusters(mixed,21,[123],'2026-12-01','2026-12-04')


class Growth(unittest.TestCase):
    def test_strict_five_percentage_points_needs_adjacent_comparable_snapshots(self):
        module=load();assert module is not None
        self.assertTrue(hasattr(module,'daily_growth'))
        before=dict(day='2026-12-03',month='2026-12',campaign_id=21,cabinet='LM',sku=123,drr=.05,period_verified=True)
        after=dict(before,day='2026-12-04',drr=.10)
        self.assertFalse(module.daily_growth(before,after)['needs_diagnosis'])
        after['drr']=.10001
        self.assertTrue(module.daily_growth(before,after)['needs_diagnosis'])
        after['day']='2026-12-05'
        self.assertIsNone(module.daily_growth(before,after)['needs_diagnosis'])
        after.update(day='2026-12-04',month='2027-01')
        self.assertIsNone(module.daily_growth(before,after)['needs_diagnosis'])


class Collection(unittest.TestCase):
    def test_non_object_response_is_saved_then_rejected(self):
        module=load();assert module is not None
        for value in (None,[],"unexpected response"):
            evidence=[]
            with self.subTest(payload=value),self.assertRaises(ValueError):
                module.collect('wb_laser_master',21,'2026-12-01','2026-12-04',transport=lambda plan:value,evidence_writer=evidence.append)
            self.assertEqual(len(evidence),1)
            self.assertFalse(evidence[0]['validated'])

    def test_missing_access_and_incomplete_metadata_stop_before_other_reads(self):
        module=load();assert module is not None
        with self.assertRaises(PermissionError):module.collect('wb_laser_master',21,'2026-12-01','2026-12-04')
        for payload in ({'adverts':[{'advertId':22}],'next':''},
                        {'adverts':[{'advertId':21,'settings':{'paymentType':'cpc'},'currency':'RUB','nms':[{'nmId':123}]}]}):
            calls=[]
            def transport(plan):
                calls.append(plan)
                if len(calls)>1:self.fail('Incomplete metadata must stop further reads')
                return payload
            with self.assertRaises(ValueError):module.collect('wb_laser_master',21,'2026-12-01','2026-12-04',transport=transport)
            self.assertEqual(len(calls),1)

    def test_collection_uses_full_verified_composition_and_conditional_actions(self):
        module=load();assert module is not None
        self.assertTrue(hasattr(module,'collect'))
        calls=[]
        def transport(plan):
            calls.append(plan)
            if plan['operation']=='campaign':return {'adverts':[{'advertId':21,'status':9,'currency':'RUB','settings':{'paymentType':'cpc','placements':['search']},'nms':[{'nmId':123},{'nmId':456}]}],'next':''}
            if plan['operation']=='statistics':return {'rows':[flat(),flat(456,sum=50,sumPrice=0,orders=0)]}
            return {'items':[{'advertId':21,'nmId':123,'dailyStats':[{'date':'2026-12-04','stat':{'normQuery':'Тестовый кластер','views':None,'clicks':20,'atbs':0,'orders':0,'shks':0,'spend':100}}]}]}
        result=module.collect('wb_laser_master',21,'2026-12-01','2026-12-04',transport=transport)
        self.assertEqual([x['operation'] for x in calls],['campaign','statistics','clusters'])
        self.assertEqual(calls[-1]['requested_skus'],[123,456])
        self.assertEqual(result['payment_type'],'cpc')
        self.assertEqual(result['cluster_findings'][0]['cluster'],'Тестовый кластер')
        self.assertEqual(result['cluster_findings'][0]['views'],None)
        self.assertFalse(result['mutations_authorized'])
        self.assertEqual(result['cause_status'],'not_established')
        self.assertEqual(result['cluster_members_without_data'],[456])
        self.assertEqual(result['status'],'PARTIAL')

    def test_partial_responses_are_saved_before_a_later_read_failure(self):
        module=load();assert module is not None
        evidence=[]
        def transport(plan):
            if plan['operation']=='campaign':return {'adverts':[{'advertId':21,'status':9,'currency':'RUB','settings':{'paymentType':'cpc'},'nms':[{'nmId':123}]}],'next':''}
            if plan['operation']=='statistics':return {'rows':[flat()]}
            raise TimeoutError('fixture failure')
        with self.assertRaises(TimeoutError):
            module.collect('wb_laser_master',21,'2026-12-01','2026-12-04',transport=transport,evidence_writer=evidence.append)
        self.assertEqual([x['request']['operation'] for x in evidence],['campaign','statistics'])


class HTTPBoundary(unittest.TestCase):
    def test_json_escaped_credential_echo_is_also_redacted(self):
        from unittest.mock import Mock
        from io import BytesIO
        module=load();assert module is not None
        credential='fixture-credential-not-real'
        encoded=''.join('\\u%04x'%ord(char) for char in credential)
        client=module.HTTPSReadTransport(lambda cabinet:credential,lambda plan:True)
        client.opener=Mock();client.opener.open.return_value=BytesIO(('{"echo":"'+encoded+'"}').encode())
        plan=module.request_plan('campaign','wb_laser_master',21,'2026-12-01','2026-12-04')
        self.assertEqual(client(plan)['echo'],'[REDACTED]')

    def test_429_is_not_retried_and_retry_hint_is_safe(self):
        from unittest.mock import Mock
        from io import BytesIO
        from email.message import Message
        import urllib.error
        module=load();assert module is not None
        client=module.HTTPSReadTransport(lambda cabinet:'fixture-secret',lambda plan:True)
        headers=Message();headers['Retry-After']='60'
        error=urllib.error.HTTPError(module.HOST,429,'fixture-secret',headers,BytesIO(b'fixture-secret'))
        client.opener=Mock();client.opener.open.side_effect=error
        plan=module.request_plan('campaign','wb_laser_master',21,'2026-12-01','2026-12-04')
        with self.assertRaises(PermissionError) as caught:client(plan)
        self.assertEqual(getattr(caught.exception,'retry_after',None),60)
        self.assertNotIn('fixture-secret',str(caught.exception))
        self.assertEqual(client.opener.open.call_count,1)

    def test_budget_claim_precedes_secret_and_redirects_are_denied(self):
        module=load();assert module is not None
        client=module.HTTPSReadTransport(lambda cabinet:self.fail('Secret accessed without claim'),lambda plan:False)
        plan=module.request_plan('campaign','wb_laser_master',21,'2026-12-01','2026-12-04')
        with self.assertRaises(PermissionError):client(plan)
        with self.assertRaises(PermissionError):module.NoRedirect().redirect_request(None,None,None,None,None,None)

    def test_http_request_is_exact_read_and_echoed_credentials_are_redacted(self):
        from unittest.mock import Mock
        from io import BytesIO
        module=load();assert module is not None
        credential='fixture-credential-not-real'
        client=module.HTTPSReadTransport(lambda cabinet:credential,lambda plan:True)
        response=BytesIO(('{"echo":"'+credential+'"}').encode())
        client.opener=Mock();client.opener.open.return_value=response
        plan=module.request_plan('clusters','wb_laser_master',21,'2026-12-01','2026-12-04',[123])
        self.assertEqual(client(plan)['echo'],'[REDACTED]')
        request=client.opener.open.call_args.args[0]
        self.assertEqual(request.method,'POST')
        self.assertEqual(request.full_url,module.HOST+'/adv/v1/normquery/stats')
        self.assertEqual(request.get_header('Authorization'),credential)

    def test_tampered_route_is_rejected_before_credentials_or_network(self):
        module=load();assert module is not None
        self.assertTrue(hasattr(module,'HTTPSReadTransport'))
        client=module.HTTPSReadTransport(lambda cabinet:self.fail('Credential access'),lambda plan:self.fail('Budget access'))
        plan=module.request_plan('campaign','wb_laser_master',21,'2026-12-01','2026-12-04')
        plan['path']='/adv/v0/start'
        with self.assertRaises(ValueError):client(plan)


class CommandLine(unittest.TestCase):
    def test_cli_plan_is_exercised_without_loading_credentials(self):
        import subprocess,sys,json
        from zoneinfo import ZoneInfo
        day=(datetime.now(ZoneInfo('Europe/Moscow')).date()-timedelta(days=1)).isoformat()
        result=subprocess.run([sys.executable,str(ROOT/'diagnostics.py'),'plan','--operation','statistics',
                               '--cabinet','wb_laser_master','--campaign-id','21','--from',day,'--to',day],
                              capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0)
        self.assertIn('PLAN_NOT_SENT',result.stdout)
        payload=json.loads(result.stdout)
        self.assertEqual(payload['request']['path'],'/api/advert/v4/fullstats')

"""Daily analysis consumes protected reads without changing control rules."""
import importlib.util
from pathlib import Path
import unittest
from datetime import datetime
from unittest.mock import patch
from test_protected_reader import load, request

ROOT=Path(__file__).parent

def reporter():
    s=importlib.util.spec_from_file_location('protected_report_test',ROOT/'daily_report.py')
    m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m

class ProtectedReport(unittest.TestCase):
    def data(self):
        m=reporter()
        old=dict(cabinet='LM',campaign_id=21,sku=123,status='активна',spend=100,drr=.1,orders_sum=1000,product_name='Тестовый товар')
        row=dict(old,spend=200,drr=.3)
        r=m.analyse([row],[dict(day='2026-12-04',month='2026-12',period_verified=True,items=[old])],day='2026-12-05',month='2026-12')
        return m,r
    def reply(self,r):
        intent=r['selected'][0]['diagnostic_request']
        return dict(status='COMPLETE',scope=dict(request(),start=intent['start'],end=intent['end']),source='WB_DIRECT',source_verified_live=True,mutations=0,observed_at='2026-12-05T12:00:00+03:00',analysis=dict(campaign_skus=[123],campaign_status=9,statistics=dict(status='OBSERVED_ROWS',currency='RUB',spend='100.00',attributed_order_sum='500.00',raw_attributed_drr_percent='20.00',conversion_types=dict(direct=dict(shks=1))),cluster_findings=[]))
    def test_adapter_consumes_seven_completed_days_and_preserves_table_drr(self):
        m,r=self.data();client=load('protected_client');self.assertIsNotNone(client)
        self.assertTrue(hasattr(client,'enrich'),'Protected results are not connected to the report')
        calls=[];reply=self.reply(r)
        class Fake:
            def read(s,*args):calls.append(args);return reply
        client.enrich(r,Fake(),clock=lambda:datetime.fromisoformat('2026-12-05T12:00:01+03:00'))
        self.assertEqual(calls,[('wb_laser_master',21,'2026-11-28','2026-12-04','2026-12-05')])
        self.assertEqual(r['selected'][0]['drr'],.3)
        self.assertEqual(r['selected'][0]['diagnostic_request']['state'],'COMPLETE')
        text=m.render(r)
        self.assertIn('WB',text);self.assertIn('100.00',text);self.assertIn('500.00',text)
        self.assertIn('без 0,7',text);self.assertNotIn('прямые данные WB не подтверждены',text)
    def test_unavailable_transport_does_not_invent_zero_or_abort_daily_report(self):
        m,r=self.data();client=load('protected_client');self.assertTrue(hasattr(client,'enrich'))
        class Fake:
            def read(s,*args):raise TimeoutError('DO_NOT_DISCLOSE')
        client.enrich(r,Fake())
        self.assertEqual(r['selected'][0]['diagnostic_request']['state'],'UNAVAILABLE')
        text=m.render(r);self.assertIn('не подтверждена',text)
        self.assertNotIn('DO_NOT_DISCLOSE',text);self.assertNotIn('WB: расход 0',text)
    def test_foreign_membership_or_stale_response_is_not_current_analysis(self):
        for change,state in ((dict(campaign_skus=[999]),'MAPPING_HOLD'),(dict(campaign_skus=[123,999]),'MAPPING_HOLD'),({},'STALE')):
            _,r=self.data();client=load('protected_client');self.assertTrue(hasattr(client,'enrich'))
            value=self.reply(r);value['analysis'].update(change)
            if state=='STALE':value['observed_at']='2026-12-05T10:00:00+03:00'
            class Fake:
                def read(s,*args):return value
            client.enrich(r,Fake(),clock=lambda:datetime.fromisoformat('2026-12-05T12:00:01+03:00'))
            self.assertEqual(r['selected'][0]['diagnostic_request']['state'],state)
    def test_build_really_invokes_the_integration_after_selection(self):
        m,_=self.data();self.assertTrue(hasattr(m,'enrich_diagnostics'),'Daily build has no integration hook')
        with patch.object(m,'context',return_value=([],[],{'month':'2026-12'})),patch.object(m,'quality',return_value=dict(fresh=True,issues=[],campaigns={})),patch.object(m,'enrich_diagnostics') as enrich:
            m.build(Path('/unused'),None,None,datetime.fromisoformat('2026-12-05T12:00:00+03:00'),{'status':'completed'})
            enrich.assert_called_once()

if __name__=='__main__':unittest.main()

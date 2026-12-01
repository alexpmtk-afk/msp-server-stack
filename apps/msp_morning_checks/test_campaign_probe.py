import importlib.util
from pathlib import Path
import tempfile
import unittest
import json
import sqlite3
from unittest.mock import patch


def candidate():
    p=Path(__file__).with_name('campaign_probe.py')
    if not p.exists():return None
    s=importlib.util.spec_from_file_location('morning_campaign_probe_test',p)
    assert s is not None and s.loader is not None
    m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m


class ProbeTests(unittest.TestCase):
    def test_check_time_and_cooldown_start_after_actual_response(self):
        m=candidate();assert m is not None
        ticks=iter([10000,10005])
        with tempfile.TemporaryDirectory() as temp:
            p=m.CampaignProbe(temp,candidates=lambda day:[{'campaign_id':123,'blockid':3}],call=lambda *a,**k:{'status':'paused','campaign_id':123,'blockid':3,'campaign_status_id':11,'status_label':'На паузе','sender_entered':True},clock=lambda:next(ticks))
            r=p.read('2026-12-01',p.arguments('2026-12-01'))
            self.assertEqual(r['_probe_checked_at'],10005)
            self.assertEqual(json.loads((Path(temp)/'vendor-3.json').read_text())['next_at'],13605)

    def test_new_install_requires_shared_campaign_adapter_before_side_effects(self):
        path=Path(__file__).with_name('install.py');spec=importlib.util.spec_from_file_location('campaign_install_test',path)
        assert spec is not None and spec.loader is not None
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as temp:
            setattr(module,'TARGET',Path(temp)/'runtime');setattr(module,'UNITS',Path(temp)/'units');setattr(module,'ADAPTER',Path(temp)/'missing.py')
            with patch.object(module.pwd,'getpwuid') as identity, patch.object(module.subprocess,'run',side_effect=AssertionError('Must reject before tests or deployment')):
                identity.return_value.pw_name='hermes'
                with self.assertRaisesRegex(SystemExit,'campaign adapter'):module.main()

    def test_missing_candidates_never_guess_a_number(self):
        m=candidate();assert m is not None
        with tempfile.TemporaryDirectory() as temp:
            p=m.CampaignProbe(temp,candidates=lambda day:[],call=lambda *a,**k:self.fail('Unexpected request'))
            with self.assertRaises(ValueError):p.arguments('2026-12-01')

    def test_uncertain_read_is_not_replayed_after_restart(self):
        m=candidate();assert m is not None
        calls=[]
        def broken(*a,**k):calls.append(1);raise TimeoutError()
        with tempfile.TemporaryDirectory() as temp:
            p=m.CampaignProbe(temp,candidates=lambda day:[{'campaign_id':123,'blockid':3}],call=broken,clock=lambda:10000)
            args=p.arguments('2026-12-01')
            with self.assertRaises(TimeoutError):p.read('2026-12-01',args)
            self.assertEqual(p.read('2026-12-01',args)['_probe_not_checked'],'CAMPAIGN_PREVIOUS_READ_UNCERTAIN')
            self.assertEqual(calls,[1])

    def test_write_ahead_failure_prevents_provider_call(self):
        m=candidate();assert m is not None
        with tempfile.TemporaryDirectory() as temp:
            p=m.CampaignProbe(temp,candidates=lambda day:[{'campaign_id':123,'blockid':3}],call=lambda *a,**k:self.fail('Network before admission'))
            args=p.arguments('2026-12-01')
            with patch.object(m,'atomic',side_effect=OSError('disk')):
                with self.assertRaises(OSError):p.read('2026-12-01',args)

    def test_vendor_cooldown_does_not_switch_to_another_id(self):
        m=candidate();assert m is not None
        with tempfile.TemporaryDirectory() as temp:
            p=m.CampaignProbe(temp,candidates=lambda day:[{'campaign_id':123,'blockid':3}],call=lambda *a,**k:self.fail('Vendor cooldown ignored'),clock=lambda:10000)
            m.atomic(Path(temp)/'vendor-3.json',{'next_at':13000})
            args=p.arguments('2026-12-01');r=p.read('2026-12-01',args)
            self.assertEqual(r['_probe_not_checked'],'CAMPAIGN_VENDOR_COOLDOWN')
            self.assertEqual(p.arguments('2026-12-01'),args)

    def test_conflicted_or_stale_database_identity_is_excluded(self):
        m=candidate();assert m is not None
        with tempfile.TemporaryDirectory() as temp:
            db=Path(temp)/'registry.sqlite3';c=sqlite3.connect(db)
            c.execute('CREATE TABLE advertising_daily_observations(day,campaign_id,cabinet,snapshot_json)')
            for cid,cab,bid in ((123,'НМБ',3),(123,'UNKNOWN',None),(456,'LM',2)):
                c.execute('INSERT INTO advertising_daily_observations VALUES (?,?,?,?)',('2026-12-01',cid,cab,json.dumps({'campaign_id':cid,'expected_blockid':bid})))
            c.commit();c.close()
            self.assertEqual(m.known_campaigns('2026-12-02',db),[{'campaign_id':456,'blockid':2,'source_day':'2026-12-01'}])
            self.assertEqual(m.known_campaigns('2026-12-09',db),[])

    def test_blank_or_foreign_campaign_is_not_functional_success(self):
        from monitor import check_block
        for payload in ({}, {'campaign_id':999,'blockid':3,'campaign_status_id':11,'status':'paused','status_label':'На паузе'}):
            class Reader:
                def initialize(self):pass
                def tools(self):return [{'name':'wb_campaign_status','inputSchema':{'type':'object'},'annotations':{'readOnlyHint':True,'destructiveHint':False}}]
                def campaign_probe_arguments(self,day):return {'campaign_id':123}
                def read(self,name,args):return {'structuredContent':payload}
            r=check_block(Reader(),['Управление рекламными кампаниями WB'],'2026-12-01')
            self.assertEqual(r['sections'][0]['status'],'INVALID_RESPONSE')

    def test_reused_status_reports_original_check_time(self):
        from mcp_retry import format_report
        result={'finished_at_msk':'2026-12-01T06:42:00+03:00','catalog_status':'FRESH_DOCUMENTATION','sections':[{'title':'Управление рекламными кампаниями WB','status':'READ_OK','reused':True,'checked_at':1796095800}]}
        self.assertIn('проверено',format_report(result))

    def test_monitor_uses_status_not_mutations_for_current_advertising_section(self):
        from monitor import check_block
        calls=[]
        class Reader:
            def initialize(self):pass
            def tools(self):
                return [{'name':'wb_campaign_status','inputSchema':{'type':'object','properties':{'campaign_id':{'type':'integer'}},'required':['campaign_id'],'additionalProperties':False},'annotations':{'readOnlyHint':True,'destructiveHint':False}}]
            def campaign_probe_arguments(self,day):return {'campaign_id':123}
            def read(self,name,args):
                calls.append((name,args))
                return {'structuredContent':{'campaign_id':123,'blockid':3,'campaign_status_id':11,'status':'paused','status_label':'На паузе'},'_probe_checked_at':10000,'_probe_reused':False}
        result=check_block(Reader(),['Управление рекламными кампаниями WB'],'2026-12-01')
        self.assertEqual(result['sections'][0]['status'],'READ_OK')
        self.assertEqual(calls,[('wb_campaign_status',{'campaign_id':123})])
        self.assertEqual(result['sections'][0]['campaign_id'],123)

    def test_selected_real_id_is_durable_and_vendor_request_not_repeated(self):
        m=candidate();self.assertIsNotNone(m,'Durable campaign probe is missing');assert m is not None
        calls=[]
        def call(cid,expected_blockid):
            calls.append(cid)
            return {'status':'paused','campaign_id':cid,'blockid':expected_blockid,'campaign_status_id':11,'status_label':'На паузе','sender_entered':True}
        with tempfile.TemporaryDirectory() as temp:
            probe=m.CampaignProbe(Path(temp),candidates=lambda day:[{'campaign_id':123,'blockid':3}],call=call,clock=lambda:10000,choose=lambda xs:xs[0])
            args=probe.arguments('2026-12-01');self.assertEqual(args,{'campaign_id':123})
            first=probe.read('2026-12-01',args)
            again=m.CampaignProbe(Path(temp),candidates=lambda day:self.fail('Selection must survive restart'),call=call,clock=lambda:10180,choose=lambda xs:self.fail('Do not pick another ID'))
            self.assertEqual(again.arguments('2026-12-01'),args)
            second=again.read('2026-12-01',args)
            self.assertEqual(calls,[123]);self.assertFalse(first['_probe_reused']);self.assertTrue(second['_probe_reused'])
            self.assertEqual(first['_probe_checked_at'],second['_probe_checked_at'])


if __name__=='__main__':unittest.main()

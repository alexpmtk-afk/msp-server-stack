import copy,io,json,tempfile,unittest
from datetime import datetime,date,timedelta
from pathlib import Path
from typing import Any
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo
from apps.msp_daily_reports import month_guard as guard


def serial(day):return (day-date(1899,12,30)).days

class FakeClient:
    def __init__(self):
        self.value=serial(date(2026,11,1));self.edit=False;self.writes=[]
        self.rule={'condition':{'type':'ONE_OF_RANGE','values':[{'userEnteredValue':"='summary'!$U$1:$U$29"}]},'strict':True}
        self.format={'type':'DATE','pattern':'mmm yy'}
    def read_cell(self):return copy.deepcopy({'serial':self.value,'validation':self.rule,'format':self.format})
    def can_edit(self):return self.edit
    def allowed_values(self,cell):return [serial(date(2026,11,1)),serial(date(2026,12,1))]
    def set_month(self,value,before):self.writes.append(value);self.value=value
    def capture(self):return {'selector':self.read_cell(),'summary':[['summary']],'plan_cells':{'B1':'01.12.2026','B4':'100','B14':'50'}}

class MonthTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.client=FakeClient();self.notices=[]
        self.now=datetime(2026,12,2,9,20,tzinfo=ZoneInfo('Europe/Moscow'))
    def engine(self):
        return guard.MonthGuard(self.root,self.client,lambda text:self.notices.append(text) or {'message_id':7})
    def test_wrong_month_without_editor_blocks_and_alerts_once(self):
        engine=self.engine()
        engine.step(self.now);result=engine.step(self.now)
        self.assertEqual(result['status'],'BLOCKED_PERMISSION')
        self.assertEqual(self.client.writes,[])
        self.assertEqual(len(self.notices),1)
        self.assertIn('2026-11',self.notices[0]);self.assertIn('2026-12',self.notices[0])

    def test_correct_month_requires_two_fresh_stable_reads_without_write(self):
        self.client.value=serial(date(2026,12,1));engine=self.engine()
        self.assertEqual(engine.step(self.now)['status'],'WAITING_STABILITY')
        self.assertEqual(engine.step(self.now+timedelta(seconds=6))['status'],'READY')
        self.assertEqual(self.client.writes,[]);self.assertEqual(self.notices,[])

    def test_switch_chooses_dropdown_date_preserves_structure_then_waits(self):
        self.client.edit=True;engine=self.engine();before=self.client.read_cell()
        self.assertEqual(engine.step(self.now)['status'],'WAITING_RECALC')
        self.assertEqual(self.client.writes,[serial(date(2026,12,1))])
        self.assertEqual(self.client.read_cell()['validation'],before['validation'])
        self.assertEqual(engine.step(self.now+timedelta(seconds=61))['status'],'WAITING_STABILITY')
        self.assertEqual(engine.step(self.now+timedelta(seconds=67))['status'],'READY')
        self.assertEqual(len(self.client.writes),1)

    def test_corrected_month_is_notified_even_while_formulas_are_loading(self):
        self.client.edit=True;original=self.client.capture
        def capture():
            data=original();data['plan_cells']['B4']='#REF!';return data
        self.client.capture=capture
        self.assertEqual(self.engine().step(self.now)['status'],'WAITING_FORMULAS')
        self.assertEqual(len(self.notices),1)
        self.assertIn('2026-12',self.notices[0])

    def test_unknown_write_is_not_replayed(self):
        self.client.edit=True
        def uncertain(value,before):self.client.writes.append(value);raise TimeoutError()
        self.client.set_month=uncertain;engine=self.engine()
        self.assertEqual(engine.step(self.now)['status'],'WRITE_UNCERTAIN')
        self.assertEqual(engine.step(self.now+timedelta(minutes=10))['status'],'WRITE_UNCERTAIN')
        self.assertEqual(len(self.client.writes),1)

    def test_unknown_write_that_reached_target_recovers_by_readback(self):
        self.client.edit=True
        def uncertain(value,before):self.client.writes.append(value);self.client.value=value;raise TimeoutError()
        self.client.set_month=uncertain;engine=self.engine()
        self.assertEqual(engine.step(self.now)['status'],'WAITING_RECALC')
        engine.step(self.now+timedelta(seconds=61))
        self.assertEqual(engine.step(self.now+timedelta(seconds=67))['status'],'READY')
        self.assertEqual(len(self.client.writes),1)

    def test_missing_dropdown_current_month_does_not_change_list(self):
        self.client.edit=True;self.client.allowed_values=lambda cell:[serial(date(2026,11,1))]
        self.assertEqual(self.engine().step(self.now)['status'],'DROPDOWN_TARGET_MISSING')
        self.assertEqual(self.client.writes,[])

    def test_stale_report_payload_is_blocked(self):
        self.client.value=serial(date(2026,12,1));engine=self.engine()
        engine.step(self.now)
        result=engine.step(self.now+timedelta(seconds=6),{'date':'2026-12-01','cells':{'B4':'999'}})
        self.assertEqual(result['status'],'PAYLOAD_CHANGED')

    def test_month_changed_during_report_never_writes_or_sends(self):
        self.client.edit=True
        self.assertEqual(self.engine().step(self.now,allow_write=False)['status'],'MONTH_CHANGED_DURING_REPORT')
        self.assertEqual(self.client.writes,[])

    def test_month_boundary_does_not_compare_previous_month_to_current(self):
        self.client.value=serial(date(2026,12,1))
        self.assertEqual(self.engine().step(self.now.replace(day=1))['status'],'PERIOD_CONFLICT')

    def test_first_day_keeps_previous_month_and_allows_fresh_report(self):
        for day in (date(2026,12,1),date(2027,1,1),date(2028,3,1)):
            with self.subTest(day=day):
                now=datetime.combine(day,self.now.timetz())
                previous=day-timedelta(days=1)
                client=FakeClient();client.value=serial(previous.replace(day=1));client.edit=True
                client.capture=lambda client=client,previous=previous:{'selector':client.read_cell(),'summary':[['summary']],'plan_cells':{'B1':previous.strftime('%d.%m.%Y'),'B4':'100','B14':'50'}}
                notices=[]
                engine=guard.MonthGuard(self.root/day.isoformat(),client,lambda text:notices.append(text) or {'message_id':7})
                self.assertEqual(engine.step(now)['status'],'WAITING_STABILITY')
                self.assertEqual(engine.step(now+timedelta(seconds=6))['status'],'READY')
                self.assertEqual(client.writes,[]);self.assertEqual(notices,[])

    def test_first_day_never_corrects_even_a_wrong_selector(self):
        self.client.edit=True;self.client.value=serial(date(2026,10,1))
        self.assertEqual(self.engine().step(self.now.replace(day=1))['status'],'PERIOD_CONFLICT')
        self.assertEqual(self.client.writes,[])

    def test_uncertain_notification_is_not_replayed(self):
        calls=[]
        def failure(text):calls.append(text);raise TimeoutError()
        engine=guard.MonthGuard(self.root,self.client,failure)
        engine.step(self.now);engine.step(self.now+timedelta(minutes=10))
        self.assertEqual(len(calls),1)

    def test_date_selection_handles_new_year_and_leap_month(self):
        for day in (date(2027,1,1),date(2028,2,1)):
            self.assertEqual(guard.choose([serial(day)],day),serial(day))


class TransportTests(unittest.TestCase):
    def test_runtime_book_identity_mismatch_precedes_any_google_call(self):
        from apps.msp_daily_reports import month_preflight
        def module(name):
            return SimpleNamespace(SHEET_ID='wrong-book') if name=='daily' else SimpleNamespace(BOOK='approved-book')
        with patch.object(month_preflight.importlib,'import_module',side_effect=module),patch.object(month_preflight,'GoogleClient') as client,patch.object(month_preflight,'MonthGuard') as engine:
            engine.return_value.step.return_value={'status':'READY'}
            with self.assertRaises(ValueError):
                month_preflight.check(Path('.'),datetime.now(guard.MSK))
            client.assert_not_called()

    def client(self)->Any:
        from apps.msp_daily_reports.month_transport import GoogleClient
        client=GoogleClient.__new__(GoogleClient)
        client.book='b'*30;client.base='https://sheets.googleapis.com/v4/spreadsheets/'+client.book
        return client
    def test_oauth_uses_form_encoding_not_json(self):
        captured=[]
        class Reply(io.BytesIO):
            def __enter__(self):return self
            def __exit__(self,*args):self.close()
        class Opener:
            def open(self,request,timeout):captured.append(request);return Reply(b'{"access_token":"TEST_FIXTURE"}')
        client=self.client();client.opener=Opener()
        client._http('https://oauth2.googleapis.com/token',payload={'grant_type':'fixture','assertion':'fixture'})
        self.assertIn('application/x-www-form-urlencoded',captured[0].get_header('Content-type'))
        self.assertEqual(captured[0].data,b'grant_type=fixture&assertion=fixture')
    def test_write_payload_changes_only_k1_value(self):
        client=self.client();value=serial(datetime.now(guard.MSK).date().replace(day=1))
        before={'serial':value-1,'validation':{'test':True},'format':{'type':'DATE'}}
        client.read_cell=lambda:before;client.can_edit=lambda:True
        client.allowed_values=lambda cell:[value];client._write_token=lambda:'TEST_FIXTURE'
        calls=[];client._http=lambda url,**kwargs:calls.append((url,kwargs)) or {}
        client.set_month(value,before)
        request=calls[0][1]['payload']['requests'][0]['updateCells']
        self.assertEqual(request['fields'],'userEnteredValue')
        self.assertEqual(request['start'],{'sheetId':0,'rowIndex':0,'columnIndex':10})
        self.assertEqual(request['rows'],[{'values':[{'userEnteredValue':{'numberValue':value}}]}])

if __name__=='__main__':unittest.main()

import copy,io,json,tempfile,unittest,urllib.error
from pathlib import Path
from datetime import date,datetime,timedelta
from unittest.mock import patch
from apps.msp_daily_reports import month_guard as guard
import test_msp_report_month_guard as fixtures
FakeClient=fixtures.FakeClient
serial=fixtures.serial


class K1RegressionTests(unittest.TestCase):
    def test_capture_failure_after_correct_selector_never_says_month_undefined(self):
        client=FakeClient();client.value=serial(date(2026,12,1))
        def fail():raise RuntimeError('private URL must not leak')
        client.capture=fail;notices=[]
        with tempfile.TemporaryDirectory() as tmp:
            now=datetime(2026,12,3,9,25,tzinfo=guard.MSK)
            result=guard.MonthGuard(tmp,client,lambda t:notices.append(t) or {'message_id':7}).step(now)
            self.assertEqual(result['status'],'READ_UNAVAILABLE')
            self.assertNotIn('не определён',notices[0])
            self.assertIn('2026-12',notices[0])
            self.assertIn('расчёт',notices[0].lower())
            self.assertNotIn('private URL',notices[0])
            state=json.loads((Path(tmp)/'preflight/month/2026-12-03.json').read_text())
            self.assertEqual(state['read_error']['stage'],'report_snapshot')

    def test_text_formats_are_independent_of_operating_system_locale(self):
        variants=['декабрь 2026','ДЕКАБРЯ 2026 г.','дек. 26','дек26','2026 декабрь','01 декабря 2026','December 2026','Dec 26','12.2026','2026-12','01.12.2026',date(2026,12,17),46357]
        for value in variants:
            with self.subTest(value=value):self.assertEqual(guard.month(value),date(2026,12,1))

    def test_transport_reads_numeric_or_text_dates_without_requiring_date_format(self):
        for value,kind,locale in [(46357,'numberValue','ru_RU'),('дек. 26','stringValue','ru_RU'),('12/01/2026','stringValue','en_US')]:
            with self.subTest(value=value):
                client=fixtures.TransportTests().client()
                validation=copy.deepcopy(FakeClient().rule);validation['showCustomUi']=True
                cell={'userEnteredValue':{kind:value},'effectiveValue':{kind:value},'formattedValue':str(value),'dataValidation':validation,'userEnteredFormat':{'numberFormat':{'type':'TEXT'}}}
                response={'spreadsheetId':client.book,'properties':{'title':'_ЭКОНОМИКА','timeZone':'Europe/Moscow','locale':locale},'sheets':[{'properties':{'sheetId':0,'title':'сводная общая'},'data':[{'rowData':[{'values':[cell]}]}]}]}
                client.get=lambda **kw:response
                result=client.read_cell()
                self.assertEqual(guard.month(result['serial']),date(2026,12,1))
                self.assertEqual(result['raw_value'],value)

    def test_transient_get_is_retried_but_post_and_permission_denial_are_not(self):
        class Reply(io.BytesIO):
            def __enter__(self):return self
            def __exit__(self,*args):self.close()
        client=fixtures.TransportTests().client()
        from types import SimpleNamespace
        from unittest.mock import Mock
        client.opener=SimpleNamespace(open=Mock(side_effect=[TimeoutError(),Reply(b'{}')]))
        with patch('apps.msp_daily_reports.month_transport.time.sleep'):
            self.assertEqual(client._http(client.base),{})
        self.assertEqual(client.opener.open.call_count,2)
        client.opener.open=Mock(side_effect=TimeoutError())
        with self.assertRaises(RuntimeError):client._http(client.base+':batchUpdate',payload={'requests':[]})
        self.assertEqual(client.opener.open.call_count,1)
        from email.message import Message
        client.opener.open=Mock(side_effect=urllib.error.HTTPError(client.base,403,'denied',Message(),None))
        with self.assertRaises(RuntimeError):client._http(client.base)
        self.assertEqual(client.opener.open.call_count,1)

    def test_cell_period_uses_effective_value_not_formatted_label(self):
        from apps.msp_daily_reports.period_value import cell_month
        for value in (46357,'декабрь 2026','дек. 26','12.2026'):
            key='numberValue' if isinstance(value,int) else 'stringValue'
            self.assertEqual(cell_month({'effectiveValue':{key:value},'formattedValue':'not a date'},locale='ru_RU'),date(2026,12,1))
        with self.assertRaises(ValueError):cell_month({'effectiveValue':{'errorValue':{}},'formattedValue':'December 2026'})

    def test_all_month_names_invalid_values_and_ambiguous_dates(self):
        from apps.msp_daily_reports.period_value import NAMES
        for number,names in enumerate(NAMES,1):
            for name in names.split():
                self.assertEqual(guard.month(name.upper()+'.\u00a02026'),date(2026,number,1))
        for value in ('декабрь','2026','31.02.2026','13.2026','foo 2026',True,None,0,float('nan')):
            with self.subTest(value=value),self.assertRaises(ValueError):guard.month(value)
        self.assertEqual(guard.month('12/01/2026',locale='en_US'),date(2026,12,1))
        self.assertEqual(guard.month('12/01/2026',locale='ru_RU'),date(2026,1,1))
        with self.assertRaises(ValueError):guard.month('12/01/2026')

    def test_last_known_month_is_not_fresh_confirmation_after_selector_read_fails(self):
        client=FakeClient();client.value=serial(date(2026,12,1));notices=[]
        now=datetime(2026,12,2,9,20,tzinfo=guard.MSK)
        with tempfile.TemporaryDirectory() as tmp:
            engine=guard.MonthGuard(tmp,client,lambda t:notices.append(t) or {'message_id':7})
            engine.step(now)
            def fail():raise TimeoutError()
            client.read_cell=fail
            engine.step(now+timedelta(minutes=5))
            self.assertIn('Последнее подтверждение: 2026-12',notices[-1])
            self.assertIn('Сейчас повторное чтение K1 не подтверждено',notices[-1])

    def test_text_dropdown_write_preserves_literal_type_and_existing_fields(self):
        client=fixtures.TransportTests().client()
        target=datetime.now(guard.MSK).strftime('%m.%Y')
        before={'serial':46326,'raw_value':'11.2026','validation':{'test':True},'format':{'type':'TEXT'},'locale':'ru_RU'}
        client.read_cell=lambda:copy.deepcopy(before);client.can_edit=lambda:True
        client.allowed_values=lambda cell:[target];client._write_token=lambda:'TEST_FIXTURE'
        calls=[];client._http=lambda url,**kw:calls.append(kw)
        client.set_month(target,before)
        update=calls[0]['payload']['requests'][0]['updateCells']
        self.assertEqual(update['fields'],'userEnteredValue')
        self.assertEqual(update['rows'][0]['values'][0]['userEnteredValue'],{'stringValue':target})

if __name__=='__main__':unittest.main()

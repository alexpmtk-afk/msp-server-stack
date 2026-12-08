"""Hermetic live-chain acceptance. No Telegram, model, live data or prices."""
from pathlib import Path
import sys
import tempfile
import time
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'production-correspondence'))
from runtime import Book
from engine import Engine


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir='/home/hermes/.hermes/cache/scratch')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.contacts = {'mvn_antlazer': 101, 'nixonkos': 102, 'lubov_artamonova1': 103, 'kezim3000': 104}
        self.book = Book(self.root/'contacts.sqlite3', {h:h for h in self.contacts})
        for h in self.contacts:
            self.book.receive(self.update(h, '/start', 1), 900)
        self.sends = []
        self.registry = []
        self.interpret_calls = 0
        self.engine = Engine(self.root/'live.sqlite3', self.book,
            sender=self.sender, interpreter=self.interpret, registry_sink=self.registry_sink)

    def update(self, handle, text, mid, parent=None):
        uid = self.contacts[handle]
        m = {'message_id': mid, 'date': int(time.time()), 'text': text,
             'chat': {'id': uid, 'type': 'private'}, 'from': {'id': uid, 'username': handle, 'is_bot': False}}
        if parent:
            m['reply_to_message'] = {'message_id': parent, 'text':'Вопрос', 'chat':m['chat'], 'from':{'id':900,'is_bot':True}}
        return {'message':m}

    def sender(self, chat, topic, text, **kwargs):
        mid = 100 + len(self.sends)
        self.sends.append((chat, topic, text, kwargs))
        return {'success':True, 'chat_id':str(chat), 'thread_id':str(topic), 'message_id':str(mid), 'text':text,
                **({'reply_to_message_id':kwargs['reply_to_message_id']} if kwargs.get('reply_to_message_id') else {})}

    def registry_sink(self, case, kind, payload):
        self.registry.append((case['id'], kind, payload))

    def interpret(self, case, messages):
        self.interpret_calls += 1
        quantity = 500 if any(m['text']=='500' for m in messages) else None
        return {'outcome':'confirmed', 'confirmed_date':case['boundary'], 'quantity':quantity,
                'evidence_message_ids':[m['message_id'] for m in messages],
                'clarification':None if quantity else 'quantity'}

    def evidence(self):
        return {'decision':'RAISE','sku':'123456789','internal_article':'TEST.1','boundary':'2026-11-12',
                'days':3,'listings':[{'marketplace':'wb','store':'fixture','product_name':'Изделие'}],
                'rows':[{'source':'sewing','assessment':'after_boundary','remaining_qty':'700','confirmed_date':'2026-11-14',
                         'source_row':17,'order_number':'FIXTURE','product_name':'Изделие'}], 'source_errors':[]}

    def test_contact_window_is_one_to_ten_calendar_days_inclusive(self):
        from datetime import date, timedelta
        for gap in (-1,0,1,5,6,8,10,11):
            with self.subTest(gap=gap):
                item=self.evidence()
                item['rows'][0]['confirmed_date']=(date.fromisoformat(item['boundary'])+timedelta(days=gap)).isoformat()
                self.assertEqual(Engine.contact_plan(item) is not None,1 <= gap <= 10)

    def test_ten_day_gap_requests_both_contacts_before_original_boundary(self):
        item=self.evidence();item['rows'][0]['confirmed_date']='2026-11-22'
        self.engine.admit(1000,'2026-11-09T00:00:00+00:00','Поднять цену fixture',item)
        self.engine.tick()
        self.assertEqual({s[0] for s in self.sends},{103,104})
        for _,_,text,_ in self.sends:
            self.assertIn('не позднее 12.11.2026 включительно',text)
            self.assertIn('запланирована на 22.11.2026',text)
            self.assertIn('№ FIXTURE',text)

    def test_wood_table_only_keeps_advice_without_private_requests_or_model(self):
        item=self.evidence();item['rows'][0].update(source='wood',order_number=None)
        case_id=self.engine.admit(1000,'2026-12-02T09:00:00+00:00','Поднять цену fixture',item)
        self.assertEqual(self.engine.case(case_id)['contact_policy'],'wood_table_only')
        self.engine.tick()
        self.assertEqual({(s[0],s[1]) for s in self.sends},{(-1002485321031,758)})
        self.assertEqual(self.engine.case(case_id)['decision'],'RAISE')
        self.assertEqual(self.engine.case(case_id)['status'],'done')
        self.assertEqual(self.interpret_calls,0)
        self.assertEqual(self.book.pending(),[])
        self.engine.tick();self.assertEqual(len(self.sends),1)

    def test_both_private_requests_include_exact_order_numbers_of_target_batches(self):
        item=self.evidence()
        item['rows']=[
            {'source':'metal','assessment':'completed','remaining_qty':'0','confirmed_date':'2026-11-01','order_number':'COMPLETED-WRONG'},
            {'source':'metal','assessment':'after_boundary','remaining_qty':'76','confirmed_date':'2026-11-14','order_number':'ЛУУН-000298','invoice_number':'INVOICE-WRONG'},
            {'source':'metal','assessment':'after_boundary','remaining_qty':'12','confirmed_date':'2026-11-14','order_number':'000299/1'},
            {'source':'metal','assessment':'after_boundary','remaining_qty':'20','confirmed_date':'2026-11-15','order_number':'LATER-WRONG'}]
        self.engine.admit(1000,'2026-11-09T00:00:00+00:00','Поднять цену fixture',item)
        self.engine.tick()
        self.assertEqual({s[0] for s in self.sends},{101,102})
        for _,_,text,_ in self.sends:
            self.assertIn('№ ЛУУН-000298',text)
            self.assertIn('№ 000299/1',text)
            self.assertNotIn('COMPLETED-WRONG',text)
            self.assertNotIn('INVOICE-WRONG',text)
            self.assertNotIn('LATER-WRONG',text)
        self.engine.tick()
        self.assertEqual(len(self.sends),2)

    def test_yes_without_reply_then_quantity_completes_once_without_prices(self):
        case_id = self.engine.admit(1000, '2026-11-09T00:00:00+00:00', 'Поднять цену fixture', self.evidence())
        self.engine.tick()
        self.assertEqual(len(self.sends),2)
        self.assertEqual({s[0] for s in self.sends},{103,104})
        self.assertTrue(all('ТЕСТ' not in s[2] and 'SKU' not in s[2] for s in self.sends))
        self.book.receive(self.update('kezim3000','да',20),900)
        self.engine.tick()
        self.assertEqual(len(self.sends),3)
        self.assertEqual(self.sends[-1][3]['reply_to_message_id'],20)
        self.book.receive(self.update('kezim3000','500',21),900)
        self.engine.tick()
        self.assertEqual(len(self.sends),5)
        self.assertEqual({(s[0],s[1]) for s in self.sends[-2:]},{(-1002138996472,1),(-1002485321031,758)})
        self.assertEqual(self.engine.case(case_id)['status'],'done')
        self.assertEqual(self.engine.case(case_id)['decision'],'NO_RAISE')
        self.assertEqual(self.book.pending(),[])
        self.engine.tick();self.assertEqual(len(self.sends),5)
        self.assertEqual(self.interpret_calls,2)
        self.assertTrue(any(kind=='completed' for _,kind,_ in self.registry))


    def test_repeated_condition_does_not_repeat_requests_when_import_metadata_changes(self):
        first = self.engine.admit(1000, '2026-11-09T00:00:00+00:00', 'first fixture', self.evidence())
        item = self.evidence()
        item['rows'][0]['last_seen_run'] = 999
        second = self.engine.admit(1001, '2026-11-09T00:01:00+00:00', 'repeat fixture', item)
        self.assertEqual(first, second)
        self.engine.tick()
        self.assertEqual(len(self.sends), 2)


    def test_new_signal_from_november_twenty_runs_a_fresh_full_cycle(self):
        item = self.evidence()
        item['boundary'] = '2026-11-29'
        item['rows'][0]['confirmed_date'] = '2026-12-07'
        first = self.engine.admit(1000, '2026-11-19T08:00:00+00:00', 'old fixture', item)
        self.engine.tick()
        self.book.receive(self.update('kezim3000', '500', 20), 900)
        self.engine.tick()
        self.assertEqual(self.engine.case(first)['status'], 'done')
        old_send_count = len(self.sends)
        second = self.engine.admit(1001, '2026-11-19T21:00:00+00:00', 'new fixture', item)
        self.assertNotEqual(first, second)
        self.engine.tick()
        self.assertEqual(len(self.sends), old_send_count + 2)
        self.assertEqual(self.engine.case(second)['status'], 'waiting')
        self.book.receive(self.update('kezim3000', '500', 21), 900)
        self.engine.tick()
        self.assertEqual(self.engine.case(second)['status'], 'done')
        self.assertEqual(len(self.sends), old_send_count + 4)
        self.assertEqual(self.engine.admit(1001, '2026-11-19T21:00:00+00:00', 'new fixture', item), second)
        self.engine.tick()
        self.assertEqual(len(self.sends), old_send_count + 4)

    def test_original_signal_is_not_reopened_by_changed_plan_or_source_text(self):
        item = self.evidence()
        item['rows'] = []
        first = self.engine.admit(1000, '2026-11-19T08:00:00+00:00', 'old fixture', item)
        self.engine.tick()
        self.assertEqual(self.engine.case(first)['status'], 'done')
        second = self.engine.admit(1000, '2026-11-19T08:00:00+00:00', 'edited fixture', self.evidence())
        self.assertEqual(first, second)
        self.engine.tick()
        self.assertEqual(len(self.sends), 1)

    def test_registry_failure_after_model_retries_from_saved_interpretation(self):
        cid = self.engine.admit(1000, '2026-11-09T00:00:00+00:00', 'fixture', self.evidence())
        self.engine.tick()
        original = self.engine.registry_sink
        failed = []
        def sink(case, kind, payload):
            if kind == 'response_interpreted' and not failed:
                failed.append(True)
                raise OSError('fixture transient registry failure')
            return original(case, kind, payload)
        self.engine.registry_sink = sink
        self.book.receive(self.update('kezim3000', 'да', 20), 900)
        self.engine.tick()
        self.assertEqual(self.engine.case(cid)['status'], 'retry_operation')
        self.assertEqual(self.interpret_calls, 1)
        self.engine.clock = lambda: self.engine.case(cid)['retry_at'] + 1
        self.engine.tick()
        self.assertEqual(self.engine.case(cid)['status'], 'waiting')
        self.assertEqual(self.interpret_calls, 1)
        self.assertTrue(any(s[3].get('reply_to_message_id') == 20 for s in self.sends))

    def test_quota_failure_keeps_response_pending_and_retries_not_idle(self):
        cid = self.engine.admit(1000, '2026-11-09T00:00:00+00:00', 'fixture', self.evidence())
        self.engine.tick()
        calls = []
        def fail(case, messages):
            calls.append(True)
            raise RuntimeError('fixture quota')
        self.engine.interpreter = fail
        self.book.receive(self.update('kezim3000', 'да', 20), 900)
        self.engine.tick()
        self.assertEqual(self.engine.case(cid)['status'], 'retry')
        self.assertEqual(len(self.book.pending()), 1)
        self.engine.tick()
        self.assertEqual(len(calls), 1)
        retry_at = self.engine.case(cid)['retry_at']
        self.engine.clock = lambda: retry_at + 1
        self.engine.interpreter = self.interpret
        self.engine.tick()
        self.assertEqual(self.engine.case(cid)['status'], 'waiting')

    def test_delivery_uncertainty_blocks_replay(self):
        cid = self.engine.admit(1000, '2026-11-09T00:00:00+00:00', 'fixture', self.evidence())
        self.engine.tick()
        self.book.receive(self.update('kezim3000', 'да', 20), 900)
        self.engine.tick()
        self.book.receive(self.update('kezim3000', '500', 21), 900)
        sender = self.engine.sender
        attempted = []
        def fail(chat, topic, text, **kwargs):
            if chat == -1002138996472:
                attempted.append(True)
                raise TimeoutError('fixture unknown send')
            return sender(chat, topic, text, **kwargs)
        self.engine.sender = fail
        self.engine.tick()
        self.assertEqual(self.engine.case(cid)['status'], 'blocked_delivery')
        self.engine.tick()
        self.assertEqual(len(attempted), 1)


    def test_raise_preserves_explicit_owner_buttons_without_execution(self):
        item = self.evidence()
        item['rows'] = []
        calls = []
        markup = {'inline_keyboard': [[{'text':'Да','callback_data':'fixture-only'}]]}
        self.engine.markup_provider = lambda case: markup
        self.engine.markup_binder = lambda case, receipt: calls.append(receipt)
        cid = self.engine.admit(1000, '2026-11-09T00:00:00+00:00', 'fixture', item)
        self.engine.tick()
        self.assertEqual(self.engine.case(cid)['status'], 'done')
        self.assertEqual(len(self.sends), 1)
        self.assertEqual(self.sends[0][3].get('reply_markup'), markup)
        self.assertEqual(len(calls), 1)


    def test_unclear_alternative_date_gets_only_targeted_clarification(self):
        cid = self.engine.admit(1000, '2026-11-09T00:00:00+00:00', 'fixture', self.evidence())
        self.engine.tick()
        self.engine.interpreter = lambda case, messages: {'outcome':'unclear','confirmed_date':None,
            'quantity':500,'clarification':'date','evidence_message_ids':[20]}
        self.book.receive(self.update('kezim3000','500 штук, но позже',20),900)
        self.engine.tick()
        self.assertEqual(self.engine.case(cid)['status'],'waiting')
        self.assertEqual(len(self.sends),3)
        self.assertEqual(self.sends[-1][3]['reply_to_message_id'],20)
        self.assertIn('какого числа',self.sends[-1][2])


    def test_ambiguous_plain_yes_asks_article_then_uses_same_employee_context(self):
        first = self.engine.admit(1000, '2026-11-09T00:00:00+00:00', 'fixture', self.evidence())
        other = self.evidence(); other['internal_article'] = 'TEST.2'; other['sku'] = '987654321'
        self.engine.admit(1001, '2026-11-09T00:00:00+00:00', 'fixture2', other)
        self.engine.tick()
        self.assertEqual(len(self.sends), 4)
        self.book.receive(self.update('kezim3000','да',20),900)
        self.engine.tick()
        self.assertEqual(len(self.sends), 5)
        self.assertIn('артикулу', self.sends[-1][2])
        self.book.receive(self.update('kezim3000','TEST.1',21,parent=104),900)
        self.engine.tick()
        self.assertEqual(self.engine.case(first)['responder'], 'kezim3000')
        self.assertEqual(len(self.sends), 6)
        self.assertIn('сколько штук', self.sends[-1][2])


    def test_contradictory_second_employee_prevents_final_production_notice(self):
        cid = self.engine.admit(1000, '2026-11-09T00:00:00+00:00', 'fixture', self.evidence())
        self.engine.tick()
        original = self.engine.interpreter
        def interpret(case, messages):
            if messages[-1]['text'] == 'нет':
                return {'outcome':'refused','confirmed_date':None,'quantity':None,
                        'clarification':None,'evidence_message_ids':[m['message_id'] for m in messages]}
            return original(case, messages)
        self.engine.interpreter = interpret
        self.book.receive(self.update('kezim3000','да',20),900)
        self.book.receive(self.update('lubov_artamonova1','нет',30),900)
        self.engine.tick()
        self.book.receive(self.update('kezim3000','500',21),900)
        self.engine.tick()
        self.assertEqual(self.engine.case(cid)['status'],'needs_review')
        self.assertFalse(any(s[0] == -1002138996472 for s in self.sends))


    def test_owner_message_uses_approved_fields_and_omits_completed_orders(self):
        item = self.evidence()
        item['rows'][0].update(assessment='completed', remaining_qty='0',
                              requested_qty_raw='50', delivered_qty_raw='50')
        cid = self.engine.admit(1000, '2026-11-09T00:00:00+00:00', 'fixture', item)
        self.engine.tick()
        self.assertEqual(self.engine.case(cid)['decision'],'RAISE')
        text = self.sends[0][2]
        for expected in ('Сигнал: Поднять цену', 'Товар: Изделие', 'Наш артикул: TEST.1',
                         'SKU WB: 123456789', 'Исходный сигнал:', 'Запас: 3 дня — до 12.11.2026.',
                         'Где проверял:', 'Заказ производству: товар не заказан.',
                         'Запрос производству: не отправлялся', 'Решение: ПОДНЯТЬ ЦЕНУ.',
                         'Повышение — после твоего подтверждения.'):
            self.assertIn(expected,text)
        for forbidden in ('50', 'старый', 'completed', 'UNKNOWN', 'Orgobot', 'строк МП', 'подтвердить отсутствие'):
            self.assertNotIn(forbidden,text)


if __name__=='__main__':unittest.main()

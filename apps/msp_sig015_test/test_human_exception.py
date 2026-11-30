"""Hermetic SIG015 owner-choice lifecycle; no production data or network."""
import copy,json,unittest
from apps.msp_sig015_test import test_live
from apps.msp_sig015_test import human_exception as human

class HumanExceptionTests(unittest.TestCase):
    def setUp(self):
        self.f=test_live.LiveTests();self.f.setUp()
        self.f.settings['human_exception_decisions']=True
        self.f.settings['human_exception_owner_id']=639699477
        original=self.f.f.mutate_response
        def other(tool,r):
            r=original(tool,r)
            if tool=='marketplaces_stock_get':r['cards'][0]['comment']='Новый товар, запуск продаж'
            return r
        self.f.f.mutate_response=other
        self.f.worker=self.f.make()
        self.messages={};self.api_calls=[]
        def api(method,args):
            self.api_calls.append((method,copy.deepcopy(args)))
            if method=='sendMessage':
                result=self.f.f.telegram(method,args)
                if 'reply_markup' in args:result['reply_markup']=json.loads(args['reply_markup'])
                self.messages[result['message_id']]=copy.deepcopy(result)
                return result
            if method=='editMessageReplyMarkup':
                self.messages[args['message_id']].pop('reply_markup',None)
                return copy.deepcopy(self.messages[args['message_id']])
            result=self.f.f.telegram(method,args)
            if 'reply_markup' in args:result['reply_markup']=json.loads(args['reply_markup'])
            self.messages[result['message_id']]=copy.deepcopy(result)
            return result
        self.f.worker.api=api
    def tearDown(self):self.f.tearDown()
    def decision(self):return dict(self.f.f.db.execute('SELECT * FROM sig015_exception_decisions').fetchone())
    def click(self,answer='n',**changes):
        row=self.decision()
        args=dict(data=human.PREFIX+row['token']+':'+answer,actor=639699477,name='Алексей Паршин',is_bot=False,
            chat=row['chat_id'],thread=row['thread_id'],message=row['message_id'],at=self.f.clock)
        args.update(changes)
        return human.accept(self.f.f.db,**args)
    def test_other_reason_sends_owner_question_and_waits_without_mutation_or_final(self):
        self.f.worker.cycle()
        self.assertEqual(self.f.removes,[])
        self.assertEqual(self.f.journal.rows,[])
        self.assertEqual(len(self.f.f.sent),1)
        card=self.f.f.sent[0]
        self.assertIn('Новый товар, запуск продаж',card['text'])
        self.assertIn('1С — 4 шт.; FBS — 0 шт.; FBO — 0 шт.',card['text'])
        buttons=json.loads(card['reply_markup'])['inline_keyboard']
        self.assertEqual([b['text'] for row in buttons for b in row],['Да — удалить из исключений','Нет — оставить в исключениях'])
        self.assertEqual(self.decision()['state'],'waiting')
        self.f.worker.cycle()
        self.assertEqual(len(self.f.f.sent),1)
        self.assertEqual(self.f.removes,[])

    def test_keep_consumes_once_and_records_human_reason_in_journal_and_comment(self):
        self.f.worker.cycle()
        for changes in (dict(actor=999),dict(chat=123),dict(thread=999),dict(message=999),dict(is_bot=True)):
            self.assertFalse(self.click(**changes))
        self.assertTrue(self.click())
        self.assertFalse(self.click('y'))
        self.f.worker.cycle()
        self.assertEqual(self.f.removes,[])
        self.assertTrue(self.decision()['buttons_hidden'])
        self.assertEqual(len(self.f.journal.rows),1)
        text=self.f.journal.rows[0]['action']
        self.assertIn('Новый товар, запуск продаж',text)
        self.assertIn('Алексей Паршин',text)
        self.assertIn('Оставить в исключениях',text)
        self.assertIn('Исключение сохранено',text)
        self.assertEqual(len(self.f.f.sent),3)
        self.assertIn(text,self.f.f.sent[-1]['text'])
        self.assertEqual(self.decision()['state'],'done')

    def test_yes_one_remove_then_real_fbs_no_false_fbo_sale_and_restart_no_replay(self):
        self.f.worker.cycle();self.assertTrue(self.click('y'))
        self.f.worker.cycle()
        self.assertEqual(len(self.f.removes),1)
        self.assertEqual(self.f.evidence()['actual']['fbs']['quantity'],3)
        self.assertIn('Решение принял человек',self.f.evidence()['final_action'])
        self.assertIn('появление FBS подтверждено',self.f.evidence()['final_action'])
        self.assertNotIn('FBO распродан',self.f.evidence()['final_action'])
        self.assertTrue(self.decision()['buttons_hidden'])
        self.f.worker=self.f.make();self.f.worker.cycle()
        self.assertEqual(len(self.f.removes),1)
        self.assertEqual(len(self.f.f.sent),3)

    def test_lost_remove_reply_never_replays_after_restart(self):
        self.f.worker.cycle();self.click('y');self.f.lose_reply=True
        self.f.worker.cycle();self.assertEqual(len(self.f.removes),1)
        self.f.worker=self.f.make();self.f.clock='2026-11-18T21:03:00Z'
        self.f.worker.cycle();self.assertEqual(len(self.f.removes),1)
        self.assertEqual(self.f.worker.load_operation(self.decision()['item_key'])['state'],'uncertain')

    def test_changed_exception_even_new_sale_reason_does_not_use_old_human_authorization(self):
        self.f.worker.cycle();self.click('y')
        old=self.f.f.mutate_response
        def changed(tool,r):
            r=old(tool,r)
            if tool=='marketplaces_stock_get':r['cards'][0]['comment']='распродажа ФБО'
            return r
        self.f.f.mutate_response=changed;self.f.worker.cycle()
        self.assertEqual(self.f.removes,[])
        self.assertIn('условия изменились',self.f.evidence()['final_action'])

    def test_five_unknown_other_warehouses_are_zero_in_card_not_mutation_before_choice(self):
        self.f.settings['stock_read_retry']=True
        original=self.f.worker.mcp
        def rpc(name,args):
            r=original(name,args)
            if name=='marketplaces_stock_get':
                r['live_checked_at']=self.f.clock
                r['warehouses'].append(dict(warehouse_id=17,name='КГТ',general=0,warehouse_type='sgt'))
                if args.get('warehouse_id')==17:r.update(live_stock=None,live_error='Нет остатка выбранного склада')
            if name=='stocks_1c':r['stock_actuality'][0]['updated_at']=self.f.clock
            return r
        self.f.worker.mcp=rpc
        for minute in (1,4,7,10):
            self.f.clock=f'2026-11-18T21:{minute:02d}:00Z';self.f.worker.cycle()
            self.assertEqual(self.f.f.sent,[]);self.assertEqual(self.f.removes,[])
        self.f.clock='2026-11-18T21:13:00Z';self.f.worker.cycle()
        self.assertEqual(self.decision()['state'],'waiting')
        self.assertIn('КГТ» — 0 шт. — принято после 5 проверок',self.decision()['question'])
        self.assertEqual(self.f.removes,[])
        self.click('y');self.f.worker.cycle()
        self.assertEqual(len(self.f.removes),1)

    def test_existing_completed_signal_gets_one_new_followup_not_replayed_old_outbox(self):
        self.f.settings['human_exception_decisions']=False;self.f.worker.cycle()
        frozen=[tuple(r) for r in self.f.f.db.execute('SELECT outbox_key,text,state FROM sig015_test_outbox ORDER BY outbox_key')]
        key=self.f.f.db.execute('SELECT item_key FROM sig015_test_items').fetchone()[0]
        obj=self.f.worker.load_operation(key)
        self.f.settings['human_exception_decisions']=True
        item=dict(self.f.f.db.execute('SELECT * FROM sig015_test_items').fetchone())
        self.f.worker.save(item,obj,'checked')
        self.f.f.db.execute("UPDATE sig015_test_items SET state='pending',projected=0");self.f.f.db.commit()
        self.f.worker.cycle();self.click('n');self.f.worker.cycle();self.f.worker.cycle()
        rows=[tuple(r) for r in self.f.f.db.execute('SELECT outbox_key,text,state FROM sig015_test_outbox ORDER BY outbox_key')]
        self.assertTrue(all(row in rows for row in frozen))
        self.assertEqual(len(rows),4)
        self.assertIn('Решение принял человек',self.f.f.sent[-1]['text'])
        self.assertEqual(len(self.f.f.sent),5)
        self.assertEqual(self.f.removes,[])

    def test_waiting_silence_and_restart_never_changes_stocks_or_reissues_card(self):
        self.f.worker.cycle()
        old=self.f.worker.api;self.f.worker=self.f.make();self.f.worker.api=old
        self.f.clock='2026-11-20T21:00:00Z';self.f.worker.cycle()
        self.assertEqual(self.f.removes,[]);self.assertEqual(len(self.f.f.sent),1)
        self.assertEqual(self.decision()['state'],'waiting')

    def test_failed_card_readback_is_uncertain_and_never_resent(self):
        old=self.f.worker.api
        def api(method,args):
            if method=='editMessageText':raise TimeoutError('fixture lost readback')
            return old(method,args)
        self.f.worker.api=api;self.f.worker.cycle();self.f.worker.cycle()
        self.assertEqual(self.decision()['state'],'uncertain')
        self.assertEqual(len(self.f.f.sent),1);self.assertEqual(self.f.removes,[])
        self.assertFalse(self.click('y'))

    def test_fbo_becoming_positive_before_yes_blocks_removal(self):
        self.f.worker.cycle();self.click('y');self.f.f.fbo=1;self.f.worker.cycle()
        self.assertEqual(self.f.removes,[])
        self.assertEqual(self.f.evidence()['accounted']['fbo']['quantity'],1)

    def test_fbs_not_appearing_runs_one_hour_control_without_repeat(self):
        self.f.worker.cycle();self.click('y');self.f.positive_after=False
        self.f.worker.cycle();self.assertEqual(len(self.f.removes),1)
        self.assertEqual(self.f.journal.rows,[])
        self.f.clock='2026-11-18T22:02:00Z';self.f.worker.cycle()
        self.assertEqual(len(self.f.removes),1)
        self.assertIn('FBS не появился за 1 час',self.f.evidence()['final_action'])
        self.assertEqual(self.f.evidence()['outcome_status'],'failed')

    def test_keep_with_external_exception_change_still_has_detailed_journal(self):
        self.f.worker.cycle();self.click('n');self.f.removed=True;self.f.positive_after=False
        self.f.worker.cycle()
        self.assertEqual(self.f.removes,[])
        self.assertEqual(self.f.evidence()['google_journal']['state'],'confirmed')
        self.assertEqual(len(self.f.journal.rows),1)
        self.assertNotIn('situation4',self.f.evidence()['facts'])
        self.assertIn('situation7',self.f.evidence()['facts'])

    def test_runtime_permits_only_keyboard_removal_addition(self):
        from apps.msp_sig015_test import runtime
        from unittest.mock import patch
        from types import SimpleNamespace
        with patch.object(runtime,'load',return_value=SimpleNamespace(api=lambda method,args:dict(method=method))):
            self.assertEqual(runtime.telegram_api(dict(telegram_module='fixture'),'editMessageReplyMarkup',{})['method'],'editMessageReplyMarkup')
        with self.assertRaises(ValueError):runtime.telegram_api({},'deleteMessage',{})

if __name__=='__main__':unittest.main()

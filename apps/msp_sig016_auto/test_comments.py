"""SIG-016 comments: no marketplace calls, no production I/O in tests."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing

HERE = Path(__file__).parent


def load():
    spec = importlib.util.spec_from_file_location('sig016_comments_test', HERE / 'comments.py')
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CommentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir='/home/hermes/.hermes/cache/scratch')
        self.addCleanup(self.tmp.cleanup)
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE sig016_auto_outbox(signal_id INTEGER PRIMARY KEY,state,text,message_id)')
        self.text = 'Сигнал: Нужно обнулить FBS для распродажи FBO.\nОбнулены остатки FBS:\n\nOzon\nЛазер-мастер\n• 123 (A.001) — Товар: было 9, стало 0 шт.'
        self.db.execute('INSERT INTO sig016_auto_outbox VALUES(1,?,?,1048)', ('sent', self.text))
        self.db.commit()
        self.archive = Path(self.tmp.name) / 'archive.sqlite3'
        with closing(sqlite3.connect(self.archive)) as c, c:
            c.execute('CREATE TABLE discussion(message_id INTEGER PRIMARY KEY,channel_post_id,automatic,author_json,text)')
        self.signal = dict(id=1,chat_id='-1003375632914',message_id=2904,text='Исходный SIG-016')
        self.calls, self.events = [], []

    def parent(self, mid=3292, post=2904, automatic=1, channel=-1003375632914):
        with closing(sqlite3.connect(self.archive)) as c, c:
            c.execute('INSERT INTO discussion VALUES(?,?,?,?,?)',
                      (mid,post,automatic,json.dumps(dict(sender_chat_id=channel)),self.signal['text']))

    def api(self, method, args):
        self.calls.append((method,args))
        if method == 'sendMessage':
            parent = json.loads(args['reply_parameters'])['message_id']
            return dict(message_id=3333,chat=dict(id=-1003493121508),text=args['text'],
                        reply_to_message=dict(message_id=parent),date=1794901200,**{'from':dict(id=777, is_bot=True)})
        if method == 'editMessageText':
            raise RuntimeError('Telegram 400: Bad Request: message is not modified')
        raise AssertionError(method)

    def box(self, api=None):
        m = load()
        return m.CommentOutbox(self.db,self.archive,api or self.api,
                               lambda key,phase,payload: 'scratch-receipt',
                               lambda *args,**kw:self.events.append((args,kw)))

    def row(self):
        return self.db.execute('SELECT * FROM sig016_auto_comments WHERE signal_id=1').fetchone()

    def test_exact_reply_same_text_and_both_calls(self):
        self.parent(); self.box().deliver(self.signal)
        self.assertEqual(self.row()['state'],'sent')
        self.assertEqual(self.row()['message_id'],3333)
        self.assertEqual(self.calls[0][0],'sendMessage')
        args=self.calls[0][1]
        self.assertEqual(args['chat_id'],-1003493121508)
        self.assertEqual(args['text'],self.text)
        self.assertEqual(json.loads(args['reply_parameters']),dict(message_id=3292,allow_sending_without_reply=False))
        self.assertEqual(self.calls[1][0],'editMessageText')
        self.assertEqual(len(self.events),1)
        self.assertTrue(self.events[0][1]['payload']['readback_verified'])

    def test_restart_does_not_resend_comment_or_remote(self):
        self.parent(); self.box().deliver(self.signal); self.box().deliver(self.signal)
        self.assertEqual(sum(n=='sendMessage' for n,p in self.calls),1)
        self.assertEqual(self.db.execute('SELECT message_id FROM sig016_auto_outbox').fetchone()[0],1048)

    def test_missing_parent_waits_then_sends_once(self):
        self.box().deliver(self.signal)
        self.assertEqual(self.row()['state'],'waiting_parent'); self.assertFalse(self.calls)
        self.parent(); self.box().deliver(self.signal)
        self.assertEqual(self.row()['state'],'sent')

    def test_ambiguous_foreign_or_nonautomatic_parent_never_guesses(self):
        self.parent(3292); self.parent(3293)
        self.box().deliver(self.signal)
        self.assertEqual(self.row()['state'],'waiting_parent'); self.assertFalse(self.calls)
        with closing(sqlite3.connect(self.archive)) as c, c:c.execute('DELETE FROM discussion')
        self.parent(3294,automatic=0); self.parent(3295,channel=-999)
        self.box().deliver(self.signal); self.assertFalse(self.calls)

    def test_timeout_no_retry_and_sending_precedes_network(self):
        self.parent()
        def api(n,p):
            self.assertEqual(self.row()['state'],'sending')
            self.calls.append((n,p)); raise TimeoutError()
        self.box(api).deliver(self.signal); self.box().deliver(self.signal)
        self.assertEqual(self.row()['state'],'uncertain'); self.assertEqual(len(self.calls),1)

    def test_wrong_reply_receipt_never_sent(self):
        self.parent()
        def api(n,p):
            result=self.api(n,p); result['reply_to_message']['message_id']=999
            return result
        self.box(api).deliver(self.signal)
        self.assertEqual(self.row()['state'],'uncertain'); self.assertFalse(self.events)

    def test_readback_failure_retains_mid_and_no_resend(self):
        self.parent()
        def api(n,p):
            if n=='editMessageText':raise RuntimeError('not found')
            return self.api(n,p)
        self.box(api).deliver(self.signal); self.box().deliver(self.signal)
        self.assertEqual(self.row()['state'],'uncertain'); self.assertEqual(self.row()['message_id'],3333)
        self.assertEqual(sum(n=='sendMessage' for n,p in self.calls),1)

    def test_sending_crash_recovers_as_uncertain(self):
        self.parent(); box=self.box(); box.deliver(self.signal)
        self.db.execute("UPDATE sig016_auto_comments SET state='sending'");self.db.commit()
        box=self.box(); box.recover(); box.deliver(self.signal)
        self.assertEqual(self.row()['state'],'uncertain')
        self.assertEqual(sum(n=='sendMessage' for n,p in self.calls),1)

    def test_no_result_or_wrong_source_no_send(self):
        box=self.box(); self.parent()
        self.db.execute('DELETE FROM sig016_auto_outbox'); self.db.commit()
        box.deliver(self.signal); self.assertIsNone(self.row()); self.assertFalse(self.calls)
        self.signal['chat_id']='-999'
        with self.assertRaises(ValueError):box.deliver(self.signal)

    def test_ten_independent_notices_no_owner_resend_or_eleventh_comment(self):
        self.parent(); box=self.box(); text=''
        for n in range(1,11):
            text=f'Попытка {n}/10; обнулены SKU 111, 222; не подтверждён SKU 333 (A.003)'
            box.deliver_notice(self.signal,f'cycle1/{n}',text)
        self.assertEqual(sum(n=='sendMessage' for n,p in self.calls),10)
        self.assertEqual(self.db.execute('SELECT count(*) FROM sig016_auto_notices WHERE state=\'sent\'').fetchone()[0],10)
        box=self.box(); box.recover(); box.flush_notices(self.signal)
        box.deliver_notice(self.signal,'cycle1/10',text)
        self.assertEqual(sum(n=='sendMessage' for n,p in self.calls),10)
        self.assertIsNone(self.row())
        self.assertEqual(self.db.execute('SELECT message_id FROM sig016_auto_outbox').fetchone()[0],1048)
        self.assertEqual(len({event[1]['key'] for event in self.events}),10)

    def test_notice_waiting_parent_flushes_saved_text_without_owner_result(self):
        self.db.execute('DELETE FROM sig016_auto_outbox'); self.db.commit()
        box=self.box(); box.deliver_notice(self.signal,'cycle/1','Первая неизменная попытка')
        self.assertFalse(self.calls)
        self.parent(); box=self.box(); box.flush_notices(self.signal)
        self.assertEqual(self.calls[0][1]['text'],'Первая неизменная попытка')
        self.assertEqual(sum(n=='sendMessage' for n,p in self.calls),1)

    def test_notice_timeout_does_not_retry_or_block_different_notice(self):
        self.parent()
        def fail(method,args):
            self.calls.append((method,args)); raise TimeoutError()
        self.box(fail).deliver_notice(self.signal,'cycle/1','Первый')
        box=self.box(); box.recover(); box.flush_notices(self.signal)
        self.assertEqual(len(self.calls),1)
        box.deliver_notice(self.signal,'cycle/2','Второй')
        self.assertEqual(sum(n=='sendMessage' for n,p in self.calls),2)
        self.assertEqual(self.db.execute('SELECT state FROM sig016_auto_notices WHERE notice_key=?',('cycle/1',)).fetchone()[0],'uncertain')

    def test_notice_immutable_and_source_scoped(self):
        box=self.box(); box.deliver_notice(self.signal,'cycle/1','Первый')
        with self.assertRaises(ValueError):box.deliver_notice(self.signal,'cycle/1','Изменённый')
        other=dict(self.signal,id=2)
        with self.assertRaises(ValueError):box.deliver_notice(other,'cycle/1','Первый')
        other=dict(self.signal,chat_id='-999')
        with self.assertRaises(ValueError):box.deliver_notice(other,'cycle/2','Другой')
        self.assertFalse(self.calls)

    def test_notice_wrong_reply_and_readback_failure_never_resend(self):
        self.parent()
        def api(n,p):
            if n=='editMessageText':raise RuntimeError('not found')
            return self.api(n,p)
        self.box(api).deliver_notice(self.signal,'cycle/1','Текст')
        self.box().flush_notices(self.signal)
        row=self.db.execute('SELECT * FROM sig016_auto_notices').fetchone()
        self.assertEqual(row['state'],'uncertain'); self.assertEqual(row['message_id'],3333)
        self.assertEqual(sum(n=='sendMessage' for n,p in self.calls),1)

    def test_notice_sending_crash_never_replays(self):
        box=self.box(); box.deliver_notice(self.signal,'cycle/1','Текст')
        self.db.execute("UPDATE sig016_auto_notices SET state='sending'"); self.db.commit()
        self.parent(); box=self.box(); box.recover(); box.flush_notices(self.signal)
        self.assertFalse(self.calls)
        self.assertEqual(self.db.execute('SELECT state FROM sig016_auto_notices').fetchone()[0],'uncertain')

    def test_failed_stock_report_never_changes_to_success(self):
        self.parent()
        self.db.execute('UPDATE sig016_auto_outbox SET text=?',('Обнуление не подтверждено',));self.db.commit()
        self.box().deliver(self.signal)
        self.assertEqual(self.calls[0][1]['text'],'Обнуление не подтверждено')

    def test_failed_processing_has_dated_comment_even_if_owner_send_uncertain(self):
        from unittest.mock import patch
        self.parent()
        text='Сигнал: Нужно обнулить FBS для распродажи FBO.\n\nНе удалось подключиться к MCP QRsite: отказ авторизации подтвердился после 5 проверок.'
        self.db.execute('UPDATE sig016_auto_outbox SET state=\'uncertain\',text=?',(text,))
        self.db.execute('CREATE TABLE sig016_auto_jobs(signal_id,state,payload)')
        self.db.execute('INSERT INTO sig016_auto_jobs VALUES(1,\'failed\',?)',(json.dumps({'authorization_denied':True}),))
        self.db.execute('CREATE TABLE sig016_retry_rounds(cycle_key,attempt,completed_at)')
        self.db.execute('CREATE TABLE sig016_retry_cycles(signal_id,cycle_key)')
        self.db.execute("INSERT INTO sig016_retry_cycles VALUES(1,'cycle1')")
        self.db.execute("INSERT INTO sig016_retry_rounds VALUES('cycle1',1,'2026-11-30T08:30:00+00:00')")
        self.db.commit();m=load()
        b=m.CommentOutbox(self.db,self.archive,self.api,lambda *a:'receipt',lambda **kw:self.events.append(kw))
        with patch.object(m,'now',return_value='2026-11-30T09:00:00+00:00'):
            b.deliver(self.signal)
        expected=text+'\nВремя обработки: 30.11.2026 11:30 МСК.'
        self.assertEqual(self.row()['text'],expected)
        self.assertEqual(self.db.execute('SELECT text FROM sig016_auto_outbox').fetchone()[0],text)
        self.assertFalse(self.events[0]['payload']['owner_result_same_text'])
        self.assertTrue(self.events[0]['payload']['owner_result_body_preserved'])
        self.assertEqual(self.row()['state'],'sent')
        b.deliver(self.signal);self.assertEqual(sum(n=='sendMessage' for n,p in self.calls),1)

    def test_failure_comment_time_freezes_while_waiting_for_exact_parent(self):
        from unittest.mock import patch
        self.db.execute('CREATE TABLE sig016_auto_jobs(signal_id,state,payload)')
        self.db.execute("INSERT INTO sig016_auto_jobs VALUES(1,'failed','{}')");self.db.commit()
        m=load();b=m.CommentOutbox(self.db,self.archive,self.api,lambda *a:'receipt',lambda **kw:None)
        with patch.object(m,'now',return_value='2026-11-30T08:30:00+00:00'):b.deliver(self.signal)
        frozen=self.row()['text'];self.assertIn('Время комментария: 30.11.2026 11:30 МСК.',frozen)
        self.parent()
        with patch.object(m,'now',return_value='2026-12-01T09:00:00+00:00'):b.deliver(self.signal)
        self.assertEqual(self.row()['text'],frozen);self.assertEqual(self.row()['state'],'sent')

    def test_old_comment_is_never_reformatted_after_failure_rule(self):
        self.parent();self.box().deliver(self.signal);old=self.row()['text']
        self.db.execute('CREATE TABLE sig016_auto_jobs(signal_id,state,payload)')
        self.db.execute("INSERT INTO sig016_auto_jobs VALUES(1,'failed','{}')");self.db.commit()
        self.box().deliver(self.signal)
        self.assertEqual(self.row()['text'],old);self.assertEqual(sum(n=='sendMessage' for n,p in self.calls),1)

    def test_success_with_failed_authorization_enrichment_also_dates_comment(self):
        self.parent();self.db.execute('CREATE TABLE sig016_auto_jobs(signal_id,state,payload)')
        self.db.execute('INSERT INTO sig016_auto_jobs VALUES(1,\'confirmed\',?)',(json.dumps({'authorization_denied':True}),));self.db.commit()
        self.box().deliver(self.signal)
        self.assertIn('Время комментария:',self.row()['text'])


if __name__=='__main__':unittest.main()

"""Integration of the real retry planner and real durable comment outbox, offline."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import unittest
from datetime import timedelta
import test_retry
import test_comments


class RetryCommentIntegration(unittest.TestCase):
    def test_three_items_two_success_ten_failures_real_outbox(self):
        scenario=test_retry.Retry(methodName='runTest')
        scenario.setUp(); self.addCleanup(scenario.doCleanups)
        scenario.setup_retry(('ABC-1','B','C')); scenario.bad={'C'}
        scenario.db.execute("ALTER TABLE signals ADD COLUMN chat_id TEXT DEFAULT '-1003375632914'")
        scenario.db.commit()
        signal=scenario.db.execute('SELECT * FROM signals').fetchone()
        archive=Path(scenario.tmp.name)/'discussion.sqlite3'
        with closing(sqlite3.connect(archive)) as c, c:
            c.execute('CREATE TABLE discussion(message_id,channel_post_id,automatic,author_json,text)')
            c.execute('INSERT INTO discussion VALUES(101,1,1,?,?)',
                      (json.dumps({'sender_chat_id':-1003375632914}),signal['text']))
        api_calls=[]; events=[]
        def api(method,args):
            api_calls.append((method,dict(args)))
            if method=='sendMessage':
                return {'message_id':1000+len(api_calls),'chat':{'id':-1003493121508},
                        'reply_to_message':{'message_id':101},'text':args['text'],
                        'from':{'id':777,'is_bot':True}}
            if method=='editMessageText':raise RuntimeError('Bad Request: message is not modified')
            raise AssertionError(method)
        worker=scenario.worker()
        module=test_comments.load()
        scenario.comments=module.CommentOutbox(scenario.db,archive,api,worker.receipt,
                                               lambda **kw:events.append(kw))
        rows=[]
        for n in range(10):
            scenario.worker().cycle()
            rows=scenario.db.execute('SELECT * FROM sig016_auto_notices WHERE state=\'sent\' ORDER BY rowid').fetchall()
            self.assertEqual(len(rows),n+1)
            self.assertEqual(len(scenario.sent),int(n==9))
            scenario.now+=timedelta(seconds=300)
        first=rows[0]['text']; final=rows[-1]['text']; title=final.splitlines()[0]
        for token in ('123 (ABC-1)','246 (B)','369 (C)','Успешно:','Не подтверждено:'):
            self.assertIn(token,first); self.assertIn(token,final)
        self.assertIn('369 (C)',title)
        self.assertNotIn('123 (ABC-1)',title); self.assertNotIn('246 (B)',title)
        self.assertEqual(scenario.sent,[final])
        self.assertEqual(sum(n.endswith('fbs_zero') for n,p in scenario.calls),2)
        self.assertEqual(len(events),10)
        self.assertEqual(scenario.db.execute('SELECT count(*) FROM sig016_auto_comments').fetchone()[0],0)
        self.assertTrue(events[-1]['payload']['owner_result_same_text'])
        call_count=len(scenario.calls)
        for _ in range(3):scenario.worker().cycle()
        self.assertEqual(len(scenario.calls),call_count)
        self.assertEqual(sum(n=='sendMessage' for n,p in api_calls),10)
        self.assertEqual(scenario.sent,[final])


if __name__=='__main__':unittest.main()

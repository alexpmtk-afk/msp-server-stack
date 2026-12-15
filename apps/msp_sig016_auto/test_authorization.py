"""Authorization failures: five durable readonly checks, one compact final."""
import json,unittest
from typing import Any
from . import test_retry as fixtures

class AuthorizationTests(unittest.TestCase):
 def setUp(self):
  self.f: Any=fixtures.Retry();self.f.setUp();self.f.setup_retry();self.probes=[]
 def tearDown(self):
  self.f.db.close();self.f.cat.close();self.f.tmp.cleanup()
 def worker(self):
  def denied(name,params):
   self.f.calls.append((name,params));return {'success':False,'error':'QRsite HTTP 401'}
  w=self.f.worker(rpc=denied)
  def probe():
   self.probes.append('initialize');return {'success':False,'error':'QRsite HTTP 401'}
  w.authorization_probe=probe
  return w
 def test_five_checks_one_compact_final_no_sku_or_intermediate_notifications(self):
  self.worker().cycle()
  self.assertEqual(len(self.f.calls)+len(self.probes),5)
  self.assertEqual(len(self.f.sent),1);self.assertFalse(self.f.comments.notices)
  expected='Сигнал: Нужно обнулить FBS для распродажи FBO.\n\nНе удалось подключиться к MCP QRsite: отказ авторизации подтвердился после 5 проверок.'
  self.assertEqual(self.f.sent,[expected]);self.assertEqual(self.f.comments.finals,[1])
  count=len(self.f.calls)+len(self.probes)
  self.worker().cycle();self.assertEqual(len(self.f.calls)+len(self.probes),count)
  rows=self.f.db.execute('SELECT * FROM sig016_authorization_checks ORDER BY attempt').fetchall()
  self.assertEqual(len(rows),5);self.assertTrue(all(r['completed_at'] and r['http_status']==401 for r in rows))
 def test_partial_success_is_preserved_when_next_item_loses_authorization(self):
  self.f.setup_retry(('ABC-1','B','C'))
  def rpc(n,p):
   if p.get('offer_id')=='B':
    self.f.calls.append((n,p));return {'success':False,'error':'QRsite HTTP 403'}
   return self.f.rpc(n,p)
  w=self.worker();w.mcp=rpc;w.cycle()
  rows=self.f.db.execute('SELECT * FROM sig016_auto_jobs ORDER BY article').fetchall()
  self.assertEqual(rows[0]['state'],'confirmed');self.assertEqual(rows[2]['state'],'held')
  self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.f.calls),1)
  self.assertNotIn('ABC-1',self.f.sent[0]);self.assertEqual(len(self.probes),4)
 def test_recovered_access_continues_read_and_does_not_send_authorization_final(self):
  w=self.worker();denials=[True]
  def rpc(n,p):
   if denials:
    denials.pop();self.f.calls.append((n,p));return {'success':False,'error':'QRsite HTTP 401'}
   return self.f.rpc(n,p)
  w.mcp=rpc;w.authorization_probe=lambda:{'success':True,'data':{'protocolVersion':'2025-06-18'}}
  w.cycle();self.assertEqual(self.f.state(),'confirmed');self.assertNotIn('отказ авторизации',self.f.sent[0])
  self.assertEqual(sum(n.endswith('fbs_zero') for n,p in self.f.calls),1)
 def test_authorization_recovery_after_possible_write_never_repeats_write(self):
  w=self.worker();writes=[]
  def rpc(n,p):
   if n.endswith('fbs_zero'):
    self.f.calls.append((n,p));writes.append(p);return {'success':False,'error':'QRsite HTTP 401'}
   return self.f.rpc(n,p)
  w.mcp=rpc;w.authorization_probe=lambda:{'success':True,'data':{}}
  w.cycle();self.assertEqual(len(writes),1);self.assertEqual(self.f.state(),'retry_wait')
  self.f.now+=fixtures.timedelta(seconds=300);w.cycle();self.assertEqual(len(writes),1)
 def test_no_premature_report_before_fifth_check(self):
  w=self.worker();observed=[]
  def probe():
   observed.append(len(self.f.sent));return {'success':False,'error':'QRsite HTTP 401'}
  w.authorization_probe=probe;w.cycle();self.assertEqual(observed,[0,0,0,0])
 def test_crash_at_readonly_probe_keeps_counter_and_resumes_without_write(self):
  class Crash(BaseException):pass
  w=self.worker()
  w.authorization_probe=lambda:(_ for _ in ()).throw(Crash())
  with self.assertRaises(Crash):w.cycle()
  self.assertFalse(self.f.sent)
  self.assertEqual(self.f.db.execute('SELECT COUNT(*) FROM sig016_authorization_checks').fetchone()[0],2)
  self.worker().cycle()
  self.assertEqual(self.f.db.execute('SELECT COUNT(*) FROM sig016_authorization_checks').fetchone()[0],5)
  self.assertFalse(any(n.endswith('fbs_zero') for n,p in self.f.calls));self.assertEqual(len(self.f.sent),1)
 def test_failed_owner_delivery_is_never_repeated(self):
  w=self.worker()
  def send(t):self.f.sent.append(t);raise TimeoutError('telegram')
  w.send=send;w.cycle();self.worker().cycle()
  self.assertEqual(len(self.f.sent),1)
  self.assertEqual(self.f.db.execute('SELECT state FROM sig016_auto_outbox').fetchone()[0],'uncertain')
 def test_intervening_transport_failure_does_not_skip_five_checks(self):
  w=self.worker();values=iter([{'success':False,'error':'QRsite HTTP 503'},None,{'success':False,'error':'QRsite HTTP 403'},{'success':False,'error':'QRsite HTTP 401'}])
  def probe():
   v=next(values);self.probes.append(1)
   if v is None:raise TimeoutError('secret detail')
   return v
  w.authorization_probe=probe;w.cycle()
  self.assertEqual(len(self.probes),4);self.assertIn('отказ авторизации подтвердился после 5 проверок',self.f.sent[0])
 def test_real_comment_outbox_gets_one_short_final_after_all_five_checks(self):
  import sqlite3
  from contextlib import closing
  from pathlib import Path
  from . import test_comments
  self.f.db.execute("ALTER TABLE signals ADD COLUMN chat_id TEXT DEFAULT '-1003375632914'");self.f.db.commit()
  source=self.f.db.execute('SELECT * FROM signals').fetchone();archive=Path(self.f.tmp.name)/'archive.sqlite3'
  with closing(sqlite3.connect(archive)) as d,d:
   d.execute('CREATE TABLE discussion(message_id,channel_post_id,automatic,author_json,text)')
   d.execute('INSERT INTO discussion VALUES(101,1,1,?,?)',(json.dumps({'sender_chat_id':-1003375632914}),source['text']))
  w=self.worker();messages=[]
  def api(method,args):
   if method=='editMessageText':raise RuntimeError('Bad Request: message is not modified')
   self.assertEqual(method,'sendMessage');self.assertEqual(len(self.probes),4);messages.append(args['text'])
   return dict(message_id=200,chat={'id':-1003493121508},reply_to_message={'message_id':101},text=args['text'],**{'from':{'id':777,'is_bot':True}})
  c=test_comments.load().CommentOutbox(self.f.db,archive,api,w.receipt,lambda **kw:None)
  w.comments=c;w.cycle();w.cycle()
  self.assertEqual(messages,[self.f.sent[0]+'\nВремя обработки: 18.11.2026 03:00 МСК.']);self.assertEqual(len(messages),1)
  self.assertEqual(self.f.db.execute('SELECT COUNT(*) FROM sig016_auto_notices').fetchone()[0],0)
 def test_authorization_failure_in_fbo_enrichment_uses_same_five_checks_and_short_final(self):
  w=self.worker()
  def rpc(n,p):
   if n.endswith('fbo_get'):
    self.f.calls.append((n,p));return {'success':False,'error':'QRsite HTTP 401'}
   return self.f.rpc(n,p)
  w.mcp=rpc;w.cycle()
  self.assertEqual(self.f.state(),'confirmed');self.assertEqual(len(self.probes),4)
  self.assertEqual(len(self.f.sent),1);self.assertIn('отказ авторизации',self.f.sent[0]);self.assertNotIn('123',self.f.sent[0])

if __name__=='__main__':unittest.main()

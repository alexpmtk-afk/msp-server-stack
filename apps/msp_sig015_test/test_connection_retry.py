"""Signal-wide MCP failure handling, injected clock/transport; no network."""
import json,unittest
from . import test_live as fixtures

class ConnectionRetryTests(unittest.TestCase):
 def setUp(self):
  self.f=fixtures.LiveTests();self.f.setUp();self.f.settings.update(mcp_failure_retry=True,stock_read_retry=True)
  self.calls=[]
  def unavailable(tool,args):self.calls.append((tool,dict(args)));raise PermissionError('MCP access denied HTTP401')
  self.f.worker.mcp=unavailable
 def tearDown(self):self.f.tearDown()
 def tick(self,minute):
  self.f.clock='2026-11-18T21:'+str(minute).zfill(2)+':00Z';self.f.worker.clock=lambda:self.f.clock;self.f.worker.cycle()
 def test_five_checks_120_seconds_apart_one_short_report_and_exact_comment(self):
  self.tick(1);self.assertEqual(len(self.calls),1);self.assertFalse(self.f.f.sent)
  self.tick(2);self.assertEqual(len(self.calls),1)
  for minute in (3,5,7):self.tick(minute);self.assertFalse(self.f.f.sent)
  self.tick(9);self.assertEqual(len(self.calls),5);self.assertEqual(len(self.f.f.sent),2)
  text=self.f.f.sent[0]['text'];self.assertTrue(text.startswith('Сигнал: Карточки с обнуленными остатками\n\n'))
  self.assertIn('отказ авторизации',text);self.assertNotIn('123',text);self.assertNotIn('1С',text);self.assertLess(len(text),300)
  self.assertEqual(text,self.f.f.sent[1]['text']);self.assertIn('00:09 МСК',text)
  self.assertFalse(self.f.journal.rows);self.assertFalse(self.f.removes)
  self.tick(11);self.assertEqual(len(self.calls),5);self.assertEqual(len(self.f.f.sent),2)
 def test_all_results_and_human_choice_cards_have_signal_heading(self):
  self.f.worker.mcp=self.f.rpc;self.f.f.q=2;self.tick(1)
  self.assertTrue(all(x['text'].startswith('Сигнал: Карточки с обнуленными остатками') for x in self.f.f.sent))
 def test_recovery_before_fifth_check_continues_without_failure_notice(self):
  self.tick(1);original=self.f.worker.mcp
  self.f.worker=self.f.make();self.f.worker.mcp=self.f.rpc
  self.tick(2);self.assertFalse(self.f.f.sent)
  self.tick(3);self.assertTrue(self.f.f.sent)
  self.assertNotIn('Не удалось связаться',self.f.f.sent[0]['text'])
  row=self.f.f.db.execute('SELECT * FROM sig015_mcp_gate').fetchone()
  self.assertEqual(row['attempt'],2);self.assertEqual(row['state'],'ready')
 def test_restart_does_not_reset_attempts_or_pause(self):
  self.tick(1);self.tick(3);transport=self.f.worker.mcp
  self.f.worker=self.f.make();self.f.worker.mcp=transport
  self.tick(4);self.assertEqual(len(self.calls),2)
  for minute in (5,7,9):self.tick(minute)
  self.assertEqual(len(self.calls),5)
  self.assertEqual(self.f.f.db.execute('SELECT COUNT(*) FROM sig015_mcp_gate_history').fetchone()[0],5)
 def test_all_transport_refusals_repeat_but_are_not_called_authorization(self):
  def unavailable(tool,args):self.calls.append(tool);raise TimeoutError('Do not disclose raw private message')
  self.f.worker.mcp=unavailable
  for minute in (1,3,5,7,9):self.tick(minute)
  text=self.f.f.sent[0]['text'];self.assertEqual(len(self.calls),5)
  self.assertIn('истекло время ожидания',text);self.assertNotIn('авторизации',text);self.assertNotIn('private',text)
 def test_one_failed_connection_does_not_create_per_sku_attempts(self):
  self.f.f.db.execute("UPDATE signals SET text=text||'\noz_laser_456_Другой товар'");self.f.f.db.commit()
  for minute in (1,3,5,7,9):self.tick(minute)
  self.assertEqual(len(self.calls),5);self.assertEqual(len(self.f.f.sent),2)
  rows=self.f.f.db.execute('SELECT * FROM sig015_test_items').fetchall()
  self.assertEqual(len(rows),2);self.assertTrue(all(x['state']=='done' and x['projected'] for x in rows))
  self.assertNotIn('456',self.f.f.sent[0]['text'])
 def test_unknown_owner_send_does_not_prevent_comment_or_repeat_send(self):
  original=self.f.worker.api
  def api(method,args):
   if method=='sendMessage' and args['chat_id']==-1002485321031:raise TimeoutError('unknown delivery')
   return original(method,args)
  self.f.worker.api=api
  for minute in (1,3,5,7,9,11):self.tick(minute)
  self.assertEqual(len(self.f.f.sent),1)
  self.assertEqual(self.f.f.sent[0]['chat_id'],-1003493121508)
  self.assertEqual(self.f.f.db.execute("SELECT state FROM sig015_test_outbox WHERE destination='owner'").fetchone()[0],'uncertain')
 def test_unknown_remove_is_not_replayed_by_connection_checks(self):
  self.f.worker.mcp=self.f.rpc;self.f.lose_reply=True
  self.tick(1);self.assertEqual(len(self.f.removes),1)
  for minute in (3,5,7,9):self.tick(minute)
  self.assertEqual(len(self.f.removes),1)
  row=self.f.f.db.execute('SELECT payload_json FROM sig015_live_operations').fetchone()
  self.assertIn('request_key',json.loads(row[0]))
 def test_safe_http_status_is_preserved_for_any_rejection_not_raw_output(self):
  import subprocess
  from . import runtime
  def fail(*a,**k):return subprocess.CompletedProcess(a,1,stdout='{"success":false,"error":"QRsite HTTP 503"}',stderr='private secret')
  with self.assertRaises(RuntimeError) as caught:runtime.real_mcp('stocks_1c',{},run=fail)
  self.assertIn('HTTP503',str(caught.exception));self.assertNotIn('private',str(caught.exception))

if __name__=='__main__':unittest.main()

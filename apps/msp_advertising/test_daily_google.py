import copy, importlib.util, tempfile, unittest
from pathlib import Path
from test_integrations import load_io, cell

ROOT=Path(__file__).parent

def load_adapter():
 p=ROOT/'daily_google.py'
 if not p.exists():return None
 spec=importlib.util.spec_from_file_location('daily_google_tested',p)
 assert spec is not None and spec.loader is not None
 m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m

def grid(month=46327):
 h=['юр.лицо','ID РК','статус','контроль статуса','потратили (импорт)','заработали (импорт)','ДРР']
 top=[cell(x) for x in h]+[{} for _ in range(12)]
 top[18]=cell(month);top[18]['dataValidation']={'condition':{'type':'ONE_OF_RANGE','values':[{'userEnteredValue':"='Общие данные'!$S$2:$S$3"}]}}
 row=[cell(x) for x in ['LM',21,'активна','активна',4000,16000,.25]]+[{} for _ in range(12)]
 row[18]=cell(46357);third=[{} for _ in range(19)];third[18]=cell(46327)
 tt=[{} for _ in range(19)]
 for j,label in {1:'ID кампании',3:'ноя-26 Затраты, ₽.',4:'ноя-26 Заказов на сумму, ₽.',6:month,8:'ID кампании',12:'ноя-26 Затраты, ₽.',13:'ноя-26 Заказов на сумму, ₽.'}.items():tt[j]=cell(label)
 return {'spreadsheetId':'1vDdSF-2x1O-qSmOhgyPP6mv-og29sxLDHJbsco5uJ-g','sheets':[{'properties':{'sheetId':1533871927,'title':'Общие данные'},'data':[{'rowData':[{'values':top},{'values':row},{'values':third}]}]},{'properties':{'sheetId':2008568058,'title':'ТТ_Импорт'},'data':[{'rowData':[{'values':tt},{'values':[{} for _ in range(7)]}]}]}]}

class Fake:
 def __init__(self,data):self.data=data;self.writes=[]
 def __call__(self,url,headers,body=None):
  if '/drive/' in url:return {'id':'1vDdSF-2x1O-qSmOhgyPP6mv-og29sxLDHJbsco5uJ-g','capabilities':{'canEdit':True}}
  if body is not None:
   self.writes.append(body)
   update=body['requests'][0]['updateCells'];v=update['rows'][0]['values'][0]['userEnteredValue']
   if update['range']['startColumnIndex']==18:
    value=v['numberValue'];self.data['sheets'][0]['data'][0]['rowData'][0]['values'][18]=cell(value)
    t=self.data['sheets'][1]['data'][0]['rowData'][0]['values'];t[6]=cell(value)
    for j in (3,4,12,13):
     text=t[j]['effectiveValue']['stringValue'];t[j]=cell(text.replace('ноя-26','дек-26') if value==46357 else text)
   return {'replies':[{}]}
  return copy.deepcopy(self.data)

class PeriodTests(unittest.TestCase):
 def test_resume_write_restores_exact_original_active_mode_without_touching_import(self):
  m=load_adapter();io=load_io();assert m is not None and io is not None
  self.assertTrue(hasattr(m.PeriodGoogle,'apply_resume'),'period guarded resume status writer missing')
  data=grid();data['sheets'][0]['data'][0]['rowData'][1]['values'][2]=cell('отключена временно')
  fake=Fake(data);g=m.PeriodGoogle(io.Google({'LM':2},request=fake,headers={},writer_headers=lambda:{}),io,sleep=lambda _:None)
  g.expected=(2026,11);g.data=data
  before=g.snapshot(21);g.apply_resume(21,before,'активна, без ФБО')
  update=fake.writes[0]['requests'][0]['updateCells']
  self.assertEqual(update['range'],{'sheetId':1533871927,'startRowIndex':1,'endRowIndex':2,'startColumnIndex':2,'endColumnIndex':3})
  self.assertEqual(update['rows'],[{'values':[{'userEnteredValue':{'stringValue':'активна, без ФБО'}}]}])
  self.assertEqual(data['sheets'][0]['data'][0]['rowData'][1]['values'][3],cell('активна'))
  with self.assertRaises(ValueError):g.apply_resume(21,before,'отключена')

 def test_archive_failure_does_not_unverify_confirmed_s1_change(self):
  import sqlite3
  m=load_adapter();io=load_io();assert m is not None and io is not None
  fake=Fake(grid())
  def failure(*args):raise OSError('fixture archive storage unavailable')
  g=m.PeriodGoogle(io.Google({'LM':2},request=fake,headers={},writer_headers=lambda:{}),io,sleep=lambda _:None,on_verified=failure)
  with tempfile.TemporaryDirectory() as td:
   p=Path(td)/'db';io.e.Store.initialize(p)
   with self.assertRaises(OSError):g.prepare_period((2026,12),io.e.Store(p),'2026-12-02')
   with sqlite3.connect(p) as c:self.assertEqual(c.execute("SELECT state FROM advertising_effects WHERE kind='google_period'").fetchone()[0],'verified')
   self.assertEqual(len(fake.writes),1)

 def test_verified_period_archives_exact_checked_grid_before_returning(self):
  import inspect
  m=load_adapter();io=load_io();assert m is not None and io is not None
  self.assertIn('on_verified',inspect.signature(m.PeriodGoogle).parameters)
  captured=[];fake=Fake(grid())
  def save(data,target):captured.append((data,target));return {'saved':True}
  g=m.PeriodGoogle(io.Google({'LM':2},request=fake,headers={}),io,sleep=lambda _:None,on_verified=save)
  with tempfile.TemporaryDirectory() as td:
   p=Path(td)/'db';io.e.Store.initialize(p)
   r=g.prepare_period((2026,11),io.e.Store(p),'2026-12-01')
   self.assertEqual(len(captured),1);self.assertEqual(captured[0],(g.data,(2026,11)))
   self.assertEqual(r['snapshot_30d'],{'saved':True});self.assertEqual(fake.writes,[])

 def test_valid_existing_month_is_stable_and_never_written(self):
  m=load_adapter();self.assertIsNotNone(m,'Period-aware advertising reader is missing')
  assert m is not None
  io=load_io();assert io is not None
  fake=Fake(grid());g=m.PeriodGoogle(io.Google({'LM':2},request=fake,headers={},writer_headers=lambda:{}),io,sleep=lambda _:None)
  with tempfile.TemporaryDirectory() as td:
   p=Path(td)/'db';io.e.Store.initialize(p);s=io.e.Store(p)
   result=g.prepare_period((2026,11),s,'2026-12-01');self.assertEqual(result['month'],'2026-11')
   self.assertEqual(len(g.inventory()),1);self.assertEqual(fake.writes,[])

 def test_switch_writes_only_s1_once_and_verifies_import_headers(self):
  m=load_adapter();assert m is not None
  io=load_io();assert io is not None
  fake=Fake(grid());g=m.PeriodGoogle(io.Google({'LM':2},request=fake,headers={},writer_headers=lambda:{}),io,sleep=lambda _:None)
  with tempfile.TemporaryDirectory() as td:
   p=Path(td)/'db';io.e.Store.initialize(p);store=io.e.Store(p)
   r=g.prepare_period((2026,12),store,'2026-12-02');self.assertEqual(r['month'],'2026-12')
   self.assertEqual(len(fake.writes),1)
   u=fake.writes[0]['requests'][0]['updateCells']
   self.assertEqual(u['range'],{'sheetId':1533871927,'startRowIndex':0,'endRowIndex':1,'startColumnIndex':18,'endColumnIndex':19})
   self.assertEqual(u['rows'],[{'values':[{'userEnteredValue':{'numberValue':46357}}]}])
   g.prepare_period((2026,12),store,'2026-12-02');self.assertEqual(len(fake.writes),1)

class GuardTests(unittest.TestCase):
 def test_changing_candidate_metrics_never_reach_pause_sender(self):
  from datetime import datetime
  from test_daily import load_daily
  d=load_daily();m=load_adapter();io=load_io();assert d and m and io
  fake=Fake(grid());reads={'count':0};pauses=[]
  def request(url,headers,body=None):
   if '/drive/' not in url and body is None:
    reads['count']+=1
    if reads['count']>=4:
     row=fake.data['sheets'][0]['data'][0]['rowData'][1]['values'];row[4]=cell(4000+reads['count']);row[6]=cell(.3)
   return fake(url,headers,body)
  g=m.PeriodGoogle(io.Google({'LM':2},request=request,headers={},writer_headers=lambda:{}),io,sleep=lambda _:None)
  def pause(cid):
   pauses.append(cid);return {'status':'paused','campaign_id':cid,'blockid':2}
  with tempfile.TemporaryDirectory() as td:
   db=Path(td)/'db';d.e.Store.initialize(db);d.initialize(db)
   result=d.DailyWorker(d.e.Store(db),g,pause,{'enabled':True,'mode':'live'},clock=lambda:datetime.fromisoformat('2026-12-01T09:45:00+03:00')).run()
   self.assertEqual(pauses,[]);self.assertEqual(fake.writes,[])

 def test_s1_write_rechecks_g2_after_permission_work(self):
  m=load_adapter();assert m is not None
  io=load_io();assert io is not None
  fake=Fake(grid())
  def request(url,headers,body=None):
   if '/drive/' in url:fake.data['sheets'][1]['data'][0]['rowData'][1]['values'][6]=cell(45000)
   return fake(url,headers,body)
  g=m.PeriodGoogle(io.Google({'LM':2},request=request,headers={},writer_headers=lambda:{}),io,sleep=lambda _:None)
  with tempfile.TemporaryDirectory() as td:
   p=Path(td)/'db';io.e.Store.initialize(p)
   with self.assertRaises(m.PeriodError):g.prepare_period((2026,12),io.e.Store(p),'2026-12-02')
   self.assertEqual(fake.writes,[])

 def test_error_in_g2_is_not_an_empty_override(self):
  m=load_adapter();assert m is not None
  io=load_io();assert io is not None
  data=grid();data['sheets'][1]['data'][0]['rowData'][1]['values'][6]=cell(error={'type':'N_A','message':'fixture error'})
  fake=Fake(data);g=m.PeriodGoogle(io.Google({'LM':2},request=fake,headers={},writer_headers=lambda:{}),io,sleep=lambda _:None)
  with tempfile.TemporaryDirectory() as td:
   p=Path(td)/'db';io.e.Store.initialize(p)
   with self.assertRaises(m.PeriodError):g.prepare_period((2026,11),io.e.Store(p),'2026-12-01')
   with self.assertRaises(m.PeriodError):g.verify(data,(2026,11))
   self.assertEqual(fake.writes,[])

 def test_status_write_rechecks_period_after_permission_request(self):
  m=load_adapter();assert m is not None
  io=load_io();assert io is not None
  fake=Fake(grid());changed={'enabled':False}
  def request(url,headers,body=None):
   if '/drive/' in url and changed['enabled']:
    fake.data['sheets'][0]['data'][0]['rowData'][0]['values'][18]=cell(46357)
   return fake(url,headers,body)
  g=m.PeriodGoogle(io.Google({'LM':2},request=request,headers={},writer_headers=lambda:{}),io,sleep=lambda _:None)
  with tempfile.TemporaryDirectory() as td:
   p=Path(td)/'db';io.e.Store.initialize(p);g.prepare_period((2026,11),io.e.Store(p),'2026-12-01')
   expected=g.inventory()[0];changed['enabled']=True
   with self.assertRaises(m.PeriodError):g.apply(21,expected)
   self.assertEqual(fake.writes,[])

 def test_override_wrong_month_never_writes_s1(self):
  m=load_adapter();assert m is not None
  io=load_io();assert io is not None
  data=grid();data['sheets'][1]['data'][0]['rowData'][1]['values'][6]=cell(45000)
  fake=Fake(data);g=m.PeriodGoogle(io.Google({'LM':2},request=fake,headers={},writer_headers=lambda:{}),io,sleep=lambda _:None)
  with tempfile.TemporaryDirectory() as td:
   p=Path(td)/'db';io.e.Store.initialize(p)
   with self.assertRaisesRegex(m.PeriodError,'override'):g.prepare_period((2026,12),io.e.Store(p),'2026-12-02')
   self.assertEqual(fake.writes,[])

 def test_unsettled_headers_block_inventory(self):
  m=load_adapter();assert m is not None
  io=load_io();assert io is not None
  data=grid();data['sheets'][1]['data'][0]['rowData'][0]['values'][4]=cell('окт-26 Заказов на сумму, ₽.')
  fake=Fake(data);g=m.PeriodGoogle(io.Google({'LM':2},request=fake,headers={},writer_headers=lambda:{}),io,sleep=lambda _:None)
  with tempfile.TemporaryDirectory() as td:
   p=Path(td)/'db';io.e.Store.initialize(p)
   with self.assertRaisesRegex(m.PeriodError,'settled'):g.prepare_period((2026,11),io.e.Store(p),'2026-12-01')
   with self.assertRaises(m.PeriodError):g.inventory()
   self.assertEqual(fake.writes,[])

 def test_duplicate_campaign_id_blocks_complete_inventory(self):
  m=load_adapter();assert m is not None
  io=load_io();assert io is not None
  data=grid();data['sheets'][0]['data'][0]['rowData'].append(copy.deepcopy(data['sheets'][0]['data'][0]['rowData'][1]))
  fake=Fake(data);g=m.PeriodGoogle(io.Google({'LM':2},request=fake,headers={},writer_headers=lambda:{}),io,sleep=lambda _:None)
  with tempfile.TemporaryDirectory() as td:
   p=Path(td)/'db';io.e.Store.initialize(p);g.prepare_period((2026,11),io.e.Store(p),'2026-12-01')
   with self.assertRaisesRegex(m.PeriodError,'duplicate'):g.inventory()

 def test_readback_resolves_lost_s1_response_without_resend(self):
  m=load_adapter();assert m is not None
  io=load_io();assert io is not None
  fake=Fake(grid())
  def request(url,headers,body=None):
   result=fake(url,headers,body)
   if body is not None:raise TimeoutError('lost response')
   return result
  g=m.PeriodGoogle(io.Google({'LM':2},request=request,headers={},writer_headers=lambda:{}),io,sleep=lambda _:None)
  with tempfile.TemporaryDirectory() as td:
   p=Path(td)/'db';io.e.Store.initialize(p);store=io.e.Store(p)
   self.assertTrue(g.prepare_period((2026,12),store,'2026-12-02')['stable'])
   self.assertEqual(len(fake.writes),1)
   self.assertEqual(store.rows("SELECT state FROM advertising_effects WHERE kind='google_period'")[0]['state'],'verified')

 def test_prior_unknown_month_write_cannot_be_bypassed_by_new_date(self):
  m=load_adapter();assert m is not None
  io=load_io();assert io is not None
  fake=Fake(grid());g=m.PeriodGoogle(io.Google({'LM':2},request=fake,headers={},writer_headers=lambda:{}),io,sleep=lambda _:None)
  with tempfile.TemporaryDirectory() as td:
   p=Path(td)/'db';io.e.Store.initialize(p);store=io.e.Store(p)
   store.claim('daily-month:2026-12-02','google_period')
   store.receipt('daily-month:2026-12-02','unknown',{'target':46357})
   with self.assertRaisesRegex(m.PeriodError,'unresolved'):g.prepare_period((2026,12),store,'2026-12-03')
   self.assertEqual(fake.writes,[])

if __name__=='__main__':unittest.main()

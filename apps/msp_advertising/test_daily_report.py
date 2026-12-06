import importlib.util,tempfile,unittest,json
from pathlib import Path
ROOT=Path(__file__).parent

def load():
 p=ROOT/'daily_report.py'
 if not p.exists():return None
 spec=importlib.util.spec_from_file_location('tested_daily_report',p);assert spec and spec.loader
 m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m

def item(cid=1,**kw)->dict:
 value=dict(campaign_id=cid,cabinet='LM',expected_blockid=2,status='активна',sku=123,spend=1400,orders_sum=6000,drr=.23);value.update(kw);return value

class ReportTests(unittest.TestCase):
 def test_explicit_unknown_basis_cannot_trigger_diagnostics(self):
  m=load();assert m
  history=[{'day':'2026-12-04','month':'2026-12','period_verified':True,'items':[item(spend=100,drr=.02,drr_basis=None)]}]
  self.assertEqual(m.analyse([item(spend=200,drr=.30,drr_basis=None)],history,day='2026-12-05',month='2026-12')['selected'],[])

 def test_a_fall_through_the_existing_high_level_is_useful_without_resume_authority(self):
  m=load();assert m
  history=[{'day':'2026-12-04','month':'2026-12','period_verified':True,'items':[item(spend=200,drr=.30)]}]
  result=m.analyse([item(spend=200,drr=.20)],history,day='2026-12-05',month='2026-12')
  self.assertEqual(len(result['selected']),1)
  self.assertEqual(result['selected'][0]['reason'],'drr_down')
  self.assertNotIn('diagnostic_request',result['selected'][0])
  self.assertIn('не разрешение',m.render(result))

 def test_selected_block_shows_ad_product_units_and_primary_monetary_basis(self):
  m=load();assert m
  report=m.analyse([item(spend=200,drr=.30,orders_sum=700,ad_spend=200,ad_orders=1,ad_orders_sum=1000)],
    [{'day':'2026-12-04','month':'2026-12','period_verified':True,'items':[item(spend=100,drr=.10)]}],day='2026-12-05',month='2026-12')
  text=m.render(report);self.assertIn('заказано 1 шт.',text);self.assertIn('1000.00',text)
  self.assertIn('база ДРР 700.00',text);self.assertIn('0,7',text)

 def test_quality_note_has_the_complaint_meaning_and_its_own_sku(self):
  m=load();assert m
  text=m.quality_note([{'received_date':'2026-11-20','category':'Комплектация','effective_status':'Зависло','complaint':'Вместо четырёх шайб положили три','mapped_sku':'456','effective_comment':'Проверить комплект'}])
  self.assertIn('шайб',text);self.assertIn('SKU 456',text);self.assertIn('Проверить комплект',text)

 def test_ambiguous_day_or_changed_drr_basis_is_not_comparable(self):
  m=load();assert m
  frame={'day':'2026-12-04','month':'2026-12','period_verified':True,'items':[item(spend=100,drr=.02)]}
  for history in ([frame,dict(frame)],[dict(frame,items=[item(spend=100,drr=.02,drr_basis='raw-api')])]):
   self.assertEqual(m.analyse([item(spend=200,drr=.30)],history,day='2026-12-05',month='2026-12')['selected'],[])

 def test_daily_growth_is_strictly_over_five_pp_and_records_a_read_only_request(self):
  m=load();assert m
  history=[{'day':'2026-12-04','month':'2026-12','period_verified':True,'items':[item(spend=100,drr=.06)]}]
  self.assertEqual(m.analyse([item(spend=200,drr=.11)],history,day='2026-12-05',month='2026-12')['selected'],[])
  result=m.analyse([item(spend=200,drr=.111)],history,day='2026-12-05',month='2026-12')
  self.assertEqual(len(result['selected']),1)
  row=result['selected'][0];self.assertEqual(row['comparison_kind'],'adjacent_observations')
  self.assertEqual(row['diagnostic_request']['state'],'PROTECTED_TRANSPORT_NOT_CONNECTED')
  self.assertEqual(row['diagnostic_request']['start'],'2026-11-28')
  self.assertEqual(row['diagnostic_request']['end'],'2026-12-04')
  self.assertFalse(row['diagnostic_request']['mutations_allowed'])
  changed=[dict(history[0],day='2026-12-03')]
  # Owner06.12: a material two-day change must also be considered.
  longer=m.analyse([item(spend=200,drr=.111)],changed,day='2026-12-05',month='2026-12')['selected']
  self.assertEqual(longer[0]['comparison_kind'],'multiperiod_observations')

 def test_insignificant_multiday_changes_do_not_fill_the_report(self):
  m=load();assert m
  history=[{'day':'2026-12-02','month':'2026-12','period_verified':True,'items':[item(1,drr=.076),item(2,drr=.082)]}]
  result=m.analyse([item(1,spend=200,drr=.113),item(2,spend=200,drr=.086)],history,day='2026-12-05',month='2026-12')
  self.assertEqual(result['selected'],[])

 def test_quality_freshness_requires_the_last_scheduled_0830_update(self):
  m=load();assert m
  import sqlite3
  from datetime import datetime
  with tempfile.TemporaryDirectory() as td:
   root=Path(td);db=root/'mapping.sqlite3'
   with sqlite3.connect(db) as c:c.execute('CREATE TABLE product_listing(marketplace,store,marketplace_sku,internal_article)')
   (root/'last-success.json').write_text(json.dumps({'finished_at':'2026-12-02T07:10:00+03:00'}))
   (root/'last-attempt.json').write_text(json.dumps({'status':'verified','finished_at':'2026-12-02T07:10:00+03:00'}))
   options={'mapping_db':db,'catalog_root':root,'query_article':lambda article:{'records':[]}}
   after=m.quality([],'2026-12-02',stamp=datetime.fromisoformat('2026-12-02T10:00:00+03:00'),**options)
   self.assertFalse(after['fresh'],'A same-day 07:10 import is stale after scheduled 08:30')
   before=m.quality([],'2026-12-02',stamp=datetime.fromisoformat('2026-12-02T08:00:00+03:00'),**options)
   self.assertTrue(before['fresh'])

 def test_unknown_sku_cannot_form_a_comparable_drr_series(self):
  m=load();assert m
  history=[{'day':'2026-12-10','month':'2026-12','period_verified':True,'items':[item(spend=100,drr=.02,sku=None)]}]
  report=m.analyse([item(spend=200,drr=.03,sku=None)],history,day='2026-12-24',month='2026-12')
  self.assertEqual(report['selected'],[])

 def test_no_active_campaigns_is_not_a_claim_of_improved_efficiency(self):
  m=load();assert m
  report=m.analyse([item(status='отключена временно')],[],day='2026-12-02',month='2026-12')
  self.assertIn('Активных РК по таблице нет',m.render(report))

 def test_low_cost_incomplete_drr_gets_a_conclusion_not_spurious_alarm(self):
  m=load();assert m
  report=m.analyse([item(spend=144.92,drr='Ошибка!')],[],day='2026-12-02',month='2026-12')
  self.assertIn('условия паузы',m.render(report));self.assertNotIn('рассмотреть паузу',m.render(report))

 def test_quality_note_keeps_received_date_category_and_recorded_status(self):
  m=load();assert m
  self.assertTrue(hasattr(m,'quality_note'))
  record={'received_date':'2026-11-20','category':'Комплектация','effective_status':'Решено','status_observations':{'status_changed_at':None}}
  text=m.quality_note([record]);self.assertIn('20.11.2026',text);self.assertIn('Комплектация',text);self.assertIn('Решено',text)
  self.assertIsNone(record['status_observations']['status_changed_at'])

 def test_ambiguous_send_and_wrong_topic_never_replay(self):
  m=load();assert m
  from test_daily import load_daily
  from test_daily_entry import load_entry
  d=load_daily();entry=load_entry();assert d and entry
  for bad in ('timeout','wrong_topic'):
   with self.subTest(bad=bad),tempfile.TemporaryDirectory() as td:
    root=Path(td);db=root/'registry';d.e.Store.initialize(db);store=d.e.Store(db);calls=[]
    def api(method,args):
     calls.append(method)
     if bad=='timeout':raise TimeoutError('response lost')
     return {'chat':{'id':int(m.CHAT)},'message_thread_id':1214,'message_id':7,'text':args['text']}
    report=m.analyse([item()],[],day='2026-12-02',month='2026-12')
    for _ in range(2):self.assertEqual(m.publish(root,store,report,lambda:api,entry.atomic)['status'],'UNCERTAIN')
    self.assertEqual(calls,['sendMessage']);self.assertFalse(m.verify_delivery(store,'2026-12-02'))

 def test_unpersisted_report_cannot_construct_sender(self):
  m=load();assert m
  from test_daily import load_daily
  d=load_daily();assert d
  with tempfile.TemporaryDirectory() as td:
   root=Path(td);db=root/'registry';d.e.Store.initialize(db);store=d.e.Store(db)
   def fail_write(path,record):raise OSError('disk unavailable')
   with self.assertRaises(OSError):m.publish(root,store,m.analyse([item()],[],day='2026-12-02',month='2026-12'),lambda:self.fail('Sender constructed without persistence'),fail_write)
   self.assertEqual(store.rows("SELECT key FROM advertising_effects WHERE kind='daily_mini_report'"),[])

 def test_small_initial_spend_without_orders_is_not_a_pause_risk(self):
  m=load();assert m
  report=m.analyse([item(drr='Ошибка!',ad_spend=144.92,ad_orders=0,ad_orders_sum=0)],[],day='2026-12-02',month='2026-12')
  self.assertEqual(report['selected'],[],'Small early-month spend must not create spurious pause advice')

 def test_near_pause_also_shows_observed_dated_drr_change(self):
  m=load();assert m
  history=[{'day':'2026-12-10','month':'2026-12','period_verified':True,'items':[item(spend=100,drr=.02)]}]
  report=m.analyse([item()],history,day='2026-12-24',month='2026-12')
  self.assertIn('2.0% → 23.0%',m.render(report));self.assertIn('10.12',m.render(report))

 def test_status_conflict_is_not_reported_as_missing_drr(self):
  m=load();assert m
  report=m.analyse([item(import_status='на паузе')],[],day='2026-12-02',month='2026-12')
  self.assertEqual(report['selected'],[]);self.assertIn('спорный',m.render(report))
  self.assertNotIn('ДРР не рассчитан',m.render(report))

 def test_boolean_orders_sum_is_not_measured_zero(self):
  m=load();assert m
  report=m.analyse([item(drr='Ошибка!',ad_spend=1500,ad_orders=0,ad_orders_sum=False)],[],day='2026-12-02',month='2026-12')
  self.assertEqual(report['selected'],[])

 def test_verified_delivery_survives_local_projection_failure(self):
  m=load();assert m
  from test_daily import load_daily
  from test_daily_entry import load_entry
  d=load_daily();entry=load_entry();assert d and entry
  with tempfile.TemporaryDirectory() as td:
   root=Path(td);db=root/'registry';d.e.Store.initialize(db);store=d.e.Store(db)
   def write(path,record):
    if record['status']=='SENT':raise OSError('projection unavailable')
    entry.atomic(path,record)
   def api(method,args):
    if method=='editMessageText':raise RuntimeError('message is not modified')
    return {'chat':{'id':int(m.CHAT)},'message_thread_id':m.THREAD,'message_id':7,'text':args['text']}
   result=m.publish(root,store,m.analyse([item()],[],day='2026-12-02',month='2026-12'),lambda:api,write)
   self.assertEqual(result['status'],'SENT');self.assertTrue(m.verify_delivery(store,'2026-12-02'))

 def test_production_report_only_does_not_replay_core_and_verifier_requires_sent(self):
  m=load();assert m
  from test_daily import load_daily,Google,row
  from test_daily_entry import load_entry
  from unittest.mock import patch
  from datetime import datetime
  import types
  d=load_daily();entry=load_entry();assert d and entry
  with tempfile.TemporaryDirectory() as td:
   root=Path(td);db=root/'shared.db';d.e.Store.initialize(db);d.initialize(db)
   parts={'config':{'enabled':True,'mode':'live','first_day':'2026-12-02'},'io':types.SimpleNamespace(REGISTRY=db,e=d.e,pause_campaign=lambda cid:self.fail('Unexpected MCP')),'daily':d,'google':Google([row(drr=.1)]),'reporter':m,'snapshots':None}
   clock=lambda:datetime.fromisoformat('2026-12-02T10:00:00+03:00')
   entry.execute('run','2026-12-02',root,clock=clock,parts=parts)
   before=(root/'runs/2026-12-02.json').read_bytes();parts['config'].update(daily_report_enabled=True,daily_report_first_day='2026-12-02')
   with self.assertRaises(ValueError,msg='Production verification must require report delivery'):
    entry.execute('verify','2026-12-02',root,clock=clock,parts=parts)
   def transport(method,args):
    if method=='editMessageText':raise RuntimeError('message is not modified')
    return {'chat':{'id':int(m.CHAT)},'message_thread_id':m.THREAD,'message_id':10,'text':args['text']}
   parts['transport_factory']=lambda:transport
   with patch.object(d.DailyWorker,'run',side_effect=AssertionError('Daily core replayed')),patch.object(m,'context',return_value=([item()],[],{'month':'2026-12'})),patch.object(m,'quality',return_value={'fresh':True,'issues':[],'campaigns':{}}):
    self.assertEqual(entry.execute('report','2026-12-02',root,clock=clock,parts=parts)['status'],'SENT')
   self.assertEqual((root/'runs/2026-12-02.json').read_bytes(),before)
   self.assertTrue(entry.execute('verify','2026-12-02',root,clock=clock,parts=parts)['verified'])

 def test_quality_keeps_exact_wb_cabinet_and_observation_dates(self):
  m=load();assert m
  self.assertTrue(hasattr(m,'quality'),'Mandatory quality check missing')
  import sqlite3
  from datetime import datetime
  with tempfile.TemporaryDirectory() as td:
   root=Path(td);db=root/'mapping.sqlite3'
   with sqlite3.connect(db) as c:
    c.execute('CREATE TABLE product_listing(marketplace,store,marketplace_sku,internal_article)')
    c.execute('INSERT INTO product_listing VALUES(?,?,?,?)',('wb','laser','123','EXACT/2'))
   (root/'last-success.json').write_text(json.dumps({'finished_at':'2026-12-02T08:30:00+03:00'}))
   (root/'last-attempt.json').write_text(json.dumps({'status':'verified','finished_at':'2026-12-02T08:30:00+03:00'}))
   records=[{'source_row':n,'marketplace_cabinet':cab,'received_date':'2026-11-20','effective_status':'Решено','status_observations':{'status_changed_at':None,'events':[]}} for n,cab in enumerate(['ВБ ЛМ ','Озон ЛМ','ВБ НМБ'],1)]
   q=m.quality([item(imported_skus=['123'],membership_complete=True)],'2026-12-02',mapping_db=db,catalog_root=root,
               query_article=lambda article:{'records':records},stamp=datetime.fromisoformat('2026-12-02T10:00:00+03:00'))
   self.assertEqual(len(q['campaigns']['LM:1']['records']),1)
   self.assertIsNone(q['campaigns']['LM:1']['records'][0]['status_observations']['status_changed_at'])
   self.assertTrue(q['fresh'])
   self.assertEqual(q.get('last_attempt',{}).get('status'),'verified','Latest import attempt must be checked separately')

 def test_context_uses_fresh_post_analysis_status_without_period_writes(self):
  m=load();assert m
  self.assertTrue(hasattr(m,'context'),'Fresh active-campaign context missing')
  from test_daily_google import load_adapter,Fake,grid
  from test_integrations import load_io,cell
  from test_snapshots import load as load_snapshots
  from datetime import datetime
  adapter=load_adapter();io=load_io();snap=load_snapshots();assert adapter and io and snap
  data=grid();rows=data['sheets'][0]['data'][0]['rowData'];rows[0]['values'][7]=cell('sku (импорт)');rows[1]['values'][7]=cell(456)
  rows[1]['values'][2]=cell('отключена временно')
  fake=Fake(data);g=adapter.PeriodGoogle(io.Google({'LM':2},request=fake,headers={}),io)
  with tempfile.TemporaryDirectory() as td:
   items,history,meta=m.context(Path(td),g,snap,datetime.fromisoformat('2026-12-01T10:00:00+03:00'))
   self.assertEqual(items[0]['status'],'отключена временно')
   self.assertEqual(items[0]['sku'],456);self.assertEqual(history,[]);self.assertEqual(fake.writes,[])

 def test_durable_delivery_is_one_use_and_claims_before_sender_creation(self):
  m=load();assert m
  self.assertTrue(hasattr(m,'publish'),'Durable mini-report publisher missing')
  from test_daily import load_daily
  from test_daily_entry import load_entry
  d=load_daily();entry=load_entry();assert d and entry
  report=m.analyse([item()],[],day='2026-12-02',month='2026-12');calls=[]
  with tempfile.TemporaryDirectory() as td:
   root=Path(td);db=root/'registry';d.e.Store.initialize(db);store=d.e.Store(db)
   def factory():
    self.assertEqual(store.rows("SELECT state FROM advertising_effects WHERE kind='daily_mini_report'")[0]['state'],'claimed')
    def api(method,args):
     calls.append((method,args))
     if method=='editMessageText':raise RuntimeError('message is not modified')
     return {'message_id':100,'chat':{'id':int(m.CHAT)},'message_thread_id':m.THREAD,'text':args['text']}
    return api
   for _ in range(2):self.assertEqual(m.publish(root,store,report,factory,entry.atomic)['status'],'SENT')
   self.assertEqual([x[0] for x in calls],['sendMessage','editMessageText'])
   self.assertTrue(m.verify_delivery(store,'2026-12-02'))

 def test_confirmed_ad_cost_without_orders_does_not_invent_drr(self):
  m=load();assert m
  row=item(drr='Ошибка!',ad_spend=1500,ad_orders=0,ad_orders_sum=0)
  report=m.analyse([row],[],day='2026-12-02',month='2026-12')
  self.assertTrue(report['selected'],'Known ad cost and measured zero orders need attention')
  self.assertEqual(report['selected'][0]['reason'],'no_orders')
  text=m.render(report);self.assertIn('1500',text);self.assertNotIn('100.0%',text)
  self.assertIn('заказано 0 шт.',text)
  self.assertNotIn('рекламных заказов 0',text)
  row['ad_orders']=None
  self.assertEqual(m.analyse([row],[],day='2026-12-02',month='2026-12')['selected'],[])

 def test_drr_trend_uses_matching_month_cabinet_sku_and_real_dates(self):
  m=load();assert m
  history=[{'day':'2026-12-10','month':'2026-12','period_verified':True,'items':[item(spend=100,drr=.02)]}]
  result=m.analyse([item(spend=200,drr=.30)],history,day='2026-12-24',month='2026-12')
  self.assertTrue(result['selected'],'A rise through the existing high-risk level needs attention; tiny increases do not')
  self.assertEqual(result['selected'][0]['reason'],'drr_up')
  self.assertIn('10.12',m.render(result));self.assertIn('30.0%',m.render(result))
  for field,value in [('month','2026-11'),('period_verified',False)]:
   changed=[dict(history[0],**{field:value})]
   self.assertEqual(m.analyse([item(spend=200,drr=.30)],changed,day='2026-12-24',month='2026-12')['selected'],[])
  history[0]['items'][0]['sku']=999
  self.assertEqual(m.analyse([item(spend=200,drr=.30)],history,day='2026-12-24',month='2026-12')['selected'],[])

 def test_report_selects_active_attention_only_and_caps_five(self):
  m=load();self.assertIsNotNone(m,'Daily advertising mini-report missing');assert m
  items=[item(n) for n in range(1,8)];paused=item(8);paused['status']='отключена временно';items.append(paused)
  result=m.analyse(items,[],day='2026-12-02',month='2026-12')
  self.assertEqual(len(result['selected']),5)
  self.assertNotIn(8,[x['campaign_id'] for x in result['selected']])
  text=m.render(result);self.assertLess(len(text),3900);self.assertIn('Реклама',text)
  self.assertIn('ещё 2',text.lower());self.assertNotIn('две недели',text)

if __name__=='__main__':unittest.main()

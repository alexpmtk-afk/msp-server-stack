import importlib.util,json,tempfile,unittest,fcntl,io,types
from unittest.mock import patch
from datetime import datetime,timedelta
from pathlib import Path
ROOT=Path(__file__).parent

def tab(ident,title,headers,values):
 def c(x):return {'effectiveValue':{'numberValue' if type(x) in (int,float) else 'stringValue':x}}
 return {'properties':{'sheetId':ident,'title':title},'data':[{'rowData':[{'values':[c(x) for x in headers]},{'values':[c(x) if x is not None else {} for x in values]}]}]}

def load():
 p=ROOT/'snapshots.py'
 if not p.exists():return None
 spec=importlib.util.spec_from_file_location('tested_snapshots',p);assert spec is not None and spec.loader is not None
 m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m

class SnapshotTests(unittest.TestCase):
 def test_secondary_transport_is_fixed_readonly_and_not_legacy_primary_writer(self):
  m=load();assert m
  self.assertTrue(hasattr(m,'read_secondary'),'Dedicated approved readonly transport missing')
  requests=[]
  class Opener:
   def open(self,request,timeout):
    requests.append(request);return io.BytesIO(json.dumps({'spreadsheetId':m.SECONDARY}).encode())
  base=types.SimpleNamespace(readonly_headers=lambda:{},request=lambda *a:self.fail('Legacy primary endpoint must stay restricted'))
  with patch('urllib.request.build_opener',return_value=Opener()):self.assertEqual(m.read_secondary(base)['spreadsheetId'],m.SECONDARY)
  self.assertEqual(len(requests),1);self.assertEqual(requests[0].get_method(),'GET')
  self.assertTrue(requests[0].full_url.startswith('https://sheets.googleapis.com/v4/spreadsheets/'+m.SECONDARY+'?'))
  self.assertIsNone(requests[0].data)

 def test_primary_schema_change_is_an_archived_gap_not_a_lost_picture(self):
  m=load();assert m
  primary={'spreadsheetId':m.PRIMARY,'sheets':[]}
  class Reader:
   def readonly_headers(self):return {}
   def request(self,*args):raise OSError('fixture read failure')
  try:result=m.collect(primary,Reader(),analysis_month='2026-12',period_verified=False,read=lambda base:base.request())
  except ValueError:self.fail('Raw approved primary read must survive a schema change')
  self.assertEqual(result['operational']['raw'],primary)
  self.assertEqual(result['operational']['status'],'unavailable')
  self.assertEqual(result['aggregation']['status'],'unavailable')
  self.assertNotIn('orders',result['aggregation'])

 def test_changed_secondary_schema_still_preserves_actual_raw_read(self):
  m=load();assert m
  primary={'spreadsheetId':m.PRIMARY,'sheets':[tab(1533871927,'Общие данные',['ID РК','юр.лицо','sku (импорт)'],[123,'LM',456])]}
  raw={'spreadsheetId':m.SECONDARY,'sheets':[]}
  class Reader:
   def readonly_headers(self):return {}
   def request(self,*args):return raw
  result=m.collect(primary,Reader(),analysis_month='2026-12',period_verified=False,read=lambda base:base.request())
  self.assertEqual(result['aggregation']['status'],'unavailable')
  self.assertEqual(result['aggregation'].get('raw'),raw)

 def test_collection_reads_both_books_and_all_metrics_without_writes(self):
  m=load();assert m
  self.assertTrue(hasattr(m,'collect'),'Approved-table snapshot collector missing')
  primary={'spreadsheetId':'1vDdSF-2x1O-qSmOhgyPP6mv-og29sxLDHJbsco5uJ-g','sheets':[tab(1533871927,'Общие данные',['ID РК','юр.лицо','sku (импорт)','ДРР','дополнительная метрика'],[123,'LM',456,'Ошибка!',None])]}
  secondary={'spreadsheetId':'1OrcFW5Vz6lEvWKxxekJmBejaqp7BI8xHonHpDp0ubiM','sheets':[
   tab(401166776,'реклама общий (кампании)',['ID кампании','магазин','market_article','Все артикулы кампании','Заказ шт (ОпР) дек.26'],[123,'laser',456,'456,789',7]),
   tab(401166777,'распределение факта РК',['ID кампании (0 — без активности)','Нет данных заказов шт дек.26'],[123,2]),
   tab(67985532,'реклама общий',['market_article','магазин','Клики дек.26'],[456,'laser',8]),
   tab(1580982836,'реклама импорт',['ID кампании','market_article'],[123,789])]}
  class ReadOnly:
   def readonly_headers(self):return {}
   def request(self,url,headers,body=None):
    if body is not None:raise AssertionError('No Google write allowed')
    return secondary
  out=m.collect(primary,ReadOnly(),analysis_month='2026-12',period_verified=True,read=lambda base:base.request('fixed-test-get',{}))
  self.assertEqual(len(out),2)
  self.assertEqual(out['operational']['tables'][0]['records'][0]['campaign_id'],123)
  self.assertEqual(out['operational']['tables'][0]['records'][0]['values'][-2:],['Ошибка!',None])
  tables=out['aggregation']['tables'];self.assertEqual(len(tables),4)
  self.assertEqual(tables[0]['records'][0]['all_skus'],'456,789')
  self.assertEqual(tables[0]['records'][0]['values'][-1],7)
  self.assertEqual(out['aggregation']['raw'],secondary)

 def test_concurrent_writer_cannot_replace_or_prune(self):
  m=load();assert m
  with tempfile.TemporaryDirectory() as td:
   a=m.Archive(td)
   with (Path(td)/'archive.lock').open('a') as lock:
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    with self.assertRaises(BlockingIOError):a.save({'test':{'status':'ok'}},analysis_month='2026-12')
   self.assertEqual(list(Path(td).glob('*.gz')),[])

 def test_retention_uses_calendar_window_and_never_touches_other_history(self):
  m=load();assert m
  with tempfile.TemporaryDirectory() as td:
   root=Path(td);other=root/'business-ledger.sqlite3';other.write_bytes(b'preserve')
   start=datetime.fromisoformat('2026-02-20T09:45:00+03:00')
   result={}
   for n in range(32):
    a=m.Archive(root,clock=lambda n=n:start+timedelta(days=n));result=a.save({'test':{'status':'ok','raw':{}}},analysis_month='2026-03')
   self.assertEqual(len(list(root.glob('????-??-??.json.gz'))),30)
   self.assertFalse((root/'2026-02-20.json.gz').exists())
   self.assertTrue((root/((start+timedelta(days=2)).date().isoformat()+'.json.gz')).exists())
   self.assertEqual(other.read_bytes(),b'preserve')
   self.assertEqual(result['missing_days'],[])

 def test_day_snapshot_preserves_all_values_errors_and_exact_time(self):
  m=load();self.assertIsNotNone(m,'Rolling advertising snapshots missing');assert m
  with tempfile.TemporaryDirectory() as td:
   stamp=datetime.fromisoformat('2026-12-02T09:45:00+03:00')
   archive=m.Archive(Path(td),clock=lambda:stamp)
   sources={'operational':{'status':'ok','raw':{'DRR':'Ошибка!','orders':None,'ID':123,'extra':0}}}
   result=archive.save(sources,analysis_month='2026-12')
   actual=archive.read('2026-12-02')
   self.assertEqual(actual['sources'],sources)
   self.assertEqual(actual['observed_at'],stamp.isoformat())
   self.assertEqual(result['days_present'],['2026-12-02'])
   self.assertEqual(len(result['missing_days']),29)
   self.assertTrue((Path(td)/'2026-12-02.json.gz').is_file())

if __name__=='__main__':unittest.main()

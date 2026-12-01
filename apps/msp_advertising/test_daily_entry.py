import importlib.util,json,unittest,tempfile,sqlite3,hashlib,types
from datetime import datetime
from pathlib import Path
ROOT=Path(__file__).parent

def load_entry():
 p=ROOT/'daily_entry.py'
 if not p.exists():return None
 spec=importlib.util.spec_from_file_location('daily_entry_tested',p)
 assert spec is not None and spec.loader is not None
 m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m

class EntryTests(unittest.TestCase):
 def test_day_guard_rejects_old_future_and_early_execution(self):
  m=load_entry();self.assertIsNotNone(m,'Daily production entry is missing');assert m is not None
  now=datetime.fromisoformat('2026-12-02T09:45:00+03:00')
  m.guard_day('2026-12-02',now,'2026-12-02')
  for day,stamp in [('2026-12-01',now),('2026-12-03',now),('2026-12-02',datetime.fromisoformat('2026-12-02T09:44:59+03:00'))]:
   with self.assertRaises(ValueError):m.guard_day(day,stamp,'2026-12-02')

class ProductionTests(unittest.TestCase):
 def test_manifest_rejects_live_dependency_drift(self):
  m=load_entry();assert m is not None
  self.assertTrue(hasattr(m,'verify_manifest'),'Pinned dependency checker missing')
  with tempfile.TemporaryDirectory() as td:
   root=Path(td)/'daily';base=Path(td)/'base';root.mkdir();base.mkdir()
   files={};dependencies={}
   for name in ('daily.py','daily_google.py','daily_entry.py','engine.py','settings.json'):
    (root/name).write_text(name);files[name]=hashlib.sha256(name.encode()).hexdigest()
   for name in ('engine.py','integrations.py','mcp.py'):
    (base/name).write_text(name);dependencies[name]=hashlib.sha256(name.encode()).hexdigest()
   manifest={'files':files,'base_dependencies':dependencies};(root/'manifest.json').write_text(json.dumps(manifest))
   self.assertEqual(m.verify_manifest(root,base),manifest)
   (base/'engine.py').write_text('drift')
   with self.assertRaises(ValueError):m.verify_manifest(root,base)

 def test_inspect_validates_actual_period_but_never_prepares_or_writes(self):
  m=load_entry();assert m is not None
  from test_daily import load_daily
  from test_daily_google import load_adapter,Fake,grid
  from test_integrations import load_io
  d=load_daily();a=load_adapter();io=load_io();assert d and a and io
  fake=Fake(grid());g=a.PeriodGoogle(io.Google({'LM':2},request=fake,headers={},writer_headers=lambda:self.fail('Unexpected writer')),io,sleep=lambda _:None)
  parts={'config':{'first_day':'2026-12-02'},'io':io,'daily':d,'google':g}
  result=m.execute('inspect','2026-12-01',Path('/not-written'),clock=lambda:datetime.fromisoformat('2026-12-01T10:00:00+03:00'),parts=parts)
  self.assertEqual(result['status'],'readonly_verified');self.assertEqual(result['campaigns'],1);self.assertEqual(fake.writes,[])

 def test_real_daily_core_entry_and_readonly_verifier_agree(self):
  m=load_entry();assert m is not None
  self.assertTrue(hasattr(m,'execute'),'Daily run entry missing')
  from test_daily import load_daily,Google,row
  d=load_daily();assert d is not None
  with tempfile.TemporaryDirectory() as td:
   root=Path(td);db=root/'shared.db';d.e.Store.initialize(db);d.initialize(db)
   g=Google([row(drr=.1)])
   parts={'config':{'enabled':True,'mode':'live','first_day':'2026-12-02'},'io':types.SimpleNamespace(REGISTRY=db,e=d.e,pause_campaign=lambda cid:self.fail('Unexpected MCP')),'daily':d,'google':g}
   clock=lambda:datetime.fromisoformat('2026-12-02T09:45:00+03:00')
   result=m.execute('run','2026-12-02',root,clock=clock,parts=parts)
   self.assertEqual(result['status'],'completed');self.assertEqual(result['counts']['observed'],1)
   self.assertTrue(m.verify_receipt(db,root/'runs/2026-12-02.json','2026-12-02'))
   receipt=json.loads((root/'runs/2026-12-02.json').read_text());receipt['counts']['observed']=10
   (root/'runs/2026-12-02.json').write_text(json.dumps(receipt))
   with self.assertRaises(ValueError):m.verify_receipt(db,root/'runs/2026-12-02.json','2026-12-02')

 def test_launch_has_date_identity_exact_command_and_real_verifier(self):
  m=load_entry();assert m is not None
  self.assertTrue(hasattr(m,'build_launch'),'Production launcher missing')
  args=m.build_launch('2026-12-02','/fixed/python',Path('/fixed/daily'))
  self.assertIn('msp-advertising-analysis-2026-12-02',args)
  self.assertIn('--origin-name',args);self.assertEqual(args[args.index('--origin-name')+1],'Анализ рекламы')
  verify=json.loads(args[args.index('--verify-command')+1])
  self.assertEqual(verify[-3:],['verify','--day','2026-12-02'])
  self.assertEqual(args[args.index('--')+1:],['/fixed/python','-I','-B','/fixed/daily/daily_entry.py','run','--day','2026-12-02'])

if __name__=='__main__':unittest.main()

"""Secret-free MCP/workflow stage diagnostics, strictly separate from business history.
Only a rolling 72-hour window is queried/retained. No payloads, headers, credentials,
raw exceptions, traceback source text or business mutations are ever recorded.
"""
import argparse,contextvars,functools,json,os,re,sqlite3,time,uuid
from contextlib import closing,contextmanager
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any,Iterator
RETENTION=72*60*60
clock=time.time
CURRENT=contextvars.ContextVar('msp_diagnostic_step',default={})
FIELDS={'signal_id','sku','marketplace','market','store','cabinet','blockid','offer_id','article','warehouse_id','product_id','nmID','chrtID','attempt','job_id','operation_key','rpc_method','tool','action','endpoint','pid','result_state'}
def path():
 home=Path(os.environ.get('HERMES_HOME',str(Path.home()/'.hermes')))
 return Path(os.environ.get('MSP_DIAG_DB',str(home/'qrsite/diagnostics/journal.sqlite3')))
def clean(context):
 result={}
 for key,value in (context or {}).items():
  if key not in FIELDS or value is None:continue
  if type(value) in (int,bool):result[key]=value;continue
  if not isinstance(value,str):continue
  if re.search(r'(?i)(qra_|qr_|sk-|bearer\s|token[=: ]|password|authorization)',value):value='[REDACTED]'
  result[key]=' '.join(value.split())[:150]
 return result

def failure_health(exc):
 try:
  p=path().with_suffix('.health.json');p.parent.mkdir(parents=True,mode=0o700,exist_ok=True)
  p.write_text(json.dumps(dict(state='degraded',at=clock(),error_type=type(exc).__name__))+'\n');p.chmod(0o600)
 except Exception:pass

def connect():
 p=path();p.parent.mkdir(parents=True,mode=0o700,exist_ok=True)
 if p.is_symlink():raise OSError('Diagnostic DB symlink rejected')
 if not p.exists():
  try:fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
  except FileExistsError:pass
  else:os.close(fd)
 d=sqlite3.connect(str(p),timeout=1);d.row_factory=sqlite3.Row
 try:
  d.execute('PRAGMA secure_delete=ON');d.execute('PRAGMA auto_vacuum=INCREMENTAL')
  d.executescript('''CREATE TABLE IF NOT EXISTS diagnostic_events(
   id TEXT PRIMARY KEY,operation_id TEXT NOT NULL,parent_id TEXT,
   started_at REAL NOT NULL,finished_at REAL,duration_ms INTEGER,
   component TEXT NOT NULL,stage TEXT NOT NULL,status TEXT NOT NULL,
   http_status INTEGER,error_type TEXT,reason_code TEXT,location TEXT,context_json TEXT NOT NULL);
   CREATE INDEX IF NOT EXISTS diagnostic_time ON diagnostic_events(started_at);
   CREATE INDEX IF NOT EXISTS diagnostic_operation ON diagnostic_events(operation_id);
  ''')
  return d
 except Exception:d.close();raise

def purge():
 with closing(connect()) as d,d:
  deleted=d.execute('DELETE FROM diagnostic_events WHERE started_at<?',(clock()-RETENTION,)).rowcount
  d.execute('PRAGMA incremental_vacuum(256)')
  row=d.execute('SELECT COUNT(*) FROM diagnostic_events').fetchone();assert row is not None;remaining=row[0]
 return dict(deleted=deleted,remaining=remaining,retention_seconds=RETENTION)

def error_details(exc):
 status=getattr(exc,'code',None)
 if type(status) is not int or not 100<=status<=599:
  match=re.search(r'(?:QRsite HTTP |HTTP Error |QRsite )(\d{3})(?:\b|:)',str(exc));status=int(match[1]) if match else None
 reason=('http_'+str(status)) if status else 'exception'
 exact={'Live target mismatch':'target_mismatch','Exact unique catalog mapping required':'catalog_mapping_ambiguous','Unique general FBS warehouse required':'warehouse_ambiguous','Live stock identity mismatch':'stock_identity_mismatch','Card identity mismatch':'card_identity_mismatch','Live stock error':'live_stock_unavailable','Invalid tool arguments or schema validation unavailable':'schema_validation_failed','QRsite transport unavailable':'transport_unavailable','MCP tool execution failed':'tool_execution_failed','MCP returned a protocol error':'protocol_error'}
 reason=exact.get(str(exc),reason)
 tb=exc.__traceback__;location=None
 while tb:
  filename=Path(tb.tb_frame.f_code.co_filename).name
  if filename in ('client.py','worker.py','retry.py','runtime.py','live.py','google_journal.py','daily_journal.py','warehouse_scan.py'):
   location=filename+':'+str(tb.tb_lineno)
  tb=tb.tb_next
 return dict(http_status=status,error_type=type(exc).__name__[:80],reason_code=reason,location=location)

def begin(component,stage,context=None) -> dict[str,Any]:
 parent=CURRENT.get();ctx=dict(parent.get('context',{}));ctx.update(clean(context));ctx['pid']=os.getpid()
 # Cross-process context is explicit, secret-free and limited to identifiers.
 for env,key in (('MSP_DIAG_SIGNAL_ID','signal_id'),('MSP_DIAG_SKU','sku'),('MSP_DIAG_ATTEMPT','attempt'),('MSP_DIAG_OPERATION_KEY','operation_key')):
  if key not in ctx and os.environ.get(env):ctx.update(clean({key:os.environ[env]}))
 event=dict(id=uuid.uuid4().hex,operation_id=parent.get('operation_id') or os.environ.get('MSP_DIAG_OPERATION_ID') or uuid.uuid4().hex,parent_id=parent.get('id') or os.environ.get('MSP_DIAG_PARENT_ID'),started_at=clock(),context=ctx)
 try:
  with closing(connect()) as d,d:
   d.execute('DELETE FROM diagnostic_events WHERE started_at<?',(clock()-RETENTION,))
   d.execute('INSERT INTO diagnostic_events(id,operation_id,parent_id,started_at,component,stage,status,context_json) VALUES(?,?,?,?,?,?,?,?)',
    (event['id'],event['operation_id'][:64],event['parent_id'],event['started_at'],str(component)[:40],str(stage)[:80],'running',json.dumps(ctx,ensure_ascii=False)))
 except Exception as exc:failure_health(exc)
 return event

def finish(event,exc=None,context=None):
 end=clock();ctx=dict(event['context']);ctx.update(clean(context));detail=error_details(exc) if exc else dict(http_status=None,error_type=None,reason_code=None,location=None)
 try:
  with closing(connect()) as d,d:
   d.execute('DELETE FROM diagnostic_events WHERE started_at<?',(end-RETENTION,))
   d.execute('UPDATE diagnostic_events SET finished_at=?,duration_ms=?,status=?,http_status=?,error_type=?,reason_code=?,location=?,context_json=? WHERE id=?',
    (end,max(0,int((end-event['started_at'])*1000)),'error' if exc else 'ok',detail['http_status'],detail['error_type'],detail['reason_code'],detail['location'],json.dumps(ctx,ensure_ascii=False),event['id']))
 except Exception as failure:failure_health(failure)

@contextmanager
def span(component,stage,context=None) -> Iterator[dict[str,Any]]:
 event=begin(component,stage,context);token=CURRENT.set(event)
 try:yield event
 except BaseException as exc:finish(event,exc);raise
 else:finish(event)
 finally:CURRENT.reset(token)

def call_context(name,args,kwargs):
 ctx={}
 # Only whitelisted scalar identifiers, never arbitrary args or object members.
 for value in (*args,kwargs):
  if isinstance(value,dict):
   ctx.update(clean(value))
   identity=value.get('item_key',value.get('key'))
   if isinstance(identity,str):ctx.update(clean(dict(operation_key=identity)))
   if isinstance(value.get('arguments'),dict):ctx.update(clean(value['arguments']))
   if isinstance(value.get('params'),dict):
    inner=value['params'];ctx.update(clean(inner))
    if isinstance(inner.get('arguments'),dict):ctx.update(clean(inner['arguments']))
   if value.get('method') in ('initialize','tools/list','tools/call','notifications/initialized'):ctx['rpc_method']=value['method']
 if name=='execute':
  action=args[0] if args else kwargs.get('action');tool=args[1] if len(args)>1 else kwargs.get('name')
  ctx.update(clean(dict(action=action,tool=tool)))
 if name in ('call','api','retry_rpc','rpc','real_mcp'):
  index=0 if name=='real_mcp' else 1
  value=args[index] if len(args)>index else None
  if isinstance(value,str):ctx.update(clean(dict(rpc_method=value if name=='rpc' else None,tool=value if name!='rpc' else None)))
 if name=='request':
  endpoint=args[1] if len(args)>1 else kwargs.get('path')
  if isinstance(endpoint,str):ctx['endpoint']=urlsplit(endpoint).path[:80]
 return ctx

def traced(component,stage):
 def decorate(fn):
  @functools.wraps(fn)
  def wrapped(*args,**kwargs):
   with span(component,stage,call_context(fn.__name__,args,kwargs)) as event:
    result=fn(*args,**kwargs)
    # Preserve a returned job UUID/state, not the response body.
    extra=clean(result) if isinstance(result,dict) else {}
    for value in args:
     if isinstance(value,dict) and value.get('state'):extra.update(clean(dict(result_state=value['state'])))
    if extra:
     event['context'].update(extra)
    return result
  return wrapped
 return decorate

def record_error(component,stage,exc,context=None):
 event=begin(component,stage,context);finish(event,exc)

def child_env():
 e=CURRENT.get()
 if not e:return {}
 result={'MSP_DIAG_OPERATION_ID':e['operation_id'],'MSP_DIAG_PARENT_ID':e['id']}
 for key,env in (('signal_id','MSP_DIAG_SIGNAL_ID'),('sku','MSP_DIAG_SKU'),('attempt','MSP_DIAG_ATTEMPT'),('operation_key','MSP_DIAG_OPERATION_KEY')):
  if key in e['context']:result[env]=str(e['context'][key])
 return result

def query(*,signal_id=None,sku=None,operation_id=None,limit=100):
 purge()
 conditions=['started_at>=?'];params: list[Any]=[clock()-RETENTION]
 for key,value in (('signal_id',signal_id),('sku',sku)):
  if value is not None:conditions.append("CAST(json_extract(context_json,'$."+key+"') AS TEXT)=?");params.append(str(value))
 if operation_id:conditions.append('operation_id=?');params.append(operation_id)
 with closing(connect()) as d:
  rows=d.execute('SELECT * FROM diagnostic_events WHERE '+' AND '.join(conditions)+' ORDER BY started_at DESC LIMIT ?',
   (*params,min(max(int(limit),1),5000))).fetchall()
 result=[]
 for row in rows:
  r=dict(row);r['context']=json.loads(r.pop('context_json'))
  if signal_id is not None and str(r['context'].get('signal_id'))!=str(signal_id):continue
  if sku is not None and str(r['context'].get('sku'))!=str(sku):continue
  result.append(r)
 return result

def main():
 p=argparse.ArgumentParser();p.add_argument('action',choices=('purge','query'));p.add_argument('--signal-id');p.add_argument('--sku');p.add_argument('--operation-id');p.add_argument('--limit',type=int,default=100)
 a=p.parse_args();print(json.dumps(purge() if a.action=='purge' else query(signal_id=a.signal_id,sku=a.sku,operation_id=a.operation_id,limit=a.limit),ensure_ascii=False))
if __name__=='__main__':main()

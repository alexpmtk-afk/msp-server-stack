"""Signal-wide MCP failures: five durable checks, 120s pauses, compact final.

Connection refusals are not missing stock quantities. Unknown mutation outcomes
keep their original claims; only readonly requests are used for later checks.
"""
import json,re
from contextlib import contextmanager
from datetime import timedelta
try:
 from . import worker as base
 from . import msp_diag as diagnostics
except ImportError:
 import worker as base
 import msp_diag as diagnostics
TITLE='Сигнал: Карточки с обнуленными остатками'
RULE='SIG015_MCP_FAILURE_5X120_COMPACT_V1_20261130'
LIMIT=5;DELAY=120
READS={'marketplaces_stock_get','marketplaces_stock_fbo_get','stocks_1c','marketplaces_stock_job_status','marketplaces_dimensions_preview'}
class Interrupted(BaseException):
 """Private control flow: stop before per-item generic exception fallbacks."""

def schema(db):
 db.executescript('''CREATE TABLE IF NOT EXISTS sig015_mcp_gate(
 signal_id INTEGER PRIMARY KEY,state TEXT NOT NULL,episode INTEGER NOT NULL,
 attempt INTEGER NOT NULL,first_at TEXT NOT NULL,last_at TEXT,next_at TEXT,
 reason TEXT,tool TEXT NOT NULL,args_json TEXT NOT NULL);
 CREATE TABLE IF NOT EXISTS sig015_mcp_gate_history(
 signal_id INTEGER NOT NULL,episode INTEGER NOT NULL,attempt INTEGER NOT NULL,
 started_at TEXT NOT NULL,completed_at TEXT,outcome TEXT,reason TEXT,
 PRIMARY KEY(signal_id,episode,attempt));''')

def get(w,sid):return w.db.execute('SELECT * FROM sig015_mcp_gate WHERE signal_id=?',(sid,)).fetchone()
def reason(exc):
 text=str(exc);m=re.search(r'HTTP\s*[:=]?\s*(\d{3})',text,re.I)
 if m and m[1] in ('401','403'):return 'отказ авторизации (HTTP '+m[1]+')'
 if m:return 'сервер отклонил запрос (HTTP '+m[1]+')'
 if isinstance(exc,PermissionError):return 'отказ в доступе'
 if isinstance(exc,TimeoutError) or 'timeout' in text.lower():return 'истекло время ожидания ответа'
 return 'запрос отклонён или ответ сервера не получен'
def readonly(tool,args):
 if tool in READS:return tool,args
 keep={k:v for k,v in args.items() if k in ('marketplace','blockid','offer_id','product_id','nmID','warehouse_id')}
 keep['refresh']=True
 return 'marketplaces_stock_get',keep

def failed(w,source,tool,args,exc,started,*,probing=False):
 sid=source['id'];row=get(w,sid);at=w.clock();cause=reason(exc)
 if not probing:
  episode=(row['episode']+1) if row else 1;number=1;check_tool,check_args=readonly(tool,args)
  w.db.execute('INSERT OR REPLACE INTO sig015_mcp_gate VALUES(?,?,?,?,?,?,?,?,?,?)',
   (sid,'retry_wait',episode,number,started,at,None,cause,check_tool,base.js(check_args)))
  w.db.execute('INSERT INTO sig015_mcp_gate_history VALUES(?,?,?,?,?,?,?)',(sid,episode,number,started,at,'failure',cause))
 else:
  episode=row['episode'];number=row['attempt']
  w.db.execute('UPDATE sig015_mcp_gate_history SET completed_at=?,outcome=\'failure\',reason=? WHERE signal_id=? AND episode=? AND attempt=?',(at,cause,sid,episode,number))
 due=(base.stamp(at)+timedelta(seconds=DELAY)).isoformat() if number<LIMIT else None
 w.db.execute('UPDATE sig015_mcp_gate SET state=?,last_at=?,next_at=?,reason=? WHERE signal_id=?',('retry_wait' if number<LIMIT else 'exhausted',at,due,cause,sid));w.db.commit()
 diagnostics.record_error('sig015','mcp_connection_failure',exc,dict(signal_id=sid,attempt=number,tool=tool))

def compact(w,source):
 row=get(w,source['id'])
 try:from . import partial_batches as batches
 except ImportError:import partial_batches as batches
 staged=batches.exists(w.db,source['id'])
 if w.db.execute('SELECT 1 FROM sig015_test_outbox WHERE signal_id=?',(source['id'],)).fetchone():return
 checked=base.stamp(row['last_at']).astimezone(base.ZoneInfo('Europe/Moscow')).strftime('%d.%m.%Y %H:%M МСК.')
 body=TITLE+'\n\nНе удалось связаться с MCP QRsite после 5 проверок: '+row['reason']+'.\nПроверка: '+checked
 for raw in w.db.execute("SELECT * FROM sig015_test_items WHERE signal_id=? AND state='pending'",(source['id'],)).fetchall():
  item=dict(raw);obj=w.load_operation(item['item_key']) or {}
  if staged and obj.get('state') in ('awaiting_human','waiting_clarification'):
   decision=w.db.execute('SELECT answer FROM sig015_exception_decisions WHERE item_key=?',(item['item_key'],)).fetchone()
   if not decision or decision['answer'] is None:continue
  e=json.loads(base.js(obj.get('before') or dict(actual={},raw={},facts=[],errors={})))
  e.update(result='mcp_unavailable',outcome_status='unknown' if obj.get('request_key') else 'failed',final_action=body,mcp_failure=dict(rule=RULE,attempts=5,reason=row['reason']))
  e.setdefault('actual',{});e.setdefault('errors',{})['mcp_connection']=row['reason']
  # Keep known numbers and unknown write guards. No Google/stock mutation here.
  cat=e.get('catalog',{});fields=dict(sku=item['sku'],unit='шт.') if item['sku'] else dict(unit='шт.')
  w.registry.record_action(w.db,source['id'],item['item_key'],cat.get('internal_article') or item['sku'] or 'unknown-position',item['marketplace'] or 'unknown',item['store'],e['outcome_status'],body,e,row['last_at'],structured=fields)
  w.db.execute("UPDATE sig015_test_items SET state='done',projected=1,evidence_json=?,completed_at=? WHERE item_key=?",(base.js(e),row['last_at'],item['item_key']))
  if obj and not obj.get('request_key'):
   obj['final']=e;w.save(item,obj,'finished')
 if staged:
  w.db.commit()
  batches.plan(w,source,failure_text=body)
  return
 for dest in ('owner','discussion'):
  key=f"sig015-test:{source['id']}:{dest}:1"
  w.db.execute("INSERT OR IGNORE INTO sig015_test_outbox(outbox_key,signal_id,destination,part,text,state) VALUES(?,?,?,1,?,'pending')",(key,source['id'],dest,body))
 w.registry.event(w.db,key='sig015-mcp-exhausted:'+str(source['id']),kind='sig015_mcp_failure_exhausted',payload=dict(attempts=5,text=body),sid=source['id'],at=row['last_at']);w.db.commit()

def deliver_results(w,source):
 try:from . import partial_batches as batches
 except ImportError:import partial_batches as batches
 if batches.exists(w.db,source['id']):batches.deliver(w,source)
 else:w.deliver(source)

def due_probe(w,source,original):
 row=get(w,source['id'])
 if not row or row['state']=='ready':return True
 if row['state']=='exhausted':
  try:from . import partial_batches as batches
  except ImportError:import partial_batches as batches
  answered=batches.exists(w.db,source['id']) and w.db.execute("""SELECT 1 FROM sig015_exception_decisions d
   JOIN sig015_test_items i USING(item_key) WHERE i.signal_id=? AND i.state='pending' AND d.state='decided' """,(source['id'],)).fetchone()
  if answered:
   w.db.execute("UPDATE sig015_mcp_gate SET state='ready',next_at=NULL WHERE signal_id=?",(source['id'],));w.db.commit()
   return True
  compact(w,source);deliver_results(w,source);return False
 if row['next_at'] and base.stamp(w.clock())<base.stamp(row['next_at']):return False
 number=row['attempt'] if row['state']=='inflight' else row['attempt']+1;started=w.clock()
 w.db.execute('INSERT OR IGNORE INTO sig015_mcp_gate_history VALUES(?,?,?,?,NULL,NULL,NULL)',(source['id'],row['episode'],number,started))
 w.db.execute("UPDATE sig015_mcp_gate SET state='inflight',attempt=?,next_at=? WHERE signal_id=?",(number,(base.stamp(started)+timedelta(seconds=DELAY)).isoformat(),source['id']));w.db.commit()
 args=json.loads(row['args_json'])
 try:
  with diagnostics.span('sig015','connection_retry',dict(signal_id=source['id'],attempt=number,tool=row['tool'])):value=original(row['tool'],args)
 except Exception as exc:
  failed(w,source,row['tool'],args,exc,started,probing=True)
  if get(w,source['id'])['state']=='exhausted':compact(w,source);deliver_results(w,source)
  return False
 at=w.clock();w.db.execute("UPDATE sig015_mcp_gate SET state='ready',last_at=?,next_at=NULL WHERE signal_id=?",(at,source['id']))
 w.db.execute("UPDATE sig015_mcp_gate_history SET completed_at=?,outcome='success' WHERE signal_id=? AND episode=? AND attempt=?",(at,source['id'],row['episode'],number));w.db.commit()
 w._connection_reply={base.js([row['tool'],args]):value}
 return True

def run(w,source,callback):
 schema(w.db);original=w.mcp
 if not due_probe(w,source,original):return
 def guarded(tool,args):
  key=base.js([tool,args]);cache=getattr(w,'_connection_reply',{})
  if key in cache:return cache.pop(key)
  started=w.clock()
  try:return original(tool,args)
  except Exception as exc:
   failed(w,source,tool,args,exc,started);raise Interrupted() from None
 try:
  w.mcp=guarded;callback()
 except Interrupted:
  for r in w.db.execute("SELECT * FROM sig015_test_items WHERE signal_id=? AND state='pending'",(source['id'],)).fetchall():
   item=dict(r);obj=w.load_operation(item['item_key'])
   if not obj:continue
   if obj.get('read_retry',{}).get('inflight'):
    obj['read_retry']['inflight']=False;obj['read_retry']['next_at']=get(w,source['id'])['next_at'];w.save(item,obj,obj['state'])
   if obj['state']=='submitting':obj['error']='MCP outcome requires reconciliation';w.save(item,obj,'uncertain')
 finally:w.mcp=original

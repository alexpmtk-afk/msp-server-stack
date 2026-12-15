"""Five authorization checks, separate from technical/mutation retry policy."""
import hashlib,json,re
from datetime import datetime,timezone
try:
 from . import msp_diag as diagnostics
except ImportError:
 import msp_diag as diagnostics

LIMIT=5
COMPACT='Сигнал: Нужно обнулить FBS для распродажи FBO.\n\nНе удалось подключиться к MCP QRsite: отказ авторизации подтвердился после 5 проверок.'
class MCPAuthorizationError(ValueError):
 def __init__(self,status=401,*,exhausted=False):
  self.code=status;self.exhausted=exhausted;super().__init__('QRsite HTTP '+str(status))

def authorization_status(value):
 if isinstance(value,dict):
  status=value.get('http_status',value.get('status_code'))
  if type(status) is int and status in (401,403):return status
  for key in ('error','structuredContent','data'):
   if key in value:
    status=authorization_status(value[key])
    if status:return status
  for block in value.get('content',[]) if isinstance(value.get('content'),list) else []:
   if isinstance(block,dict) and block.get('type')=='text':
    try:status=authorization_status(json.loads(block.get('text','')))
    except (ValueError,TypeError):continue
    if status:return status
 elif isinstance(value,str):
  match=re.fullmatch(r'QRsite (?:HTTP )?(401|403)(?::[^\n]*)?',value)
  if match:return int(match[1])
 return None

@diagnostics.traced('sig016','authorization_rechecks')
def recover(worker,tool,params,job,error):
 """First actual failure counts; further checks are initialize-only, never writes."""
 db=worker.db
 db.execute('''CREATE TABLE IF NOT EXISTS sig016_authorization_checks(
 operation_key TEXT NOT NULL,attempt INTEGER NOT NULL,signal_id INTEGER NOT NULL,
 job_key TEXT NOT NULL,started_at TEXT NOT NULL,completed_at TEXT,outcome TEXT,
 http_status INTEGER,PRIMARY KEY(operation_key,attempt))''');db.commit()
 key=hashlib.sha256((job['key']+tool+json.dumps(params,sort_keys=True,ensure_ascii=False)).encode()).hexdigest()
 def now():return worker.now().isoformat()
 def last():return db.execute('SELECT * FROM sig016_authorization_checks WHERE operation_key=? ORDER BY attempt DESC LIMIT 1',(key,)).fetchone()
 row=last()
 if row is None or (row['outcome'] in ('restored','other') and row['attempt']<LIMIT):
  n=1 if row is None else row['attempt']+1
  at=now();db.execute('INSERT INTO sig016_authorization_checks VALUES(?,?,?,?,?,?,?,?)',(key,n,job['signal_id'],job['key'],at,at,'denied',error.code));db.commit();row=last()
 while row['attempt']<LIMIT or row['outcome'] is None:
  n=row['attempt'] if row['outcome'] is None else row['attempt']+1
  db.execute('INSERT OR IGNORE INTO sig016_authorization_checks VALUES(?,?,?,?,?,NULL,NULL,NULL)',(key,n,job['signal_id'],job['key'],now()));db.commit()
  try:
   with diagnostics.span('sig016','authorization_probe',dict(job,attempt=n)):
    value=worker.authorization_probe()
  except Exception:
   value={'success':False}  # Keep safe failure evidence, never raw exception text.
  status=authorization_status(value)
  restored=isinstance(value,dict) and value.get('success') is True
  outcome='denied' if status else 'restored' if restored else 'other'
  db.execute('UPDATE sig016_authorization_checks SET completed_at=?,outcome=?,http_status=? WHERE operation_key=? AND attempt=?',(now(),outcome,status,key,n));db.commit()
  worker.receipt(job['key'],'authorization_check',dict(operation_key=key,attempt=n,outcome=outcome,http_status=status))
  if restored and not status:return True
  row=last()
 if row['outcome']!='denied':raise RuntimeError('Authorization check outcome unconfirmed; no authorization final')
 raise MCPAuthorizationError(row['http_status'] or error.code,exhausted=True)

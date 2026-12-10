"""QRsite reads and explicitly authorized Orgobot decisions; secrets stay local."""
import argparse, json, os, stat, time, fcntl, urllib.request, urllib.error
import re
from pathlib import Path
try:
 from . import msp_diag as diagnostics
except ImportError:
 import importlib.util
 _diag_spec=importlib.util.spec_from_file_location('_qrsite_diagnostic_bridge',Path(__file__).with_name('msp_diag.py'))
 assert _diag_spec is not None and _diag_spec.loader is not None
 diagnostics=importlib.util.module_from_spec(_diag_spec);_diag_spec.loader.exec_module(diagnostics)
BASE='https://qrbott.ru'
SECRET=Path('/opt/mcp/secrets/andrey-qrsite.env')
API={'stocks_1c':'/api/v1/stocks/1c/','marketplaces_blocks':'/api/v1/marketplaces/blocks/','wb_orders':'/api/v1/wb/orders/','plansite_orders':'/api/v1/plansite/orders/'}
TOOLS={'stocks_1c','stock_1c_history','marketplaces_blocks','wb_orders',
       'marketplaces_dimensions_preview','marketplaces_dimensions_update','marketplaces_dimensions_job_status',
       'orgobot_price_decisions_list','orgobot_price_decide','orgobot_price_command_status'}
STOCK_TOOLS = {
 'marketplaces_stock_get','marketplaces_stock_fbo_get','marketplaces_stock_diagnose',
 'marketplaces_stock_exceptions_list','marketplaces_stock_history','marketplaces_stock_job_status',
 'marketplaces_stock_exception_set','marketplaces_stock_exception_remove',
 'marketplaces_stock_update','marketplaces_stock_fbs_zero',
}
TOOLS.update(STOCK_TOOLS)
PRICE_TOOLS = {'marketplaces_prices_preview', 'marketplaces_prices_update',
               'marketplaces_price_job_status'}
TOOLS.update(PRICE_TOOLS)
class SafeError(Exception):
 details: dict

_ERROR_CODES=frozenset({'RATE_LIMITED','TOO_MANY_REQUESTS','VALIDATION_ERROR',
 'INVALID_ARGUMENT','INVALID_PARAMS','PERMISSION_DENIED','UNAUTHORIZED','FORBIDDEN',
 'NOT_FOUND','CONFLICT','INTERNAL_ERROR','SERVICE_UNAVAILABLE','TIMEOUT',
 'SKU_VWC_IS_NOT_EDITABLE'})
_ERROR_TYPES=frozenset({'ValidationError','ValueError','PermissionError','TimeoutError',
 'RateLimitError','HTTPError','InternalError','ToolError'})
_UUID=re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}')

def _error_objects(result):
 """Only inspect explicit envelopes, never arbitrary keys such as headers."""
 pending=[(result,0)]; visited=0
 while pending and visited<128:
  value,depth=pending.pop(0); visited+=1
  if not isinstance(value,dict) or depth>8: continue
  yield value
  for key in ('error','message','data','result','structuredContent'):
   child=value.get(key)
   if isinstance(child,dict): pending.append((child,depth+1))
  blocks=value.get('content')
  if isinstance(blocks,list):
   for block in blocks[:32]:
    if not isinstance(block,dict) or block.get('type')!='text': continue
    text=block.get('text')
    if not isinstance(text,str): continue
    try: child=json.loads(text)
    except (ValueError,TypeError): continue
    if isinstance(child,dict): pending.append((child,depth+1))

def _tool_error(result):
 """An opaque tools/call failure is not proof of failure before a mutation."""
 import hashlib,math
 fingerprint=hashlib.sha256(json.dumps(result,sort_keys=True,ensure_ascii=True,
     separators=(',',':')).encode()).hexdigest()
 meta={'boundary':'tools/call','opaque':True,'uncertain':True,
       'payload_sha256':fingerprint}
 for obj in _error_objects(result):
  for key in ('status_code','http_status','status'):
   value=obj.get(key)
   if type(value) is int and 400<=value<=599: meta.setdefault('status_code',value)
  for key in ('code','error_code','error','message'):
   value=obj.get(key)
   if ((isinstance(value,str) and value in _ERROR_CODES)
       or (type(value) is int and (400<=value<=599 or -32768<=value<=-32000))):
    meta.setdefault('error_code',value)
  for key in ('error_type','type'):
   value=obj.get(key)
   if isinstance(value,str) and value in _ERROR_TYPES: meta.setdefault('error_type',value)
  value=obj.get('retry_after')
  if isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value) and 0<=value<=10**9:
   meta.setdefault('retry_after',value)
  value=obj.get('job_id')
  if isinstance(value,str) and _UUID.fullmatch(value): meta.setdefault('job_id',value)
 error=SafeError('MCP tool execution failed: '+json.dumps(meta,sort_keys=True))
 error.details=meta
 return error
def validate_orgobot(name,params):
 if not name.startswith('orgobot_price_'): return
 if not isinstance(params,dict): raise SafeError('Orgobot arguments must be an object')
 if name=='orgobot_price_decisions_list':
  valid=(set(params)<= {'limit'} and type(params.get('limit',100)) is int
         and 1<=params.get('limit',100)<=200)
 elif name=='orgobot_price_decide':
  valid=(set(params)=={'decision_id','answer'} and type(params['decision_id']) is int
         and params['decision_id']>=1 and params['answer']=='yes')
 elif name=='orgobot_price_command_status':
  valid=(set(params)=={'command_id'} and type(params['command_id']) is int
         and params['command_id']>=1)
 else: valid=False
 if not valid: raise SafeError('Invalid Orgobot arguments; use documented exact schema')

def validate_dimensions(name, params):
    """Validate exact QRsite SIG-032 contract before a network request."""
    if name not in (
        'marketplaces_dimensions_preview',
        'marketplaces_dimensions_update',
        'marketplaces_dimensions_job_status',
    ):
        return
    if not isinstance(params, dict):
        raise SafeError('Dimensions arguments must be an object')
    if name == 'marketplaces_dimensions_job_status':
        job = params.get('job_id')
        if (set(params) != {'job_id'}
                or not isinstance(job, str)
                or not re.fullmatch(
                    r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}',
                    job)):
            raise SafeError('Dimensions job status requires UUID-string job_id')
        return
    keys = {'offer_id', 'length_cm', 'width_cm', 'height_cm', 'weight_g'}
    if name == 'marketplaces_dimensions_update':
        keys.add('request_key')
    if set(params) != keys:
        raise SafeError('Dimensions require offer_id, all sizes, weight; update also request_key')
    offer = params['offer_id']
    if not isinstance(offer, str) or not 1 <= len(offer) <= 150 or not offer.strip():
        raise SafeError('offer_id must be a nonempty string of at most 150 characters')
    for field in ('length_cm', 'width_cm', 'height_cm', 'weight_g'):
        value = params[field]
        if type(value) is not int or value <= 0:
            raise SafeError(field + ' must be a positive integer (cm or g)')
    if name == 'marketplaces_dimensions_update':
        request_key = params['request_key']
        if not isinstance(request_key, str) or not re.fullmatch(
            r'[A-Za-z0-9][A-Za-z0-9_-]{7,79}', request_key
        ):
            raise SafeError('request_key must meet QRsite exact constraints')
    return

class NoRedirect(urllib.request.HTTPRedirectHandler):
 def redirect_request(self,*a,**k): raise SafeError('Redirect blocked; credentials not forwarded')
@diagnostics.traced('qrsite','credential_load')
def credentials():
 try:
  fd=os.open(SECRET,os.O_RDONLY|os.O_NOFOLLOW)
 except OSError: raise SafeError('Required protected secret file unavailable: '+str(SECRET)) from None
 with os.fdopen(fd) as f:
  s=os.fstat(f.fileno())
  if not stat.S_ISREG(s.st_mode) or s.st_uid!=os.getuid() or s.st_mode&0o077: raise SafeError('Secret file must belong to Hermes and have mode 600')
  d={}
  for line in f:
   line=line.strip()
   if not line or line.startswith('#'): continue
   k,sep,v=line.partition('=')
   if sep and k in ('ANDREY_API_TOKEN','ANDREY_MCP_TOKEN'): d[k]=v.strip().strip('\"\'')
 for k,p in [('ANDREY_API_TOKEN','qra_'),('ANDREY_MCP_TOKEN','qr_')]:
  if not d.get(k,'').startswith(p) or any(c.isspace() for c in d[k]): raise SafeError('Missing or invalid credential: '+k)
 return d
@diagnostics.traced('qrsite','rate_limit_wait')
def pace():
 # Conservative global limit: <=1/sec and <=10/60sec across processes, REST and MCP.
 home=Path(os.environ.get('HERMES_HOME',str(Path.home()/'.hermes')))
 folder=home/'qrsite'; folder.mkdir(mode=0o700,exist_ok=True)
 fd=os.open(folder/'rate.json',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
 with os.fdopen(fd,'r+') as f:
  fcntl.flock(f,fcntl.LOCK_EX)
  try: history=json.load(f)
  except (ValueError,json.JSONDecodeError): history=[]
  now=time.time(); history=[x for x in history if x>now-60]
  wait=max(0,(history[-1]+1.05-now) if history else 0,(history[0]+60.1-now) if len(history)>=10 else 0)
  if wait: time.sleep(wait)
  history=[x for x in history if x>time.time()-60]; history.append(time.time())
  f.seek(0); json.dump(history,f); f.truncate()
class Client:
 def __init__(self):
  self.secrets=credentials(); self.session=None; self.protocol='2025-06-18'; self.ident=0
  self.opener=urllib.request.build_opener(NoRedirect())
 def redact(self,value):
  s=json.dumps(value,ensure_ascii=False)
  for token in self.secrets.values(): s=s.replace(token,'[REDACTED]')
  return json.loads(s)
 @diagnostics.traced('qrsite','http_send')
 def _open(self,request):
  return self.opener.open(request,timeout=40)
 @diagnostics.traced('qrsite','http_request')
 def request(self,path,mcp=False,payload=None):
  if not (path in API.values() or any(path.startswith(p+'?') for p in API.values()) or path=='/mcp'): raise SafeError('Path not allowed')
  headers={'Authorization':('Bearer '+self.secrets['ANDREY_MCP_TOKEN']) if mcp else ('Token '+self.secrets['ANDREY_API_TOKEN']), 'Accept':'application/json, text/event-stream' if mcp else 'application/json'}
  if mcp:
   headers.update({'Content-Type':'application/json','MCP-Protocol-Version':self.protocol})
   if self.session: headers['Mcp-Session-Id']=self.session
  data=json.dumps(payload).encode() if payload is not None else None
  # Never replay mutations automatically, including on throttling.
  is_decision=(mcp and isinstance(payload,dict) and payload.get('method')=='tools/call'
               and payload.get('params',{}).get('name') in ('orgobot_price_decide','marketplaces_dimensions_update',
                   'marketplaces_stock_fbs_zero','marketplaces_stock_update',
                   'marketplaces_stock_exception_set','marketplaces_stock_exception_remove',
                   'marketplaces_prices_update'))
  attempts=1 if is_decision else 3
  for attempt in range(attempts):
   pace()
   try:
    with self._open(urllib.request.Request(BASE+path,data=data,headers=headers)) as r:
     if r.headers.get('Mcp-Session-Id'): self.session=r.headers['Mcp-Session-Id']
     raw=r.read(8*1024*1024+1)
     if len(raw)>8*1024*1024: raise SafeError('Response too large')
     text=raw.decode()
     if not text: return None
     if 'text/event-stream' in r.headers.get('Content-Type',''):
      for event in text.replace('\r\n','\n').split('\n\n'):
       content='\n'.join(line[5:].lstrip() for line in event.splitlines() if line.startswith('data:'))
       if content:
        obj=json.loads(content)
        if obj.get('id')==payload.get('id'): return self.redact(obj)
      raise SafeError('No matching MCP response')
     return self.redact(json.loads(text))
   except urllib.error.HTTPError as e:
    error=SafeError('QRsite HTTP '+str(e.code))
    error.details={'boundary':'http/request','status_code':e.code,'opaque':False,'uncertain':True}
    delay=60.0
    if e.code==429:
     import math
     from email.utils import parsedate_to_datetime
     try:
      raw_delay=e.headers.get('Retry-After')
      if raw_delay:
       try:delay=float(raw_delay)
       except ValueError:delay=max(0,parsedate_to_datetime(raw_delay).timestamp()-time.time())
      else:delay=float(json.loads(e.read(65536)).get('retry_after',60))
      if not math.isfinite(delay) or not 0<=delay<=10**9:delay=60
     except (ValueError,TypeError,AttributeError,OverflowError):delay=60
     error.details['retry_after']=delay
    if e.code==429 and attempt<attempts-1:
     if delay>120: raise error from None
     time.sleep(max(delay,1)); continue
    raise error from None
   except (urllib.error.URLError,TimeoutError,OSError): raise SafeError('QRsite transport unavailable') from None
  raise SafeError('Request failed')
 @diagnostics.traced('qrsite','rpc')
 def rpc(self,method,params=None,notification=False):
  body={'jsonrpc':'2.0','method':method}
  if params is not None: body['params']=params
  if not notification: self.ident+=1; body['id']=self.ident
  result=self.request('/mcp',True,body)
  if result and result.get('error'): raise SafeError('MCP returned a protocol error')
  return result.get('result') if result else None
 @diagnostics.traced('qrsite','mcp_initialize')
 def initialize(self):
  r=self.rpc('initialize',{'protocolVersion':self.protocol,'capabilities':{},'clientInfo':{'name':'hermes-qrsite-readonly','version':'1.0.0'}})
  if not r or not r.get('protocolVersion'): raise SafeError('Invalid initialize response')
  self.protocol=r['protocolVersion']; self.rpc('notifications/initialized',notification=True); return r
 @diagnostics.traced('qrsite','tools_list')
 def tools(self):
  found=[]; cursor=None; seen=set()
  for _ in range(100):
   r=self.rpc('tools/list',{'cursor':cursor} if cursor else {})
   found.extend(r.get('tools',[])); cursor=r.get('nextCursor')
   if not cursor: return found
   if cursor in seen: raise SafeError('Repeated tools cursor')
   seen.add(cursor)
  raise SafeError('Too many tools pages')
 @diagnostics.traced('qrsite','tool_validation_and_execution')
 def call(self,name,params):
  if name not in TOOLS: raise SafeError('MCP tool outside configured allowlist')
  validate_orgobot(name,params)
  validate_dimensions(name,params)
  available = {t['name']: t for t in self.tools()}
  if name not in available: raise SafeError('MCP tool not available to this token')
  if name in STOCK_TOOLS | PRICE_TOOLS:
   # Validate against the actual remote schema; fail closed if validation is unavailable.
   try:
    import jsonschema
   except ImportError:
    raise SafeError('Tool schema validation unavailable') from None
   try:
    schema = available[name].get('inputSchema')
    if not isinstance(schema, dict) or not schema:
     raise SafeError('Tool schema unavailable')
    jsonschema.validate(params, schema, format_checker=jsonschema.FormatChecker())
   except (jsonschema.ValidationError, jsonschema.SchemaError):
    raise SafeError('Invalid tool arguments or schema validation unavailable') from None
  r=self.rpc('tools/call',{'name':name,'arguments':params})
  if not r or r.get('isError'):
   error=_tool_error(r)
   # Keep the existing status_code/detail business contract, including JSON wrappers.
   for problem in _error_objects(r):
    code=problem.get('status_code'); detail=problem.get('detail')
    if type(code) is int and 400<=code<=599 and isinstance(detail,str):
     # A business-shaped envelope does not authorize logs or header disclosure.
     if re.search(r'(?i)traceback|authorization|bearer\s|x-api-key|cookie|headers?\s*[:=]',detail):
      continue
     detail=self.redact(detail)
     detail=re.sub(r'\b(?:qr_|qra_)[A-Za-z0-9_-]+','[REDACTED]',detail)
     detail=' '.join(detail.split())[:300]
     error.details.update(opaque=False,status_code=code)
     error.args=('QRsite '+str(code)+': '+detail,)
     break
   raise error
  return r
 @diagnostics.traced('qrsite','api_read')
 def api(self,name,params):
  from urllib.parse import urlencode
  if name not in API: raise SafeError('API method outside read-only allowlist')
  return self.request(API[name]+('?' +urlencode(params) if params else ''))
@diagnostics.traced('qrsite','execute')
def execute(action,name=None,params=None):
 params={} if params is None else params
 if not isinstance(params,dict): raise SafeError('params must be an object')
 # SIG002_YES_ONLY_PRICE_COMMAND_V1_20261126: reject no BEFORE initialization/network.
 if action=='call': validate_orgobot(name or '',params)
 if 'page_size' in params and not 1<=int(params['page_size'])<=50: raise SafeError('Interactive page_size must be 1..50')
 c=Client()
 if action=='api': return c.api(name,params)
 init=c.initialize()
 if action=='initialize': return init
 if action=='tools': return {'tools':c.tools()}
 if action=='call': return c.call(name,params)
 raise SafeError('Unknown action')
def main():
 p=argparse.ArgumentParser(); p.add_argument('action',choices=['api','initialize','tools','call']); p.add_argument('name',nargs='?'); p.add_argument('--params',default='{}'); a=p.parse_args()
 try: result={'success':True,'data':execute(a.action,a.name,json.loads(a.params))}
 except SafeError as e:
  result={'success':False,'error':str(e)}
  if hasattr(e,'details'): result['error_meta']=e.details
 except Exception: result={'success':False,'error':'Invalid input or response; details suppressed to protect credentials'}
 print(json.dumps(result,ensure_ascii=False)); return 0 if result['success'] else 1
if __name__=='__main__': raise SystemExit(main())

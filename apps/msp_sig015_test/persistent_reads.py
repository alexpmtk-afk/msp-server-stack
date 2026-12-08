"""Per-worker protected read session; no stock-result cache or mutations."""
import importlib.util,time,json,os,re,sys,subprocess,selectors,hashlib
from pathlib import Path
from contextlib import contextmanager
from typing import Any
try:
    from . import msp_diag as diagnostics
except ImportError:
    import msp_diag as diagnostics

READ_TOOLS=frozenset(('marketplaces_stock_get','marketplaces_stock_fbo_get','stocks_1c','marketplaces_dimensions_preview'))
CLIENT=Path('/home/hermes/.hermes/plugins/qrsite/client.py')
ENV_KEYS=('MSP_DIAG_OPERATION_ID','MSP_DIAG_PARENT_ID','MSP_DIAG_SIGNAL_ID','MSP_DIAG_SKU','MSP_DIAG_ATTEMPT','MSP_DIAG_OPERATION_KEY')
MAX_FRAME=16*1024*1024


def protected_client(*,stock_budget=False):
    lane_installer=None
    if stock_budget:
        try:from .stock_read_budget import LEGACY_CLIENT_SHA256,install_lane as lane_installer
        except ImportError:from stock_read_budget import LEGACY_CLIENT_SHA256,install_lane as lane_installer
        if hashlib.sha256(CLIENT.read_bytes()).hexdigest()!=LEGACY_CLIENT_SHA256:raise RuntimeError('Unreviewed MCP limiter: stock lane is not permitted')
    spec=importlib.util.spec_from_file_location('_sig015_protected_read_client',CLIENT)
    if spec is None or spec.loader is None:raise RuntimeError('Protected MCP client unavailable')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    client=module.Client()
    if lane_installer is not None:lane_installer(module,client)
    return client


class Broker:
    def __init__(self,client_factory=protected_client,clock=time.monotonic,ttl=300):
        self.factory=client_factory;self.clock=clock;self.ttl=ttl
        self.client: Any=None;self.original_tools=None;self.snapshot=None;self.fetched_at=0.0
        self.stats=dict(reads=0,initializations=0,metadata_fetches=0,failures=0)

    def close(self):
        if self.client is not None and self.original_tools is not None:self.client.tools=self.original_tools
        self.client=None;self.original_tools=None;self.snapshot=None;self.fetched_at=0.0

    def tools(self):
        if self.snapshot is None or self.clock()-self.fetched_at>=self.ttl:
            if self.original_tools is None:raise RuntimeError('Read client is not initialized')
            self.snapshot=self.original_tools();self.fetched_at=self.clock();self.stats['metadata_fetches']+=1
        return self.snapshot

    def read(self,name,params):
        if name not in READ_TOOLS:raise ValueError('Method outside read-only transport')
        if not isinstance(params,dict):raise ValueError('Read arguments must be an object')
        if 'page_size' in params and (type(params['page_size']) is not int or not 1<=params['page_size']<=50):raise ValueError('Interactive page size outside existing limit')
        self.stats['reads']+=1
        try:
            if self.client is None:
                self.client=self.factory();self.client.initialize();self.stats['initializations']+=1
                self.original_tools=self.client.tools;self.client.tools=self.tools
            tools={t['name']:t for t in self.tools()}
            tool=tools.get(name)
            if not tool or tool.get('annotations',{}).get('readOnlyHint') is not True:raise PermissionError('Read-only method not granted')
            schema=tool.get('inputSchema')
            if not isinstance(schema,dict) or not schema:raise ValueError('Read schema unavailable')
            import jsonschema
            jsonschema.validate(params,schema,format_checker=jsonschema.FormatChecker())
            return self.client.call(name,params)
        except Exception:
            self.stats['failures']+=1;self.close();raise


def safe_error(exc):
    match=re.match(r'^QRsite\s+(?:HTTP\s*)?([45]\d{2})\b',str(exc))
    if match:return 'MCP read failed HTTP'+match[1]
    return 'MCP read unavailable: '+type(exc).__name__


@contextmanager
def request_context(values):
    previous={k:os.environ.get(k) for k in ENV_KEYS}
    try:
        for key in ENV_KEYS:
            value=values.get(key)
            if isinstance(value,str) and len(value)<=512:os.environ[key]=value
            else:os.environ.pop(key,None)
        yield
    finally:
        for key,value in previous.items():
            if value is None:os.environ.pop(key,None)
            else:os.environ[key]=value


def serve(*,broker=None,source=None,target=None):
    broker=broker or Broker();source=source or sys.stdin;target=target or sys.stdout
    try:
        while True:
            line=source.readline(16385)
            if not line:break
            identity=None
            try:
                if len(line)>16384 or not line.endswith('\n'):raise ValueError('Invalid request frame')
                request=json.loads(line);identity=request['id']
                if type(identity) is not int or identity<=0:raise ValueError('Invalid request identity')
                with request_context(request.get('context',{})):
                    with diagnostics.span('sig015','persistent_read_request',dict(tool=request['name'],**diagnostics.clean(request.get('params',{})))):
                        value=broker.read(request['name'],request['params'])
                reply=dict(id=identity,ok=True,result=value,stats=dict(broker.stats))
            except Exception as exc:reply=dict(id=identity,ok=False,error=safe_error(exc),stats=dict(broker.stats))
            encoded=json.dumps(reply,ensure_ascii=False,allow_nan=False)
            if len(encoded.encode())>MAX_FRAME:encoded=json.dumps(dict(id=identity,ok=False,error='MCP read response too large',stats=dict(broker.stats)))
            target.write(encoded+'\n');target.flush()
    finally:broker.close()


class PipeReads:
    """One serial read-only child per existing worker; credentials stay in child."""
    def __init__(self,*,command=None,timeout:float=110,stock_budget=False):
        self.command=command or [sys.executable,str(Path(__file__).resolve()),'--broker']
        if stock_budget and command is None:self.command.append('--stock-budget')
        self.timeout=timeout;self.process:Any=None;self.buffer=b'';self.ident=0
        self.stats:dict[str,Any]=dict(process_starts=0,requests=0,last_child={})

    def close(self):
        process=self.process;self.process=None;self.buffer=b''
        if process is None:return
        try:
            if process.stdin:process.stdin.close()
            if process.poll() is None:process.terminate()
            try:process.wait(timeout=2)
            except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)
        finally:
            if process.stdout:process.stdout.close()

    def __enter__(self):return self
    def __exit__(self,*args):self.close()

    def __call__(self,name,params):
        if name not in READ_TOOLS:raise ValueError('Method outside read-only transport')
        if not isinstance(params,dict):raise ValueError('Read arguments must be an object')
        self.ident+=1
        message=json.dumps(dict(id=self.ident,name=name,params=params,context=diagnostics.child_env()),ensure_ascii=False,allow_nan=False).encode()+b'\n'
        if len(message)>16384:raise ValueError('Read arguments too large')
        deadline=time.monotonic()+self.timeout
        try:
            if self.process is None:
                self.process=subprocess.Popen(self.command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,bufsize=0,env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1'))
                self.stats['process_starts']+=1
            process=self.process
            if process.stdin is None or process.stdout is None:raise RuntimeError('Read pipe unavailable')
            pending=memoryview(message)
            while pending:
                sent=process.stdin.write(pending)
                if not sent:raise RuntimeError('Read pipe closed')
                pending=pending[sent:]
            self.stats['requests']+=1
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout,selectors.EVENT_READ)
                while b'\n' not in self.buffer:
                    left=deadline-time.monotonic()
                    if left<=0 or not selector.select(left):raise TimeoutError('Read deadline exceeded')
                    chunk=os.read(process.stdout.fileno(),65536)
                    if not chunk:raise RuntimeError('Read child exited')
                    self.buffer+=chunk
                    if len(self.buffer)>MAX_FRAME:raise ValueError('Read frame too large')
            line,self.buffer=self.buffer.split(b'\n',1);reply=json.loads(line)
            if type(reply.get('id')) is not int or reply['id']!=self.ident:raise ValueError('Read response identity mismatch')
            self.stats['last_child']=reply.get('stats',{})
            if reply.get('ok') is not True:
                error=reply.get('error','')
                match=re.fullmatch(r'MCP read failed HTTP([45]\d{2})',error)
                raise RuntimeError('MCP read failed HTTP'+match[1] if match else 'MCP read unavailable')
            return reply['result']
        except Exception as exc:
            self.close()
            if isinstance(exc,RuntimeError) and re.fullmatch(r'MCP read failed HTTP[45]\d{2}',str(exc)):raise
            raise RuntimeError('MCP read unavailable: '+type(exc).__name__) from None


if __name__=='__main__':
    if sys.argv[1:] not in (['--broker'],['--broker','--stock-budget']):raise SystemExit('Read broker requires --broker')
    serve(broker=Broker(client_factory=lambda:protected_client(stock_budget=True)) if '--stock-budget' in sys.argv else None)

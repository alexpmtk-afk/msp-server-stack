"""A separate bounded stock lane; the original shared 10/min lane is untouched."""
import os,json,time,math,stat,fcntl,uuid,re
from pathlib import Path
try:from . import msp_diag as diagnostics
except ImportError:import msp_diag as diagnostics

STOCK_TOOLS=frozenset(('stocks_1c','marketplaces_stock_get','marketplaces_stock_fbo_get'))
LIMIT=20
WINDOW=60.1
GAP=3.05
LEGACY_CLIENT_SHA256='4c36ce94d76d3e927055085c413e3ce251a4d4719fd547e603eb389a5dc57c3e'


def documented_stock_lane(tool):
    if tool.get('name') not in STOCK_TOOLS or tool.get('annotations',{}).get('readOnlyHint') is not True:return False
    limits=re.search(r'Лимит:\s*до\s+(\d+)\s+запросов за любую секунду и до\s+(\d+)\s+за любые\s+60\s+секунд',tool.get('description',''))
    return bool(limits and int(limits[1])>=2 and int(limits[2])>=30)


def install_lane(module,client,*,budget=None):
    """Only this loaded client instance changes; legacy callers keep their lane."""
    budget=budget or StockReadBudget();legacy=module.pace;original=client.rpc;selected=[False]
    def pace():
        return budget.acquire() if selected[0] else legacy()
    def rpc(method,params=None,notification=False):
        use_stock=False
        if method=='tools/call' and isinstance(params,dict) and params.get('name') in STOCK_TOOLS:
            matches=[t for t in client.tools() if t.get('name')==params['name']]
            use_stock=len(matches)==1 and documented_stock_lane(matches[0])
        previous=selected[0];selected[0]=use_stock
        try:return original(method,params,notification=notification)
        finally:selected[0]=previous
    module.pace=pace;client.rpc=rpc


def secure(fd):
    info=os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077 or info.st_nlink!=1:raise PermissionError('Invalid stock budget file protection')


class StockReadBudget:
    def __init__(self,*,folder=None,clock=time.time,sleep=time.sleep):
        home=Path(os.environ.get('HERMES_HOME',str(Path.home()/'.hermes')))
        self.folder=Path(folder) if folder is not None else home/'qrsite'
        self.clock=clock;self.sleep=sleep

    @diagnostics.traced('qrsite','rate_limit_wait')
    def acquire(self):
        self.folder.mkdir(mode=0o700,parents=True,exist_ok=True)
        lock=self.folder/'sig015-stock-rate.lock';state=self.folder/'sig015-stock-rate.json'
        try:fd=os.open(lock,os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600);created=True
        except FileExistsError:fd=os.open(lock,os.O_RDWR|os.O_NOFOLLOW);created=False
        with os.fdopen(fd,'r+') as handle:
            secure(handle.fileno());fcntl.flock(handle,fcntl.LOCK_EX)
            try:
                saved=os.open(state,os.O_RDONLY|os.O_NOFOLLOW)
            except FileNotFoundError:
                if not created:raise RuntimeError('Stock budget state missing; no reset permitted') from None
                history=[]
            else:
                with os.fdopen(saved) as source:
                    secure(source.fileno());raw=source.read(4097)
                    if len(raw)>4096:raise ValueError('Stock budget state too large')
                    history=json.loads(raw)
            if not isinstance(history,list) or len(history)>LIMIT or any(type(t) not in (int,float) or not math.isfinite(t) for t in history) or history!=sorted(history):raise ValueError('Invalid stock budget state')
            while True:
                now=self.clock()
                if history and history[-1]>now+5:raise RuntimeError('Stock budget clock moved backwards')
                history=[t for t in history if t>now-WINDOW]
                delay=max(0,history[-1]+GAP-now if history else 0,history[0]+WINDOW-now if len(history)>=LIMIT else 0)
                if delay<=0:break
                self.sleep(delay)
            history.append(self.clock())
            temporary=self.folder/('sig015-stock-rate.'+uuid.uuid4().hex+'.new')
            try:
                output=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
                with os.fdopen(output,'w') as target:
                    json.dump(history,target);target.flush();os.fsync(target.fileno())
                os.replace(temporary,state)
                directory=os.open(self.folder,os.O_RDONLY|os.O_DIRECTORY)
                try:os.fsync(directory)
                finally:os.close(directory)
            finally:temporary.unlink(missing_ok=True)

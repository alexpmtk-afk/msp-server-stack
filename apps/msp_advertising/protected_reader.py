"""Root-only fixed WB read broker. Activated by one owner-only Unix socket."""
import datetime as dt
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import signal
import shutil
import socket
import stat
import struct
import sys
import time
import uuid
from zoneinfo import ZoneInfo

MSK=ZoneInfo('Europe/Moscow')
UID=1001
SOCKET='/run/msp-wb-advertising-reader.sock'
STATE=Path('/var/lib/msp-wb-advertising-reader')
CREDENTIALS=Path('/etc/msp-marketplace-reports/cabinets.json')
READS=('campaign','statistics','clusters','costs')
FILES={'protected_reader.py','protected_client.py','diagnostics.py','protected_install.py','msp-wb-advertising-reader.service','msp-wb-advertising-reader.socket','seed.json'}
MAX_CASE=8
MAX_DAY=60
MAX_WIRE=2*1024*1024

def sync_dir(path):
    fd=os.open(path,os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(fd)
    finally:os.close(fd)

def strict_json(raw):
    def pairs(items):
        value={}
        for k,v in items:
            if k in value:raise ValueError('Duplicate key')
            value[k]=v
        return value
    return json.loads(raw,object_pairs_hook=pairs,parse_constant=lambda value:(_ for _ in ()).throw(ValueError('Nonfinite JSON')))

def atomic(path,value):
    raw=json.dumps(value,ensure_ascii=False,allow_nan=False).encode()
    temporary=path.with_name(path.name+'.'+uuid.uuid4().hex+'.pending')
    fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    try:
        os.fchmod(fd,0o600)
        with os.fdopen(fd,'wb',closefd=False) as out:out.write(raw);out.flush()
        os.fsync(fd)
    finally:os.close(fd)
    os.replace(temporary,path)
    parent=os.open(path.parent,os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(parent)
    finally:os.close(parent)
    if path.read_bytes()!=raw:raise OSError('Durable write readback mismatch')

def trusted_bytes(path,*,uid=0,private=False,limit=262144):
    for parent in path.parents:
        info=parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0,uid) or info.st_mode&0o022:raise PermissionError('Untrusted parent')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=uid or info.st_nlink!=1 or info.st_mode&0o022 or info.st_size>limit:raise PermissionError('Untrusted file')
        if private and stat.S_IMODE(info.st_mode)!=0o600:raise PermissionError('Private credential mode required')
        with os.fdopen(fd,'rb',closefd=False) as stream:raw=stream.read(limit+1)
        if len(raw)!=info.st_size:raise ValueError('File changed')
        return raw
    finally:os.close(fd)

def verify_snapshot(root,*,uid=0):
    raw=trusted_bytes(root/'manifest.json',uid=uid)
    manifest=strict_json(raw)
    if set(manifest['files'])!=FILES:raise ValueError('Incomplete payload')
    for name,digest in manifest['files'].items():
        if hashlib.sha256(trusted_bytes(root/name,uid=uid)).hexdigest()!=digest:raise ValueError('Payload drift')
    return hashlib.sha256(raw).hexdigest(),manifest

def load_token(cabinet):
    if cabinet not in ('wb_laser_master','wb_dmitrieva','wb_novokshenov'):raise PermissionError('Cabinet denied')
    data=strict_json(trusted_bytes(CREDENTIALS,private=True))
    row=data.get(cabinet);value=row.get('token') if isinstance(row,dict) else None
    if not isinstance(value,str) or not value or any(char.isspace() for char in value):raise PermissionError('Credential unavailable')
    return value

def module(path):
    spec=importlib.util.spec_from_file_location('protected_wb_diagnostic_sdk',path)
    if spec is None or spec.loader is None:raise ImportError('SDK missing')
    value=importlib.util.module_from_spec(spec);spec.loader.exec_module(value);return value

class Broker:
    def __init__(self,state,sdk,token_provider,*,clock=None,sleep=time.sleep,release,live=False):
        self.state=state;self.sdk=sdk;self.token_provider=token_provider
        self.clock=clock or (lambda:dt.datetime.now(MSK));self.sleep=sleep;self.release=release;self.live=live
        state.mkdir(mode=0o700,exist_ok=True)
        (state/'cases').mkdir(mode=0o700,exist_ok=True)
        sync_dir(state)
    def validate(self,request):
        if not isinstance(request,dict):raise ValueError('Object required')
        if request=={'op':'health'}:return dict(request)
        if set(request)!={'op','day','cabinet','campaign_id','start','end'} or request['op'] not in ('diagnose','probe'):raise PermissionError('Read scope denied')
        today=self.clock().astimezone(MSK).date()
        if request['day']!=today.isoformat():raise ValueError('Current Moscow day required')
        for key in ('start','end'):
            if not isinstance(request[key],str) or dt.date.fromisoformat(request[key]).isoformat()!=request[key]:raise ValueError('Exact dates required')
        self.sdk.request_plan('campaign',request['cabinet'],request['campaign_id'],request['start'],request['end'],today=today)
        return dict(request)
    def envelope(self,**values):
        return dict(protocol=1,release=self.release,source='WB_DIRECT' if self.live else 'SYNTHETIC_OFFLINE',source_verified_live=self.live,mutations=0,**values)
    def quota(self):
        path=self.state/'quota.json'
        return strict_json(path.read_bytes()) if path.exists() else dict(counts_by_day={},next_by_cabinet={},imported={})
    def folder(self,scope):
        return self.state/'cases'/hashlib.sha256(json.dumps(scope,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    def import_seed(self,seed,*,uid=0):
        # Only a pinned, root-owned completed old read may be carried forward.
        scope=seed['scope'];source=Path(seed['path'])
        if source.parent.parent!=Path('/var/lib') or not source.parent.name.startswith('msp-advertising-probe-') or source.name!='result.json':raise PermissionError('Seed path denied')
        raw=trusted_bytes(source,uid=uid,limit=MAX_WIRE)
        if hashlib.sha256(raw).hexdigest()!=seed['sha256']:raise ValueError('Seed drift')
        old=strict_json(raw);analysis=old['analysis']
        if old.get('source')!='WB_DIRECT' or old.get('status')!='READ_RESPONSES_COLLECTED' or old.get('mutations')!=0 or old.get('sender_entries')!=4:raise ValueError('Seed not accepted')
        for key in ('cabinet','campaign_id','start','end'):
            if old[key]!=scope[key]:raise ValueError('Seed identity mismatch')
        stamp=dt.datetime.fromisoformat(old['observed_at'])
        if stamp.tzinfo is None or stamp.astimezone(MSK).date().isoformat()!=scope['day'] or stamp>self.clock():raise ValueError('Seed time mismatch')
        self.sdk.request_plan('campaign',scope['cabinet'],scope['campaign_id'],scope['start'],scope['end'],today=stamp.astimezone(MSK).date())
        if scope['op']!='diagnose' or analysis['cabinet']!=scope['cabinet'] or analysis['campaign_id']!=scope['campaign_id']:raise ValueError('Seed scope mismatch')
        folder=self.folder(scope)
        if folder.exists():raise FileExistsError('Seed attempt exists; reconcile only')
        folder.mkdir(mode=0o700)
        sync_dir(folder.parent)
        atomic(folder/'progress.json',dict(scope=scope,state='IMPORTING_ACCEPTED_SEED',sender_entries=4))
        quota=self.quota()
        if seed['sha256'] in quota['imported']:raise ValueError('Seed already accounted')
        quota['counts_by_day'][scope['day']]=quota['counts_by_day'].get(scope['day'],0)+4
        quota['next_by_cabinet'][scope['cabinet']]=max(quota['next_by_cabinet'].get(scope['cabinet'],0),stamp.timestamp()+21)
        quota['imported'][seed['sha256']]=scope
        atomic(self.state/'quota.json',quota)
        cost=dict(old['cost_history'],reconciled_with_statistics=False,not_added_to_statistics_spend=True)
        metadata_raw=trusted_bytes(source.parent/'campaign.json',uid=uid,limit=MAX_WIRE)
        if hashlib.sha256(metadata_raw).hexdigest()!=seed['metadata_sha256']:raise ValueError('Seed metadata drift')
        advert=strict_json(metadata_raw)['payload']['adverts'][0]
        if advert['advertId']!=scope['campaign_id']:raise ValueError('Seed metadata mismatch')
        value=self.envelope(status='COMPLETE' if analysis['status']!='PARTIAL' else 'PARTIAL',scope=scope,analysis=dict(analysis,cost_history=cost,campaign_status=advert['status']),observed_at=old['observed_at'],sender_entries=4,reused=False,imported_from=seed['path'])
        atomic(folder/'result.json',value)
        atomic(folder/'progress.json',dict(scope=scope,state='IMPORTED_ACCEPTED_SEED',sender_entries=4))
    def handle(self,request,*,peer_uid):
        if peer_uid!=UID:raise PermissionError('Peer denied')
        scope=self.validate(request)
        if scope['op']=='health':return self.envelope(status='READY',provider_calls=0)
        folder=self.folder(scope)
        try:folder.mkdir(mode=0o700)
        except FileExistsError:
            path=folder/'result.json'
            if path.exists():return dict(strict_json(path.read_bytes()),reused=True)
            return self.envelope(status='UNCERTAIN',scope=scope,reused=True,automatic_retry=False)
        sync_dir(folder.parent)
        operations=[];evidence=[]
        def progress(state):atomic(folder/'progress.json',dict(scope=scope,state=state,sender_entries=len(operations),operations=operations,updated_at=self.clock().isoformat()))
        progress('CREATED')
        def claim(plan):
            self.validate(scope)
            if shutil.disk_usage(self.state).free<512*1024*1024:raise OSError('Insufficient evidence disk space')
            if plan['operation'] not in READS or any(plan[k]!=scope[k] for k in ('cabinet','campaign_id','start','end')):raise PermissionError('Provider scope denied')
            if scope['op']=='probe' and plan['operation']!='campaign':raise PermissionError('Probe must be metadata only')
            expected=self.sdk.request_plan(plan['operation'],scope['cabinet'],scope['campaign_id'],scope['start'],scope['end'],plan['requested_skus'],today=self.clock().astimezone(MSK).date())
            if plan!=expected:raise PermissionError('Provider plan drift')
            quota=self.quota();day=scope['day'];cabinet=scope['cabinet']
            if len(operations)>=MAX_CASE or quota['counts_by_day'].get(day,0)>=MAX_DAY:raise PermissionError('Budget exhausted')
            delay=max(0,quota['next_by_cabinet'].get(cabinet,0)-self.clock().timestamp())
            if delay>60:raise PermissionError('Provider cooldown; no automatic retry')
            # Persist admission BEFORE sleeping, credentials or entering HTTP.
            operations.append(plan['operation']);progress('CLAIMED_BEFORE_SEND')
            quota['counts_by_day'][day]=quota['counts_by_day'].get(day,0)+1
            quota['next_by_cabinet'][cabinet]=self.clock().timestamp()+delay+21
            atomic(self.state/'quota.json',quota)
            if delay:self.sleep(delay)
            return True
        def write(record):
            evidence.append(record)
            atomic(folder/('evidence-'+str(len(evidence))+'.json'),record)
        try:
            transport=self.sdk.HTTPSReadTransport(self.token_provider,claim)
            if scope['op']=='probe':
                plan=self.sdk.request_plan('campaign',scope['cabinet'],scope['campaign_id'],scope['start'],scope['end'])
                payload=transport(plan);write(dict(request=plan,payload=payload,validated=False))
                adverts=payload['adverts']
                if payload['next']!='' or len(adverts)!=1 or type(adverts[0].get('advertId')) is not int or adverts[0]['advertId']!=scope['campaign_id']:raise ValueError('Probe identity mismatch')
                analysis=dict(campaign_status=adverts[0]['status'],campaign_skus=[self.sdk.positive(x['nmId']) for x in adverts[0]['nms']])
                status='COMPLETE'
            else:
                analysis=self.sdk.collect(scope['cabinet'],scope['campaign_id'],scope['start'],scope['end'],transport=transport,evidence_writer=write,include_costs=True)
                status='PARTIAL' if analysis['status']=='PARTIAL' else 'COMPLETE'
                advert=evidence[0]['payload']['adverts'][0]
                analysis['campaign_status']=advert['status']
                stats=next(row['payload']['rows'] for row in evidence if row['request']['operation']=='statistics')
                direct={row['date'] for row in stats if row['conversionType']=='direct'}
                cluster_days={day['date'] for row in evidence if row['request']['operation']=='clusters' for item in row['payload']['items'] for day in item.get('dailyStats',[])}
                start=dt.date.fromisoformat(scope['start']);end=dt.date.fromisoformat(scope['end'])
                days={(start+dt.timedelta(days=i)).isoformat() for i in range((end-start).days+1)}
                coverage=dict(missing_direct_days=sorted(days-direct),missing_cluster_days=sorted(days-cluster_days),missing_is_not_zero=True)
                analysis['day_coverage']=coverage
                if coverage['missing_direct_days'] or coverage['missing_cluster_days']:status='PARTIAL'
            value=self.envelope(status=status,scope=scope,analysis=analysis,observed_at=self.clock().isoformat(),sender_entries=len(operations),reused=False)
        except Exception as error:
            value=self.envelope(status='STOPPED_NO_REPLAY',scope=scope,error_type=type(error).__name__,automatic_retry=False,sender_entries=len(operations),observed_at=self.clock().isoformat(),reused=False)
            code=getattr(error,'code',None);delay=getattr(error,'retry_after',None)
            if type(code) is int:value['http_status']=code
            if code==429:
                delay=max(60,delay if isinstance(delay,(int,float)) else 60)
                quota=self.quota();cabinet=scope['cabinet']
                quota['next_by_cabinet'][cabinet]=max(quota['next_by_cabinet'].get(cabinet,0),self.clock().timestamp()+delay)
                atomic(self.state/'quota.json',quota)
                value['retry_after_seconds']=delay
        atomic(folder/'result.json',value);progress(value['status'])
        return value

def serve(broker,listener):
    def deadline(*unused):raise TimeoutError()
    signal.signal(signal.SIGALRM,deadline)
    while True:
        conn,_=listener.accept()
        with conn:
            try:
                uid=struct.unpack('3i',conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))[1]
                if uid!=UID:raise PermissionError('Peer denied')
                conn.settimeout(3);data=b''
                while b'\n' not in data:
                    block=conn.recv(8193-len(data))
                    if not block:raise ValueError('Truncated request')
                    data+=block
                    if len(data)>8192:raise ValueError('Request limit')
                request=strict_json(data)
                signal.alarm(180)
                try:value=broker.handle(request,peer_uid=uid)
                finally:signal.alarm(0)
            except Exception as error:value=broker.envelope(status='DENIED_OR_UNAVAILABLE',error_type=type(error).__name__,automatic_retry=False)
            try:
                raw=json.dumps(value,ensure_ascii=False,allow_nan=False).encode()
                if len(raw)>MAX_WIRE:raw=json.dumps(broker.envelope(status='RESPONSE_LIMIT',automatic_retry=False)).encode()
                conn.settimeout(10);conn.sendall(raw+b'\n')
            except OSError:pass

def main():
    if os.geteuid()!=0:
        print(json.dumps(dict(status='ADMINISTRATOR_REQUIRED',provider_calls=0)));return 2
    try:
        os.umask(0o077)
        if len(sys.argv)!=1 or os.environ.get('LISTEN_PID')!=str(os.getpid()) or os.environ.get('LISTEN_FDS')!='1':raise PermissionError('Systemd socket activation required')
        root=Path(__file__).parent;release,_=verify_snapshot(root)
        info=STATE.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=0 or stat.S_IMODE(info.st_mode)!=0o700:raise PermissionError('Untrusted protected state')
        with (STATE/'service.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            broker=Broker(STATE,module(root/'diagnostics.py'),load_token,release=release,live=True)
            serve(broker,socket.socket(fileno=3))
    except Exception as error:
        print(json.dumps(dict(status='STOPPED_NO_REPLAY',error_type=type(error).__name__)));return 2
    return 0

if __name__=='__main__':raise SystemExit(main())

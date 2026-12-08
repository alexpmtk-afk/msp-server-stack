"""Owner-operated initial install. Refuse existing/partial installs; no sudoers."""
import datetime as dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pwd
import grp
import stat
import subprocess
import sys

BASE='/usr/local/lib/msp-wb-advertising-reader'
STATE='/var/lib/msp-wb-advertising-reader'
PUBLIC='/var/lib/msp-wb-advertising-reader-public'
UNITS=('msp-wb-advertising-reader.service','msp-wb-advertising-reader.socket')
CLAIM='/var/lib/msp-wb-advertising-reader-install.claim'

def load(path):
    s=importlib.util.spec_from_file_location('install_reader_core',path)
    if s is None or s.loader is None:raise ImportError('Reader missing')
    value=importlib.util.module_from_spec(s);s.loader.exec_module(value);return value

def trusted_directory(path,uid):
    for parent in (path,*path.parents):
        info=parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0,uid) or info.st_mode&0o022:raise PermissionError('Untrusted directory')

def initial_bytes(path,uid):
    trusted_directory(path.parent,uid)
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=uid or info.st_nlink!=1 or info.st_mode&0o022 or info.st_size>262144:raise PermissionError('Untrusted program snapshot')
        with os.fdopen(fd,'rb',closefd=False) as stream:raw=stream.read(262145)
        if len(raw)!=info.st_size:raise ValueError('Snapshot changed')
        return raw
    finally:os.close(fd)

def install(source,*,prefix=Path('/'),uid=0,runner=subprocess.run):
    initial_manifest=json.loads(initial_bytes(source/'manifest.json',uid))
    if hashlib.sha256(initial_bytes(source/'protected_reader.py',uid)).hexdigest()!=initial_manifest['files']['protected_reader.py']:raise ValueError('Reader pin mismatch before import')
    reader=load(source/'protected_reader.py');release,manifest=reader.verify_snapshot(source,uid=uid)
    seed=reader.strict_json(reader.trusted_bytes(source/'seed.json',uid=uid))
    if uid==0 and seed.get('enabled') is not True:raise PermissionError('Accepted prior read and target required')
    def target(path):return prefix/path.lstrip('/')
    lib=target(BASE);state=target(STATE);public=target(PUBLIC);claim=target(CLAIM)
    destinations=[lib,state,public,claim,target(reader.SOCKET),target('/etc/systemd/system/sockets.target.wants/'+UNITS[1]),*(target('/etc/systemd/system/'+n) for n in UNITS),*(target('/etc/systemd/system/'+n+'.d') for n in UNITS)]
    # Preflight every target before the first write or supervisor invocation.
    if any(path.exists() or path.is_symlink() for path in destinations):raise FileExistsError('Existing target; no reinstall/replay')
    for path in (lib.parent,state.parent,target('/etc/systemd/system')):
        trusted_directory(path,uid)
    if seed.get('enabled') is True:
        if seed['sdk_sha256']!=manifest['files']['diagnostics.py']:raise ValueError('Accepted parser mismatch')
        seed_path=Path(seed['path'])
        if seed_path.parent.parent!=Path('/var/lib') or not seed_path.parent.name.startswith('msp-advertising-probe-') or seed_path.name!='result.json':raise PermissionError('Seed path denied')
        for path,digest in ((seed_path,seed['sha256']),(seed_path.parent/'campaign.json',seed['metadata_sha256'])):
            if hashlib.sha256(reader.trusted_bytes(path,uid=uid,limit=reader.MAX_WIRE)).hexdigest()!=digest:raise ValueError('Accepted source drift')
    def command(argv,timeout=30):
        value=runner(argv,check=True,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,timeout=timeout)
        return value.stdout.strip()
    if uid==0:
        if pwd.getpwnam('hermes').pw_uid!=1001 or grp.getgrnam('hermes').gr_gid!=1001:raise PermissionError('Owner identity mismatch')
        reader.trusted_bytes(reader.CREDENTIALS,private=True) # Validate locally; never output/store values.
        for name in UNITS:
            if command(['/usr/bin/systemctl','show',name,'--property=LoadState','--value'])!='not-found':raise FileExistsError('Loaded unit exists')
    fd=os.open(claim,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    try:os.write(fd,json.dumps(dict(release=release,state='CLAIMED')).encode());os.fsync(fd)
    finally:os.close(fd)
    reader.sync_dir(claim.parent)
    lib.mkdir(mode=0o755);os.chmod(lib,0o755)
    state.mkdir(mode=0o700);os.chmod(state,0o700)
    public.mkdir(mode=0o750);os.chmod(public,0o750)
    if uid==0:os.chown(public,0,1001)
    for path in (lib.parent,state.parent,public.parent):reader.sync_dir(path)
    receipt=dict(status='INSTALLING',release=release,phase='COPYING',provider_mutations=0,created_at=dt.datetime.now(dt.timezone.utc).isoformat())
    def publish():
        reader.atomic(public/'installation.json',receipt)
        p=public/'installation.json'
        if uid==0:os.chown(p,0,1001)
        os.chmod(p,0o640)
        with p.open('rb') as stream:os.fsync(stream.fileno())
    def copy(path,raw):
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o644)
        try:os.fchmod(fd,0o644);os.write(fd,raw);os.fsync(fd)
        finally:os.close(fd)
        reader.sync_dir(path.parent)
        if reader.trusted_bytes(path,uid=uid)!=raw:raise ValueError('Installed copy differs')
    try:
        publish()
        for name in sorted(reader.FILES|{'manifest.json'}):copy(lib/name,reader.trusted_bytes(source/name,uid=uid))
        reader.verify_snapshot(lib,uid=uid)
        if seed.get('enabled') is True:
            if seed['sdk_sha256']!=manifest['files']['diagnostics.py']:raise ValueError('Accepted parser mismatch')
            broker=reader.Broker(state,reader.module(lib/'diagnostics.py'),reader.load_token,release=release,live=True)
            broker.import_seed(seed,uid=uid)
            receipt['accepted_seed_imported']=True
        receipt.update(phase='WRITING_UNITS');publish()
        for name in UNITS:copy(target('/etc/systemd/system/'+name),reader.trusted_bytes(source/name,uid=uid))
        command(['/usr/bin/systemd-analyze','verify',*(str(target('/etc/systemd/system/'+n)) for n in UNITS)])
        receipt.update(phase='ENABLING_SOCKET');publish()
        command(['/usr/bin/systemctl','daemon-reload'])
        command(['/usr/bin/systemctl','enable','--now',UNITS[1]])
        client=['/usr/sbin/runuser','-u','hermes','--','/usr/bin/python3','-I','-B',str(lib/'protected_client.py')]
        def rpc(mode,extra=()):
            value=json.loads(command(client+[mode,'--release',release,*extra],timeout=220))
            if value.get('protocol')!=1 or value.get('release')!=release or value.get('source_verified_live') is not True or value.get('mutations')!=0:raise ValueError('Runtime client identity unverified')
            return value
        receipt.update(phase='RUNTIME_HEALTH');publish()
        health=rpc('health')
        if health.get('status')!='READY':raise ValueError('Runtime health failed')
        if seed.get('enabled') is True:
            scope=seed['scope']
            # Cached round-trip proves integration without repeating the accepted four reads.
            args=['--day',scope['day'],'--cabinet',scope['cabinet'],'--campaign-id',str(scope['campaign_id']),'--from',scope['start'],'--to',scope['end']]
            today=dt.datetime.now(reader.MSK).date()
            if scope['day']==today.isoformat():
                receipt.update(phase='ACCEPTED_CACHE_ROUNDTRIP');publish()
                cached=rpc('read',args)
                if cached.get('status') not in ('COMPLETE','PARTIAL') or cached.get('reused') is not True or cached.get('scope')!=scope:raise ValueError('Accepted cache roundtrip failed')
                receipt['accepted_cache_roundtrip']=True
            receipt.update(phase='NEW_RUNTIME_METADATA_PROBE');publish()
            # One NEW current-state read, durably keyed independently of the old weekly case.
            end=today-dt.timedelta(days=1);start=end-dt.timedelta(days=6)
            probe_args=['--day',today.isoformat(),'--cabinet',scope['cabinet'],'--campaign-id',str(scope['campaign_id']),'--from',start.isoformat(),'--to',end.isoformat()]
            probe=rpc('probe',probe_args)
            if probe.get('status')!='COMPLETE' or probe.get('sender_entries')!=1:raise ValueError('Runtime provider probe incomplete')
            receipt.update(runtime_provider_probe=dict(status=probe['status'],scope=probe['scope'],observed_at=probe['observed_at'],sender_entries=1,mutations=0),phase='VERIFYING')
        for name in UNITS:command(['/usr/bin/systemctl','is-active','--quiet',name])
        if command(['/usr/bin/systemctl','is-enabled',UNITS[1]])!='enabled':raise ValueError('Socket not enabled')
        pid=int(command(['/usr/bin/systemctl','show',UNITS[0],'--property=MainPID','--value']))
        if pid<1:raise ValueError('Reader not running')
        for name in UNITS:
            if hashlib.sha256(reader.trusted_bytes(target('/etc/systemd/system/'+name),uid=uid)).hexdigest()!=manifest['files'][name]:raise ValueError('Unit readback drift')
        receipt.update(status='PROTECTED_READER_READY' if uid==0 else 'SYNTHETIC_PREFIX_ONLY',phase='FINISHED',main_pid=pid,socket=reader.SOCKET,first_daily_cycle_verified=False,finished_at=dt.datetime.now(dt.timezone.utc).isoformat())
        publish();return receipt
    except Exception as error:
        receipt.update(status='PARTIAL_NO_REPLAY',error_type=type(error).__name__,automatic_retry=False)
        publish();raise

def main():
    if os.geteuid()!=0:
        print(json.dumps(dict(status='ADMINISTRATOR_REQUIRED',provider_calls=0)));return 2
    try:
        if len(sys.argv)!=1:raise ValueError('Arguments denied')
        result=install(Path(__file__).parent)
        print(json.dumps(dict(status=result['status'],release=result['release'],receipt=PUBLIC+'/installation.json',provider_mutations=0)));return 0
    except Exception as error:
        print(json.dumps(dict(status='STOPPED_NO_REPLAY',error_type=type(error).__name__,receipt=PUBLIC+'/installation.json')));return 2

if __name__=='__main__':raise SystemExit(main())

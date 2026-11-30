"""One-time pinned native-identity repair. Never reads token values or re-probes API."""
from datetime import datetime
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

HERE=Path(__file__).resolve().parent
STATE=Path('/var/lib/msp-cabinet-token-checks')
LIB=Path('/usr/local/lib/msp-cabinet-token-checks')
USER=Path('/home/hermes/.local/share/msp/cabinet-token-checks')
UNIT=Path('/etc/systemd/system/msp-cabinet-token-checks.service')
PROBE_UNIT=UNIT.with_name('msp-cabinet-token-native-identity.service')
BACKUP=STATE/'backup-before-native-user-20261130'
RECEIPT=STATE/'native-user-upgrade-20261130.json'
OLD_UNIT='f9d2b77ea225606f25488e405d0d3dc7bb4f4d4e8a8f475c4df7a79417165899'
FILES={'native_user_upgrade.py','identity_probe.py','candidate.service','identity.service'}

def sha(data):return hashlib.sha256(data).hexdigest()

def raw(path,uid=0):
    path=Path(path)
    if uid==0:
        for p in path.parents:
            s=p.lstat()
            if not stat.S_ISDIR(s.st_mode) or s.st_uid!=0 or s.st_mode&0o022:raise ValueError('Untrusted parent')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        s=os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid!=uid or s.st_mode&0o022 or s.st_nlink!=1 or s.st_size>262144:raise ValueError('Untrusted file')
        data=os.read(fd,262145)
        if len(data)>262144:raise ValueError('File bound')
        return data
    finally:os.close(fd)

def create(path,data,mode=0o644):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode)
    try:
        with os.fdopen(fd,'wb',closefd=False) as f:f.write(data);f.flush()
        os.fchmod(fd,mode);os.fsync(fd)
    finally:os.close(fd)
    sync(path.parent)

def sync(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(fd)
    finally:os.close(fd)

def replace(path,data):
    tmp=path.with_name(path.name+'.native-user-new')
    create(tmp,data);os.replace(tmp,path);sync(path.parent)

def run(argv,label):
    began=time.time()
    p=subprocess.run(argv,capture_output=True,timeout=330,env={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin','LANG':'C.UTF-8'})
    if p.returncode:
        if label in ('IDENTITY_PROBE','CACHED_NATIVE_PIPELINE'):
            unit=PROBE_UNIT.name if label=='IDENTITY_PROBE' else UNIT.name
            logs=subprocess.run(['/usr/bin/journalctl','-u',unit,'--since','@'+str(int(began)),'-n','30','--no-pager','-o','cat'],capture_output=True,timeout=20)
            safe=[]
            for line in logs.stdout.decode(errors='replace').splitlines():
                try:item=json.loads(line)
                except ValueError:continue
                if isinstance(item,dict) and item.get('status')=='IDENTITY_CHECK_FAILED':
                    reason=item.get('reason')
                    safe.append({'reason':reason if reason in ('UID_MISMATCH','GID_MISMATCH','NNP_DISABLED','CREDENTIAL_BOUNDARY','PROBE_ERROR') else 'UNKNOWN',
                                 'euid':item.get('euid') if type(item.get('euid')) is int else None,
                                 'egid':item.get('egid') if type(item.get('egid')) is int else None})
            from runtime import atomic
            atomic(STATE/'native-user-errors.json',{'stage':label,'exit_code':p.returncode,'identity_errors':safe},0o644)
        raise RuntimeError(label+'_EXIT_'+str(p.returncode))
    return p.stdout.decode()

def show(unit):
    text=run(['/usr/bin/systemctl','show',unit,'-p','ActiveState','-p','Result','-p','ExecMainStatus','-p','InvocationID'],'READ_UNIT')
    return dict(line.split('=',1) for line in text.splitlines() if '=' in line)

def identities(invocation):
    root=json.loads(raw(STATE/'native-identity-root.json'))
    user=json.loads(raw(USER/'native-identity-user.json',1001))
    for item,uid,readable in ((root,0,True),(user,1001,False)):
        if (item['euid']!=uid or (uid==1001 and item['egid']!=1001) or item['no_new_privileges']!=1 or item['credential_readable'] is not readable
                or item['invocation_id']!=invocation or item['provider_calls']!=0 or item['telegram_calls']!=0):raise ValueError('Native identity acceptance failed')
    return {'root':root,'hermes':user}

def main():
    if os.geteuid()!=0:raise PermissionError('Root-owned repair required')
    os.umask(0o077)
    manifest=json.loads(raw(HERE/'MANIFEST.json'))
    if set(manifest)!=FILES:raise ValueError('Repair manifest coverage')
    for n,h in manifest.items():
        if sha(raw(HERE/n))!=h:raise ValueError('Repair payload drift')
    old_install=raw(STATE/'installation.json');install=json.loads(old_install)
    for n in ('runtime.py','token_checks.py','transport.json','observer.json'):
        if sha(raw(LIB/n))!=install['manifest'][n]:raise ValueError('Installed runtime drift')
    old_unit=raw(UNIT)
    if sha(old_unit)!=OLD_UNIT:raise ValueError('Unexpected current unit')
    if show(UNIT.name)['ActiveState'] not in ('inactive','failed'):raise ValueError('Collector active; do not change')
    for p in (RECEIPT,BACKUP,PROBE_UNIT,LIB/'identity_probe.py'):
        if p.exists() or p.is_symlink():raise ValueError('Existing repair state; reconcile before retry')
    lockfd=os.open(STATE/'native-user-upgrade.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    with os.fdopen(lockfd,'a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        collector=(STATE/'collector.lock').open('a')
        fcntl.flock(collector,fcntl.LOCK_EX|fcntl.LOCK_NB)
        sys.path.insert(0,str(LIB))
        from runtime import atomic,MSK,fingerprint
        now=datetime.now(MSK);day=now.date().isoformat()
        public=STATE/'public'/(day+'.json');ledger=USER/(day+'.json');private=STATE/'private'/(day+'.json')
        cached=False;proof={};entry={}
        if public.exists() and ledger.exists() and private.exists():
            doc=json.loads(raw(public));entry=json.loads(raw(ledger,1001));saved=json.loads(raw(private))
            cached=(doc['day']==day and saved['day']==day and saved['stage']=='COMPLETE' and entry['status']=='SENT'
                    and entry['content_readback'] and entry['signature']==fingerprint(doc)
                    and 0<=(now-datetime.fromisoformat(doc['checked_at'])).total_seconds()<6900)
            if cached:proof={str(p):sha(raw(p,1001 if p==ledger else 0)) for p in (public,ledger,private)}
        BACKUP.mkdir(mode=0o700);sync(BACKUP.parent)
        create(BACKUP/'original.service',old_unit,0o600);create(BACKUP/'installation.json',old_install,0o600)
        assert sha(raw(BACKUP/'original.service'))==OLD_UNIT and raw(BACKUP/'installation.json')==old_install
        record={'status':'NATIVE_REPAIR_STARTED','phase':'BACKUP_VERIFIED','old_unit_sha256':OLD_UNIT,
                'old_installation_sha256':sha(old_install),'cached_acceptance_eligible':cached,'saved_data_sha256':proof,
                'first_future_calendar_observed':False,'new_provider_requests':0,'new_telegram_messages':0}
        atomic(RECEIPT,record,0o644)
        candidate=raw(HERE/'candidate.service');probe=raw(HERE/'identity.service')
        create(LIB/'identity_probe.py',raw(HERE/'identity_probe.py'))
        create(PROBE_UNIT,probe)
        collector.close()  # Must release the actual collector lock before starting any unit.
        changed=False
        try:
            record['phase']='IDENTITY_SANDBOX_PROBE';atomic(RECEIPT,record,0o644)
            run(['/usr/bin/systemd-analyze','verify',str(PROBE_UNIT)],'VERIFY_PROBE_UNIT')
            run(['/usr/bin/systemctl','daemon-reload'],'RELOAD_PROBE')
            run(['/usr/bin/systemctl','start',PROBE_UNIT.name],'IDENTITY_PROBE')
            state=show(PROBE_UNIT.name)
            if state['Result']!='success':raise ValueError('Identity unit failed')
            record['identity_probe']=identities(state['InvocationID'])
            if sha(raw(PROBE_UNIT))!=sha(probe):raise ValueError('Probe unit changed')
            run(['/usr/bin/systemctl','stop',PROBE_UNIT.name],'STOP_OWN_IDENTITY_PROBE')
            PROBE_UNIT.unlink();sync(PROBE_UNIT.parent)
            if sha(raw(UNIT))!=OLD_UNIT or show(UNIT.name)['ActiveState'] not in ('inactive','failed'):raise ValueError('Pre-commit drift')
            replace(UNIT,candidate);changed=True
            record['phase']='NATIVE_UNIT_INSTALLED';record['new_unit_sha256']=sha(candidate);atomic(RECEIPT,record,0o644)
            run(['/usr/bin/systemd-analyze','verify',str(UNIT)],'VERIFY_NATIVE_UNIT')
            run(['/usr/bin/systemctl','daemon-reload'],'RELOAD_NATIVE_UNIT')
            if cached:
                record['phase']='CACHED_NO_NETWORK_ACCEPTANCE';atomic(RECEIPT,record,0o644)
                run(['/usr/bin/systemctl','start',UNIT.name],'CACHED_NATIVE_PIPELINE')
                state=show(UNIT.name)
                if state['Result']!='success' or state['ExecMainStatus']!='0':raise ValueError('Native pipeline not verified')
                record['native_pipeline_identity']=identities(state['InvocationID'])
                for path,h in proof.items():
                    if sha(raw(Path(path),1001 if Path(path)==ledger else 0))!=h:raise ValueError('Saved source/ledger changed')
                record.update(status='NATIVE_USER_PIPELINE_VERIFIED_NO_REPLAY',acceptance_message_id=entry['message_id'],unit=state)
                install.update(status='INSTALLED_DELIVERY_VERIFIED',acceptance={'day':day,'message_id':entry['message_id'],'content_readback':True})
            else:
                record['status']='NATIVE_IDENTITIES_VERIFIED_WAITING_CALENDAR'
            install['manifest']['service']=sha(candidate)
            install['manifest']['identity_probe.py']=sha(raw(LIB/'identity_probe.py'))
            install['native_user_upgrade']=str(RECEIPT)
            atomic(STATE/'installation.json',install,0o644)
            if run(['/usr/bin/systemctl','is-enabled',UNIT.with_suffix('.timer').name],'VERIFY_TIMER_ENABLED').strip()!='enabled':raise ValueError('Timer disabled')
            if run(['/usr/bin/systemctl','is-active',UNIT.with_suffix('.timer').name],'VERIFY_TIMER_ACTIVE').strip()!='active':raise ValueError('Timer inactive')
            record['phase']='VERIFIED';atomic(RECEIPT,record,0o644)
        except Exception as exc:
            record.update(status='NATIVE_REPAIR_FAILED_DO_NOT_REPEAT',error_type=type(exc).__name__)
            if isinstance(exc,RuntimeError) and re.fullmatch(r'[A-Z_]+_EXIT_-?[0-9]+',str(exc)):record['error_code']=str(exc)
            if changed and sha(raw(UNIT))==sha(candidate) and show(UNIT.name)['ActiveState'] in ('inactive','failed'):
                replace(UNIT,old_unit)
                if json.loads(raw(STATE/'installation.json'))==install:replace(STATE/'installation.json',old_install)
                run(['/usr/bin/systemctl','daemon-reload'],'ROLLBACK_UNIT');record['unit_rolled_back']=True
            atomic(RECEIPT,record,0o644)
            raise
        print(json.dumps(record,ensure_ascii=False))

if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(json.dumps({'status':'NATIVE_REPAIR_BLOCKED_DO_NOT_REPEAT','error_type':type(exc).__name__}));sys.exit(1)

"""First install only, from a digest-verified root-owned snapshot. No secret copying."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import pwd
import shutil
import stat
import subprocess
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from runtime import atomic, trusted, STATE, USER_STATE, CONFIG, workload
from token_checks import RULE, MSK, CABINETS

HERE=Path(__file__).resolve().parent
TARGET=CONFIG.parent
UNIT=Path('/etc/systemd/system/msp-cabinet-token-checks.service')
TIMER=UNIT.with_suffix('.timer')
FILES={'install.py','runtime.py','token_checks.py','identity_probe.py','native_user_upgrade.py','test_checks.py','transport.json','service','timer','observer.json'}
DROP=['/usr/bin/setpriv','--reuid=hermes','--regid=hermes','--init-groups','--reset-env']

def verify_payload():
    manifest=trusted(HERE/'MANIFEST.json')
    if set(manifest)!=FILES:raise ValueError('Manifest coverage')
    for name,digest in manifest.items():
        path=HERE/name
        info=path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022 or info.st_nlink!=1:raise ValueError('Payload trust')
        if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:raise ValueError('Payload drift')
    return manifest

def refuse_existing(paths):
    if any(p.exists() or p.is_symlink() for p in paths):raise ValueError('Existing/partial installation; reconcile, never overwrite')

class ChildFailure(RuntimeError):
    def __init__(self, stage, returncode):
        self.stage,self.returncode=stage,returncode
        super().__init__('Installation child failed at '+stage)

def run(argv, *, stage=None):
    stages={'/usr/bin/systemd-analyze':'UNIT_SYNTAX',
            'unittest':'OFFLINE_TESTS','prepare':'PREPARE_NOTIFIER','verify':'VERIFY_DELIVERY',
            'enable':'ENABLE_TIMER','is-enabled':'VERIFY_TIMER_ENABLED','is-active':'VERIFY_TIMER_ACTIVE',
            'daemon-reload':'RELOAD_UNITS','start':'FIRST_CHECK','show':'READ_TIMER'}
    stage=stage or next((label for marker,label in stages.items() if marker in argv),'CHILD_COMMAND')
    try:
        p=subprocess.run(argv,capture_output=True,timeout=320,env={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin','LANG':'C.UTF-8'})
    except subprocess.TimeoutExpired:
        raise ChildFailure(stage,None) from None
    if p.returncode:raise ChildFailure(stage,p.returncode)
    return p.stdout.decode()

def main():
    if os.geteuid()!=0:raise PermissionError('Root-owned installer required')
    os.umask(0o077)
    manifest=verify_payload()
    cfg=trusted(HERE/'transport.json')
    if hashlib.sha256(Path('/usr/bin/python3').resolve().read_bytes()).hexdigest()!=cfg['python_sha256']:raise ValueError('Interpreter drift')
    if hashlib.sha256(Path(cfg['transport_path']).read_bytes()).hexdigest()!=cfg['transport_sha256']:raise ValueError('Telegram helper drift')
    if pwd.getpwnam('hermes').pw_uid!=1001 or not Path('/usr/bin/setpriv').is_file():raise ValueError('Runtime identity')
    # Validate existing source in place. Never copy, chmod, print, hash or rotate keys.
    credentials=trusted(Path('/etc/msp-marketplace-reports/cabinets.json'),private=True)
    if not isinstance(credentials,dict):raise ValueError('Credential mapping unavailable')
    del credentials
    refuse_existing((TARGET,STATE,USER_STATE,UNIT,TIMER,UNIT.with_name(UNIT.name+'.d'),TIMER.with_name(TIMER.name+'.d'),TIMER.parent/'timers.target.wants'/TIMER.name))
    for parent in (TARGET.parent,STATE.parent,UNIT.parent):
        info=parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022:raise ValueError('Target parent trust')
    run(DROP+['/usr/bin/python3','-I','-B','-m','unittest','discover','-s',str(HERE),'-p','test_*.py','-q'])
    for p,mode in ((STATE,0o755),(STATE/'private',0o700),(STATE/'public',0o755),(TARGET,0o755)):
        p.mkdir(mode=mode);p.chmod(mode)
    atomic(STATE/'installation.json',{'rule':RULE,'status':'INSTALLING','manifest':manifest},0o644)
    for name in ('runtime.py','token_checks.py','identity_probe.py','transport.json','observer.json'):
        dest=TARGET/name
        with dest.open('xb') as f:
            os.fchmod(f.fileno(),0o644);f.write((HERE/name).read_bytes());f.flush();os.fsync(f.fileno())
        if hashlib.sha256(dest.read_bytes()).hexdigest()!=manifest[name]:raise ValueError('Copy mismatch')
    for src,dest in (('service',UNIT),('timer',TIMER)):
        with dest.open('xb') as f:
            os.fchmod(f.fileno(),0o644);f.write((HERE/src).read_bytes());f.flush();os.fsync(f.fileno())
    for p in (TARGET,UNIT.parent,STATE.parent):
        fd=os.open(p,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    run(DROP+['/usr/bin/python3','-I','-B',str(TARGET/'runtime.py'),'prepare'])
    workload('DONE')
    run(['/usr/bin/systemd-analyze','verify',str(UNIT),str(TIMER)])
    run(['/usr/bin/systemctl','daemon-reload'])
    run(['/usr/bin/systemctl','enable','--now',TIMER.name])
    if run(['/usr/bin/systemctl','is-enabled',TIMER.name]).strip()!='enabled':raise ValueError('Timer disabled')
    if run(['/usr/bin/systemctl','is-active',TIMER.name]).strip()!='active':raise ValueError('Timer inactive')
    receipt={'rule':RULE,'status':'INSTALLED_WAITING_FIRST_CHECK','manifest':manifest,
             'next_msk':run(['/usr/bin/systemctl','show',TIMER.name,'-p','NextElapseUSecRealtime','--value']).strip(),
             'first_future_calendar_observed':False,'secrets_copied':False}
    atomic(STATE/'installation.json',receipt,0o644)
    run(DROP+['/usr/bin/python3','/home/hermes/workspace/task-visibility/task.py','msp-cabinet-token-checks-service','running','--title','Токены кабинетов WB/Ozon · 06:00 МСК','--status','Установлен, ожидает первой проверки','--unit',UNIT.name,'--system','--observer',str(TARGET/'observer.json'),'--origin-name','Кабинет МП · токены','--summary','Проверять принятие ключей и сроки действия','--stage','Плановый запуск в 06:00 МСК'],stage='REGISTER_TASK')
    # After 06:00 one controlled acceptance, keyed to today; no old-day catch-up.
    if datetime.now(MSK).hour>=6:
        run(['/usr/bin/systemctl','start',UNIT.name])
        accepted=json.loads(run(DROP+['/usr/bin/python3','-I','-B',str(TARGET/'runtime.py'),'verify']))
        receipt.update(status='INSTALLED_DELIVERY_VERIFIED',acceptance=accepted)
        atomic(STATE/'installation.json',receipt,0o644)
    print(json.dumps(receipt,ensure_ascii=False))

if __name__=='__main__':
    try:main()
    except Exception as exc:
        diagnostic={'status':'BLOCKED_OR_PARTIAL_DO_NOT_RETRY','error_type':type(exc).__name__}
        if isinstance(exc,ChildFailure):
            diagnostic.update(stage=exc.stage,exit_code=exc.returncode)
            if STATE.exists() and os.geteuid()==0:
                atomic(STATE/'installation-error.json',diagnostic,0o644)
        print(json.dumps(diagnostic));sys.exit(1)

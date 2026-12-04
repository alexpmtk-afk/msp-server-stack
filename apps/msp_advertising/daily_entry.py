"""Fixed production entry for the approved daily advertising analyzer."""
from datetime import datetime,date
from zoneinfo import ZoneInfo
from pathlib import Path
import json
import os
import sqlite3
import time
import hashlib
import importlib.util
import sys
import subprocess
import argparse
from contextlib import closing
MOSCOW=ZoneInfo('Europe/Moscow')

def guard_day(day,stamp,first_day):
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError('Explicit timezone required')
    local=stamp.astimezone(MOSCOW)
    if day!=local.date().isoformat() or day<first_day or (local.hour,local.minute)<(9,45):
        raise ValueError('Daily analysis is not due; no historical/future catch-up')

def build_launch(day,python,root):
    entry=str(root/'daily_entry.py')
    verify=[python,'-I','-B',entry,'verify','--day',day]
    return [python,'-I','-B','/home/hermes/workspace/task-visibility/run.py',
            'msp-advertising-analysis-'+day,'--title','Анализ рекламы',
            '--origin-name','Анализ рекламы','--summary','Ежедневный контроль рекламных кампаний',
            '--stage','Чтение выбранного месяца и контроль ДРР','--cwd',str(root),
            '--verify-command',json.dumps(verify,ensure_ascii=False),'--',
            python,'-I','-B',entry,'run','--day',day]

def atomic(path,payload):
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    temporary=path.with_suffix('.tmp')
    with temporary.open('w') as stream:
        os.chmod(temporary,0o600)
        json.dump(payload,stream,ensure_ascii=False,allow_nan=False)
        stream.flush();os.fsync(stream.fileno())
    os.replace(temporary,path)
    fd=os.open(path.parent,os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)

def verify_receipt(db,receipt,day):
    value=json.loads(receipt.read_text())
    with closing(sqlite3.connect('file:'+str(db)+'?mode=ro',uri=True)) as c:
        c.execute('PRAGMA query_only=ON')
        row=c.execute('SELECT state,finished_at,result_json FROM advertising_daily_runs WHERE day=?',(day,)).fetchone()
        count=c.execute('SELECT COUNT(*) FROM advertising_daily_observations WHERE day=?',(day,)).fetchone()[0]
    if not row or row[0]!='completed' or not row[1] or json.loads(row[2])!=value or value.get('day')!=day or count<1 or value.get('counts',{}).get('observed')!=count:
        raise ValueError('Daily result is not verified against the shared journal')
    return True

def execute(mode,day,root,clock=None,parts=None):
    clock=clock or (lambda:datetime.now(MOSCOW))
    if parts is None:
        parts=components(root)
    io,daily,google,config=(parts[k] for k in ('io','daily','google','config'))
    if mode=='inspect':
        target=daily.target_month(clock())
        data=google.fetch();google.verify(data,target)
        google.expected=target;google.data=data
        items=google.inventory()
        return {'status':'readonly_verified','month':list(target),'campaigns':len(items),
                'numeric_drr':sum(io.e.number(i.get('drr')) for i in items),
                'google_writes':0,'mcp_calls':0}
    if mode=='verify':
        verified=verify_receipt(io.REGISTRY,root/'runs'/(day+'.json'),day)
        if config.get('daily_report_enabled') is True and day>=config['daily_report_first_day'] and not parts['reporter'].verify_delivery(io.e.Store(io.REGISTRY),day):
            raise ValueError('Daily mini-report delivery is not verified')
        return {'verified':verified}
    guard_day(day,clock(),config['first_day'])
    if mode=='report':
        with closing(sqlite3.connect('file:'+str(io.REGISTRY)+'?mode=ro',uri=True)) as c:
            row=c.execute('SELECT result_json FROM advertising_daily_runs WHERE day=?',(day,)).fetchone()
        if not row or not row[0]:return {'status':'WAITING_ANALYSIS'}
        return send_report(parts,root,json.loads(row[0]),clock)
    worker=daily.DailyWorker(io.e.Store(io.REGISTRY),google,io.pause_campaign,config,clock=clock,resume=parts.get('resume_runner'))
    result=worker.run()
    for _ in range(2):
        if result.get('status')!='busy':break
        time.sleep(20)
        result=worker.run()
    atomic(root/'runs'/(day+'.json'),result)
    if config.get('daily_report_enabled') is True:
        return {**result,'report_delivery':send_report(parts,root,result,clock)}
    return result

def send_report(parts,root,result,clock):
    config=parts['config'];stamp=clock();day=stamp.astimezone(MOSCOW).date().isoformat()
    if config.get('daily_report_enabled') is not True or config.get('enabled') is not True or day<config['daily_report_first_day']:return {'status':'DISABLED'}
    if result.get('status')=='busy':return {'status':'WAITING_ANALYSIS'}
    io=parts['io'];reporter=parts['reporter'];store=io.e.Store(io.REGISTRY)
    existing=store.rows('SELECT key FROM advertising_effects WHERE key=?',(reporter.key(day),))
    report={'day':day} if existing else reporter.build(root,parts['google'],parts['snapshots'],stamp,result)
    factory=parts.get('transport_factory') or (lambda:reporter.default_transport(config['daily_report_transport_sha256']))
    return reporter.publish(root,store,report,factory,atomic)

def verify_manifest(root,base):
    manifest=json.loads((root/'manifest.json').read_text())
    expected={'daily.py','daily_google.py','daily_entry.py','engine.py','settings.json','snapshots.py','daily_report.py','resume.py'}
    if set(manifest['files'])!=expected or set(manifest['base_dependencies'])!={'engine.py','integrations.py','mcp.py','campaign_tools.py'}:
        raise ValueError('Incomplete daily dependency manifest')
    for folder,files in ((root,manifest['files']),(base,manifest['base_dependencies'])):
        for name,digest in files.items():
            path=folder/name
            if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
                raise ValueError('Daily source/dependency drift: '+name)
    if manifest['files']['engine.py']!=manifest['base_dependencies']['engine.py']:
        raise ValueError('Daily and signal pause engine must be identical')
    return manifest

def module(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    if spec is None or spec.loader is None:raise ImportError('Missing daily dependency')
    result=importlib.util.module_from_spec(spec);sys.modules[name]=result
    spec.loader.exec_module(result);return result

def bind_archive(root,google,snapshots,clock=None):
    def save(data,target):
        month=f'{target[0]:04d}-{target[1]:02d}'
        sources=snapshots.collect(data,google.base,analysis_month=month,period_verified=True)
        return snapshots.Archive(root/'snapshots-30d',clock=clock).save(sources,analysis_month=month)
    google.on_verified=save

def components(root):
    base=Path('/home/hermes/.local/share/msp/advertising')
    verify_manifest(root,base)
    config=json.loads((base/'settings.json').read_text())
    local=json.loads((root/'settings.json').read_text())
    if local.get('model_calls_enabled') is not False:
        raise ValueError('Daily model calls must remain disabled')
    if local.get('resume_enabled') is True and (local.get('resume_policy')!='MSP_ADVERTISING_OWNED_RESUME_V1_20261202' or not local.get('resume_authorized_at')):
        raise ValueError('Owned-pause recovery authorization required')
    config['enabled']=config.get('enabled') is True and local.get('enabled') is True
    config['first_day']=local['first_day']
    for name in ('daily_report_enabled','daily_report_first_day','daily_report_transport_sha256'):config[name]=local[name]
    for name in ('resume_enabled','resume_policy','resume_authorized_at'):config[name]=local.get(name)
    io=module('msp_advertising_daily_io',base/'integrations.py')
    daily=module('msp_advertising_daily_core',root/'daily.py')
    google_module=module('msp_advertising_daily_google',root/'daily_google.py')
    google=google_module.PeriodGoogle(io.Google(config['cabinet_blocks']),io)
    snapshots=module('msp_advertising_snapshots',root/'snapshots.py')
    bind_archive(root,google,snapshots)
    reporter=module('msp_advertising_daily_report',root/'daily_report.py')
    parts={'config':config,'io':io,'daily':daily,'google':google,'snapshots':snapshots,'reporter':reporter}
    if config.get('resume_enabled') is True:
        recovery=module('msp_advertising_owned_resume',root/'resume.py')
        adapter=module('msp_advertising_campaign_tools',base/'campaign_tools.py')
        runner=recovery.ResumeRunner(io.e.Store(io.REGISTRY),google,adapter.resume_campaign,config,
                                    budget_root=Path('/home/hermes/.local/share/msp/morning-checks/advertising-probes'),
                                    quality_check=lambda snapshot,day,stamp:reporter.quality([dict(snapshot,status='активна')],day,stamp=stamp))
        parts['resume_runner']=runner.run
    return parts

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=('run','verify','inspect','launch','report'))
    parser.add_argument('--day')
    args=parser.parse_args(argv)
    root=Path(__file__).resolve().parent
    now=datetime.now(MOSCOW);day=args.day or now.date().isoformat()
    if date.fromisoformat(day).isoformat()!=day:raise ValueError('Invalid Moscow day')
    if args.mode=='launch':
        parts=components(root);guard_day(day,now,parts['config']['first_day'])
        return subprocess.run(build_launch(day,sys.executable,root),timeout=30).returncode
    result=execute(args.mode,day,root)
    print(json.dumps(result,ensure_ascii=False,allow_nan=False))
    delivery=result.get('report_delivery')
    if isinstance(delivery,dict) and delivery.get('status') not in (None,'SENT','DISABLED'):return 1
    return 0 if result.get('status') in ('completed','readonly_verified','SENT') or result.get('verified') is True else 1

if __name__=='__main__':
    try:raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({'status':'blocked','error_type':type(exc).__name__},ensure_ascii=False))
        raise SystemExit(1)

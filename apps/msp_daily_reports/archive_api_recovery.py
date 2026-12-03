"""Recover a failed Ozon metric from verified local official reports, never API calls.

CLI accepts only a report date and runs as the sender user in the host namespace.
No archive writes, credentials, provider requests or Telegram operations.
"""
import argparse,copy,csv,hashlib,importlib,importlib.util,io,json,os,pwd,stat,subprocess,sys
from datetime import date,datetime,timedelta,timezone
from pathlib import Path
from zoneinfo import ZoneInfo
try:from .api_metrics import amount,number,ozon_metrics
except ImportError:
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    from api_metrics import amount,number,ozon_metrics

MSK=ZoneInfo('Europe/Moscow')
ROOT=Path('/opt/mcp/data/msp-marketplace-reports')
READER=Path('/var/lib/msp-wb-daily-weekly.934_py03/apps/msp_marketplace_reports')
OUTBOX=Path('/var/lib/msp-finance-notices/outbox')
CABINETS=('ozon_dmitrieva','ozon_novokshenov','ozon_laser_master')
LEGACY_ERROR='OZON_REALIZATION_COMPONENT_CONTROL_UNAVAILABLE'


def instant(value):
    value=datetime.fromisoformat(value) if isinstance(value,str) else value
    if not isinstance(value,datetime) or value.tzinfo is None:raise ValueError('timestamp missing')
    return value


def days(report_day):
    end=date.fromisoformat(report_day)
    if end.isoformat()!=report_day:raise ValueError('invalid report day')
    start=end.replace(day=1)
    return [(start+timedelta(days=i)).isoformat() for i in range((end-start).days+1)]


def trusted(path,owners):
    for p in (path,*path.parents):
        s=p.lstat()
        if stat.S_ISLNK(s.st_mode) or s.st_uid not in owners or s.st_mode&0o022:
            raise ValueError('untrusted archive path')


def archive_reader():
    for name in ('__init__.py','generation_store.py','archive.py'):trusted(READER/name,{0})
    package='_msp_comparison_archive'
    if package not in sys.modules:
        spec=importlib.util.spec_from_file_location(package,READER/'__init__.py',submodule_search_locations=[str(READER)])
        if spec is None or spec.loader is None:raise ValueError('reader unavailable')
        module=importlib.util.module_from_spec(spec);sys.modules[package]=module;spec.loader.exec_module(module)
    return importlib.import_module(package+'.generation_store').read_active


def read_cabinet(cabinet,report_day,now,read_active):
    required=days(report_day);period=report_day[:7];publisher=pwd.getpwnam('msp-reports').pw_uid
    scope=ROOT/'.b7-generations'/'ozon_current_accruals'/cabinet/period
    pointer=scope/'CURRENT.json';trusted(pointer,{0,publisher});before=pointer.read_bytes()
    active=read_active(ROOT,'ozon_current_accruals',cabinet,period)
    if not active:raise ValueError('no active archive')
    leaf=scope/'generations'/active['generation']
    for name in ('generation.json','data.csv','data.csv.meta.json'):trusted(leaf/name,{0,publisher})
    raw=active['files']['data.csv'];meta=json.loads(active['files']['data.csv.meta.json'])
    if len(raw)>32*1024*1024 or meta.get('dataset')!='ozon_current_accruals' or meta.get('cabinet')!=cabinet or meta.get('period')!=period:raise ValueError('archive scope mismatch')
    observed=instant(meta['updated_at_utc'])
    if observed>now or observed.astimezone(MSK).date()!=now.astimezone(MSK).date():raise ValueError('archive not fresh')
    coverage={}
    for day in required:
        path=OUTBOX/('daily-'+day+'.json');trusted(path,{0});receipt_raw=path.read_bytes();receipt=json.loads(receipt_raw)
        if receipt.get('kind')!='daily' or receipt.get('day')!=day:raise ValueError('coverage identity mismatch')
        matches=[i for i in receipt['items'] if i.get('cabinet')==cabinet]
        if len(matches)!=1 or matches[0].get('status')!='VERIFIED' or matches[0].get('start')!=day or matches[0].get('end')!=day or instant(matches[0]['last_checked_at'])>now:raise ValueError('coverage not verified')
        coverage[day]=hashlib.sha256(receipt_raw).hexdigest()
    records=[]
    for row in csv.DictReader(io.StringIO(raw.decode('utf-8-sig')),delimiter=';'):
        r=json.loads(row['_raw_json'])
        if row['cabinet']!=cabinet or row['date']!=r['date'] or row['date'] not in required or str(row['accrual_id'])!=str(r['accrual_id']) or row['currency']!='RUB' or number(row['total_amount'])!=amount(r['total_amount']):raise ValueError('CSV source identity mismatch')
        records.append(r)
    metrics=ozon_metrics(records,required[0],required[-1])
    if pointer.read_bytes()!=before:raise ValueError('archive changed during read')
    return {'realization':metrics['net_realization_including_bonus_and_coinvestment'],'net_payable':metrics['net_accrual_after_all_returned_expenses'],'rows':metrics['rows'],'currency':'RUB','as_of':observed.isoformat(),'generation':active['generation'],'descriptor_sha256':active['manifest_sha256'],'csv_sha256':hashlib.sha256(raw).hexdigest(),'coverage_days':required,'coverage_receipts_sha256':coverage,'all_row_components_equal_total':True}


def apply_archive(snapshot,archive,now):
    result=copy.deepcopy(snapshot);now=instant(now)
    day=snapshot.get('report_date')
    if not day:return result
    required=days(day)
    if snapshot.get('period_from')!=required[0] or snapshot.get('period_to')!=day or archive.get('schema')!=1 or archive.get('host_namespace') is not True or archive.get('report_date')!=day or archive.get('period_from')!=required[0] or archive.get('period_to')!=day:return result
    result['archive_recovery_observation']={'errors':archive.get('errors',{}),'checked_at':now.isoformat()}
    recovered=[]
    for cabinet in CABINETS:
        old=result.get('components',{}).get(cabinet,{})
        fresh=archive.get('components',{}).get(cabinet)
        if not isinstance(fresh,dict) or old.get('errors')!=[LEGACY_ERROR] or old.get('metric_status',{}).get('realization')!='UNAVAILABLE':continue
        try:
            as_of=instant(fresh['as_of'])
            if as_of>now or as_of.astimezone(MSK).date()!=now.astimezone(MSK).date() or fresh['coverage_days']!=required or fresh['currency']!='RUB' or type(fresh['rows']) is not int or fresh['rows']!=old['rows'] or number(fresh['net_payable'])!=number(old['net_payable']):continue
            number(fresh['realization'])
            if not fresh.get('generation') or not fresh.get('csv_sha256') or fresh.get('all_row_components_equal_total') is not True:continue
        except (ValueError,TypeError,KeyError):continue
        old.update(original_errors=list(old['errors']),original_as_of=old.get('as_of'),realization=fresh['realization'],as_of=fresh['as_of'],errors=[],archive_recovery=fresh)
        old['metric_status']['realization']='OK';old['status']='OK' if all(v=='OK' for v in old['metric_status'].values()) else 'PARTIAL';recovered.append(cabinet)
    if recovered:result['archive_recovery']={'source':'verified_official_accrual_archive','recovered':recovered,'computed_at':now.isoformat(),'original_provider':snapshot.get('provider')}
    return result


def recover(snapshot,report_day,now):
    try:
        if not any(isinstance(c,dict) and c.get('errors')==[LEGACY_ERROR] for c in snapshot.get('components',{}).values()):return snapshot
        helper=Path(__file__).resolve()
        command=['/usr/bin/systemd-run','--user','--quiet','--wait','--pipe','--collect','--property=NoNewPrivileges=true','--property=PrivateTmp=no','--property=PrivateUsers=no','--property=TimeoutStartSec=20','--property=MemoryMax=192M',sys.executable,'-I','-B',str(helper),report_day]
        env={'HOME':'/home/hermes','USER':'hermes','PATH':'/usr/bin:/bin','XDG_RUNTIME_DIR':'/run/user/1001','DBUS_SESSION_BUS_ADDRESS':'unix:path=/run/user/1001/bus'}
        done=subprocess.run(command,capture_output=True,text=True,timeout=25,env=env)
        if done.returncode:raise RuntimeError('ARCHIVE_READER_FAILED')
        archive=json.loads(done.stdout)
        return apply_archive(snapshot,archive,now)
    except Exception as exc:
        result=copy.deepcopy(snapshot)
        result['archive_recovery_error']='ARCHIVE_READER_TIMEOUT' if isinstance(exc,subprocess.TimeoutExpired) else 'ARCHIVE_READER_FAILED_'+type(exc).__name__
        return result


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('report_day');args=parser.parse_args()
    now=datetime.now(timezone.utc);required=days(args.report_day)
    if date.fromisoformat(args.report_day)!=now.astimezone(MSK).date()-timedelta(days=1):raise ValueError('not yesterday')
    mappings=[tuple(map(int,line.split())) for line in Path('/proc/self/uid_map').read_text().splitlines()]
    host=any(a==0 and b==0 and c>0 for a,b,c in mappings)
    if not host:raise ValueError('host namespace required')
    reader=archive_reader();out={'schema':1,'report_date':args.report_day,'period_from':required[0],'period_to':args.report_day,'host_namespace':True,'components':{},'errors':{}}
    for cabinet in CABINETS:
        try:out['components'][cabinet]=read_cabinet(cabinet,args.report_day,now,reader)
        except Exception as exc:
            safe={'untrusted archive path','no active archive','archive scope mismatch','archive not fresh','coverage identity mismatch','coverage not verified','CSV source identity mismatch','archive changed during read','timestamp missing'}
            code=str(exc).upper().replace(' ','_') if str(exc) in safe else 'FINANCIAL_OR_ARCHIVE_CONTROL_REJECTED'
            out['errors'][cabinet]={'type':type(exc).__name__,'code':code}
    print(json.dumps(out,ensure_ascii=False))


if __name__=='__main__':main()

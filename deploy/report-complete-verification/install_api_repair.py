"""Root-owned offline Ozon commission repair. No HTTP, credentials or delivery."""
import copy,fcntl,hashlib,importlib.util,json,os,shutil,stat,sys
from datetime import datetime,timedelta,timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo
RELEASE=Path('/var/lib/msp-report-api-release.iv3ij2z2')
BASE=Path('/var/lib/msp-report-api-check')
STAGE=Path(__file__).resolve().parent
OLD_MODULE_SHA='401f9ce7f178d875bb06ffe2c988bacc59108444fcbf61bdbeb099de51270cd8'
COLLECTOR_SHA='102a1784a4ad86369ad5f2fcd75c3086575c1b9ce6dc8a118fffdbe4618a7d3d'
OLD_PUBLIC_SHA='36a633d09abac148086f64e2666a3142991a4a6fedee468549c7fc8afd52e581'
REPORT_DAY='2026-12-03'
CABINETS=('ozon_dmitrieva','ozon_novokshenov','ozon_laser_master')

def sha(raw):return hashlib.sha256(raw).hexdigest()
def trust(path,private=False):
    s=path.lstat()
    if s.st_uid!=0 or stat.S_ISLNK(s.st_mode) or s.st_mode&(0o077 if private else 0o022):raise RuntimeError('UNTRUSTED_PATH')
    if path.is_file() and s.st_nlink!=1:raise RuntimeError('UNTRUSTED_LINK_COUNT')

def checked_file(path):
    for p in (path,*path.parents):trust(p)
    return path.read_bytes()

class CachedClient:
    def __init__(self,workspace):self.workspace=workspace;self.capture_times=[];self.hashes={}
    def send(self,path,body):
        if path!='/v1/finance/accrual/by-day':raise RuntimeError('ENDPOINT_OUTSIDE_SCOPE')
        key=sha(path.encode()+b'\0'+json.dumps(body,sort_keys=True,separators=(',',':')).encode())
        file=self.workspace/(key+'.response.json');trust(file,private=True);raw=file.read_bytes();r=json.loads(raw)
        if r.get('path')!=path or r.get('body')!=body or r.get('status')!=200 or not r.get('received_at'):raise RuntimeError('CACHED_SCOPE_OR_STATUS_INVALID')
        self.capture_times.append(r['received_at']);self.hashes[file.name]=sha(raw)
        return r['status'],r['data']

def recompute(original,capture,factory):
    report=copy.deepcopy(original);proof={}
    for cab in CABINETS:
        old=original['components'][cab];client=factory(cab)
        component=capture(client,original['period_from'],original['period_to'])
        if component['rows']!=old['rows'] or Decimal(component['net_payable'])!=Decimal(old['net_payable']) or component['days_collected']!=old['days_collected'] or max(client.capture_times)!=old['as_of']:raise RuntimeError('ORIGINAL_CAPTURE_CONTROL_MISMATCH')
        if cab!='ozon_laser_master' and component['metric_status']['realization']!='OK':raise RuntimeError('REALIZATION_STILL_UNVERIFIED_'+cab)
        component.update(status='OK' if all(v=='OK' for v in component['metric_status'].values()) else 'PARTIAL',as_of=old['as_of'],original_errors=old.get('errors',[]))
        report['components'][cab]=component;proof[cab]=client.hashes
    needed={k:('net_payable' if k.endswith('laser_master') else 'realization') for k in original['components']}
    if len(needed)!=6 or any(report['components'][k]['metric_status'][v]!='OK' for k,v in needed.items()):raise RuntimeError('REQUIRED_REPORT_METRICS_INCOMPLETE')
    report['status']='OK' if all(c['status']=='OK' for c in report['components'].values()) else 'PARTIAL'
    report['offline_commission_repair']={'source_snapshot_sha256':OLD_PUBLIC_SHA,'recomputed_at':datetime.now(timezone.utc).isoformat(),'response_sha256':proof,'provider_requests':0}
    return report

def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    if spec is None or spec.loader is None:raise RuntimeError('MODULE_SPEC_INVALID')
    module=importlib.util.module_from_spec(spec);sys.modules[name]=module;spec.loader.exec_module(module);return module

def main():
    if os.geteuid()!=0:raise RuntimeError('ROOT_REQUIRED')
    os.umask(0o077)
    for name in ('install.py','api_metrics.py','SHA256SUMS'):checked_file(STAGE/name)
    entries={line.split()[1]:line.split()[0] for line in (STAGE/'SHA256SUMS').read_text().splitlines()}
    if set(entries)!={'install.py','api_metrics.py'}:raise RuntimeError('MANIFEST_SCOPE')
    if any(sha((STAGE/n).read_bytes())!=h for n,h in entries.items()):raise RuntimeError('PAYLOAD_HASH_MISMATCH')
    def no_network(event,args):
        if event in ('socket.connect','socket.bind','socket.getaddrinfo'):raise RuntimeError('NETWORK_FORBIDDEN')
    sys.addaudithook(no_network)
    target=RELEASE/'api_metrics.py';public=BASE/'public'/(REPORT_DAY+'.json');receipt=BASE/'public/commission-repair-20261204.json'
    candidate=(STAGE/'api_metrics.py').read_bytes();current=checked_file(target)
    if receipt.exists():
        done=json.loads(checked_file(receipt))
        if done.get('status')=='INSTALLED' and done['installed_module_sha256']==sha(current)==sha(candidate):print('ALREADY_INSTALLED_NO_REPLAY');return
        raise RuntimeError('PRIOR_REPAIR_REQUIRES_RECONCILIATION')
    if sha(current)!=OLD_MODULE_SHA or sha(checked_file(RELEASE/'collector.py'))!=COLLECTOR_SHA:raise RuntimeError('INSTALLED_SOURCE_DRIFT')
    if (datetime.now(ZoneInfo('Europe/Moscow')).date()-timedelta(days=1)).isoformat()!=REPORT_DAY:raise RuntimeError('REPAIR_DAY_EXPIRED')
    with (BASE/'collector.lock').open('rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        raw=checked_file(public)
        if sha(raw)!=OLD_PUBLIC_SHA:raise RuntimeError('PUBLIC_SNAPSHOT_DRIFT')
        old=json.loads(raw)
        if old.get('report_date')!=REPORT_DAY or old.get('period_to')!=REPORT_DAY or old.get('period_from')!='2026-12-01':raise RuntimeError('PUBLIC_PERIOD_MISMATCH')
        load('api_metrics',STAGE/'api_metrics.py');collector=load('_commission_collector',RELEASE/'collector.py')
        updated=recompute(old,collector.ozon_capture,lambda cab:CachedClient(BASE/'private'/REPORT_DAY/cab))
        repair=BASE/'commission-repair-20261204'
        if repair.exists():raise RuntimeError('EXISTING_REPAIR_BACKUP_REQUIRES_RECONCILIATION')
        repair.mkdir(mode=0o700)
        shutil.copy2(target,repair/'api_metrics.before.py');shutil.copy2(public,repair/'public.before.json')
        latest=BASE/'public/latest.json'
        if latest.exists():shutil.copy2(latest,repair/'latest.before.json')
        collector.atomic_json(receipt,{'status':'INSTALLING','backup':str(repair)},public=True)
        tmp=RELEASE/'.api_metrics.commission-repair.tmp'
        with tmp.open('xb') as f:os.fchmod(f.fileno(),stat.S_IMODE(target.stat().st_mode));os.fchown(f.fileno(),0,target.stat().st_gid);f.write(candidate);f.flush();os.fsync(f.fileno())
        os.replace(tmp,target)
        fd=os.open(RELEASE,os.O_RDONLY|os.O_DIRECTORY);os.fsync(fd);os.close(fd)
        collector.atomic_json(public,updated,public=True)
        if latest.exists() and json.loads(latest.read_text()).get('report_date')==REPORT_DAY:collector.atomic_json(latest,updated,public=True)
        if target.read_bytes()!=candidate or json.loads(public.read_text())!=updated:raise RuntimeError('INSTALL_READBACK_FAILED')
        collector.atomic_json(receipt,{'status':'INSTALLED','report_date':REPORT_DAY,'installed_module_sha256':sha(candidate),'original_snapshot_sha256':OLD_PUBLIC_SHA,'repaired_snapshot_sha256':sha(public.read_bytes()),'required_report_metrics_complete':True,'provider_requests':0,'telegram_sends':0,'archive_writes':0,'backup':str(repair),'updated_at':datetime.now(timezone.utc).isoformat()},public=True)
        print(json.dumps({'status':'INSTALLED','required_report_metrics_complete':True,'provider_requests':0,'telegram_sends':0}))
if __name__=='__main__':
    try:main()
    except Exception as exc:print(json.dumps({'status':'BLOCKED','error_type':type(exc).__name__,'safe_reason':str(exc) if isinstance(exc,RuntimeError) else 'CHECK_FAILED_NO_NETWORK_REPLAY'}));raise SystemExit(2)

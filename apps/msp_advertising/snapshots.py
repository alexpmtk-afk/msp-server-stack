"""Private rolling calendar-day copies of the approved advertising sheets."""
from datetime import datetime,date,timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
import gzip,hashlib,json,os,uuid,fcntl,urllib.parse,urllib.request

MSK=ZoneInfo('Europe/Moscow')
KIND='MSP_ADVERTISING_SNAPSHOTS_30D_V1_20261202'
PRIMARY='1vDdSF-2x1O-qSmOhgyPP6mv-og29sxLDHJbsco5uJ-g'
SECONDARY='1OrcFW5Vz6lEvWKxxekJmBejaqp7BI8xHonHpDp0ubiM'
MAIN=((1533871927,'Общие данные','ID РК','sku (импорт)','юр.лицо'),)
AGG=((401166776,'реклама общий (кампании)','ID кампании','market_article','магазин'),
     (401166777,'распределение факта РК','ID кампании (0 — без активности)',None,None),
     (67985532,'реклама общий',None,'market_article','магазин'),
     (1580982836,'реклама импорт','ID кампании','market_article',None))

def scalar(cell):
    value=cell.get('effectiveValue',{})
    for kind in ('numberValue','stringValue','boolValue'):
        if kind in value:return value[kind]
    return None

def normalise(data,book,specs):
    if data.get('spreadsheetId')!=book:raise ValueError('Snapshot workbook identity mismatch')
    tables=[]
    for ident,title,cid,sku,cabinet in specs:
        found=[s for s in data.get('sheets',[]) if s.get('properties',{}).get('sheetId')==ident and s['properties'].get('title')==title]
        if len(found)!=1 or len(found[0].get('data',[]))!=1:raise ValueError('Snapshot tab missing/duplicated')
        block=found[0]['data'][0]
        if block.get('startRow',0) or block.get('startColumn',0):raise ValueError('Snapshot full A1 range required')
        rows=block.get('rowData',[])
        if not rows:raise ValueError('Snapshot table empty')
        header=[scalar(c) for c in rows[0].get('values',[])]
        for key in (cid,sku,cabinet):
            if key and header.count(key)!=1:raise ValueError('Snapshot identity header missing/duplicated')
        records=[];unknown=0;errors=0
        for number,row in enumerate(rows[1:],2):
            cells=row.get('values',[]);values=[scalar(c) for c in cells]
            values.extend([None]*max(0,len(header)-len(values)))
            errors+=sum('errorValue' in c.get('effectiveValue',{}) for c in cells)
            def at(key):return values[header.index(key)] if key and key in header else None
            identity=at(cid or sku)
            if identity in (None,''):
                unknown+=int(any(v is not None for v in values));continue
            records.append({'row':number,'campaign_id':at(cid),'sku':at(sku),'cabinet':at(cabinet),
                            'all_skus':at('Все артикулы кампании'),'values':values})
        if not records:raise ValueError('Snapshot identity inventory empty')
        tables.append({'sheet_id':ident,'title':title,'headers':header,'records':records,
                       'rows_without_identity':unknown,'formula_error_cells':errors})
    return tables

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

def read_secondary(base):
    # Separate, fixed GET. Never expand the existing pause/status Google writer.
    params={'ranges':["'"+s[1]+"'" for s in AGG],
            'fields':'spreadsheetId,properties(locale,timeZone),sheets(properties(sheetId,title,gridProperties),data(startRow,startColumn,rowMetadata(hiddenByFilter,hiddenByUser),rowData(values(effectiveValue,formattedValue,userEnteredValue))))'}
    url='https://sheets.googleapis.com/v4/spreadsheets/'+SECONDARY+'?'+urllib.parse.urlencode(params,doseq=True)
    request=urllib.request.Request(url,headers=base.readonly_headers(),method='GET')
    with urllib.request.build_opener(NoRedirect()).open(request,timeout=40) as response:
        return json.load(response)

def collect(primary,base,*,analysis_month,period_verified,read=None):
    stamp=datetime.now(MSK).isoformat()
    if primary.get('spreadsheetId')!=PRIMARY:raise ValueError('Primary workbook identity mismatch')
    result={'operational':{'status':'ok','observed_at':stamp,'analysis_month':analysis_month,
             'analysis_period_verified':period_verified,'raw':primary}}
    try:result['operational']['tables']=normalise(primary,PRIMARY,MAIN)
    except ValueError as exc:
        result['operational'].update(status='unavailable',error_type=type(exc).__name__)
    data=None
    try:
        data=(read or read_secondary)(base)
        tables=normalise(data,SECONDARY,AGG)
        result['aggregation']={'status':'ok','observed_at':datetime.now(MSK).isoformat(),'tables':tables,'raw':data,
                               'periods':'all original month headers retained; not daily flows','wb_refresh_time_confirmed':False}
    except Exception as exc:
        result['aggregation']={'status':'unavailable','error_type':type(exc).__name__,'http_code':getattr(exc,'code',None),
                               'observed_at':datetime.now(MSK).isoformat(),'quantities_not_assumed_zero':True}
        if isinstance(data,dict) and data.get('spreadsheetId')==SECONDARY:
            result['aggregation']['raw']=data
    return result

def atomic(path,data):
    path=Path(path)
    if path.is_symlink():raise ValueError('Snapshot symlink refused')
    temp=path.with_name(path.name+'.tmp-'+uuid.uuid4().hex)
    try:
        with temp.open('xb') as f:
            os.chmod(temp,0o600);f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(temp,path)
        fd=os.open(path.parent,os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:
        if temp.exists():temp.unlink()

def encode(value):return json.dumps(value,ensure_ascii=False,allow_nan=False).encode()

class Archive:
    def __init__(self,root,clock=None):
        self.root=Path(root);self.clock=clock or (lambda:datetime.now(MSK))
        if self.root.is_symlink():raise ValueError('Snapshot root symlink refused')
        self.root.mkdir(parents=True,exist_ok=True,mode=0o700)

    def read(self,day):
        if date.fromisoformat(day).isoformat()!=day:raise ValueError('Invalid day')
        p=self.root/(day+'.json.gz')
        if p.is_symlink():raise ValueError('Snapshot symlink refused')
        result=json.loads(gzip.decompress(p.read_bytes()))
        if result.get('kind')!=KIND or result.get('day')!=day:raise ValueError('Snapshot identity mismatch')
        return result

    def save(self,sources,*,analysis_month):
        path=self.root/'archive.lock'
        if path.is_symlink():raise ValueError('Snapshot lock symlink refused')
        with path.open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            return self._save(sources,analysis_month)

    def _save(self,sources,analysis_month):
        stamp=self.clock()
        if stamp.tzinfo is None:raise ValueError('Timezone required')
        stamp=stamp.astimezone(MSK);day=stamp.date()
        value={'kind':KIND,'day':day.isoformat(),'observed_at':stamp.isoformat(),
               'analysis_month':analysis_month,'sources':sources,
               'capture_status':'complete' if sources and all(s.get('status')=='ok' for s in sources.values()) else 'partial',
               'statistics_are_daily_flows':False}
        p=self.root/(day.isoformat()+'.json.gz');data=gzip.compress(encode(value),mtime=0)
        atomic(p,data)
        if self.read(day.isoformat())!=value:raise ValueError('Snapshot readback mismatch')
        cutoff=day-timedelta(days=29)
        for old in self.root.glob('????-??-??.json.gz'):
            old_day=old.name[:-8]
            if date.fromisoformat(old_day)<cutoff:
                self.read(old_day)  # Only this archive's valid day files may be removed.
                old.unlink()
        present=sorted(x.name[:-8] for x in self.root.glob('????-??-??.json.gz') if cutoff.isoformat()<=x.name[:-8]<=day.isoformat())
        result={'kind':KIND,'day':day.isoformat(),'window_from':cutoff.isoformat(),
                'days_present':present,'missing_days':[(cutoff+timedelta(days=i)).isoformat() for i in range(30) if (cutoff+timedelta(days=i)).isoformat() not in present],
                'latest_sha256':hashlib.sha256(data).hexdigest()}
        atomic(self.root/'index.json',encode(result))
        return result

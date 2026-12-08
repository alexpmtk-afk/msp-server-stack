"""Google transport: read one configured book; mutate only gid=0/K1 value.

Read-only audit auth is not modified. A separate short-lived Sheets token is
minted only for an owner-authorized single-cell write, after canEdit admission.
"""
import base64,importlib.util,json,os,re,stat,subprocess,time
from datetime import datetime,date
from pathlib import Path
import urllib.error,urllib.parse,urllib.request
try:
    from .month_guard import MSK,WriteRejected,month
except ImportError:
    from month_guard import MSK,WriteRejected,month

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

class GoogleReadError(RuntimeError):
    def __init__(self,code):
        self.safe_code=code
        super().__init__(code)

class GoogleClient:
    def __init__(self,book):
        if not re.fullmatch(r'[A-Za-z0-9_-]{20,100}',book):raise ValueError('Invalid configured book')
        self.book=book;self.base='https://sheets.googleapis.com/v4/spreadsheets/'+book
        spec=importlib.util.spec_from_file_location('report_google_reader','/home/hermes/.local/share/msp/approved-reports/report_catalog.py')
        if spec is None or spec.loader is None:raise RuntimeError('Approved Google reader unavailable')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        self.reader=module.GoogleReader();self.read_token=self.reader.headers['Authorization']
        self.opener=urllib.request.build_opener(NoRedirect())
    def _http(self,url,*,payload=None,authorization=None):
        if not (url==self.base or url.startswith(self.base+'?') or url.startswith(self.base+'/') or url==self.base+':batchUpdate' or url=='https://oauth2.googleapis.com/token' or url.startswith('https://www.googleapis.com/drive/v3/files/'+self.book+'?')):
            raise ValueError('Endpoint outside configured book')
        headers={'Accept':'application/json','Cache-Control':'no-cache'}
        if authorization:headers['Authorization']=authorization
        raw=None
        if payload is not None:
            if url=='https://oauth2.googleapis.com/token':
                headers['Content-Type']='application/x-www-form-urlencoded';raw=urllib.parse.urlencode(payload).encode()
            else:
                headers['Content-Type']='application/json';raw=json.dumps(payload,ensure_ascii=False).encode()
        req=urllib.request.Request(url,data=raw,headers=headers)
        for attempt in range(2 if payload is None else 1):
            transient=False
            try:
                with self.opener.open(req,timeout=25) as response:
                    data=response.read(2_000_001)
                    if len(data)>2_000_000:raise GoogleReadError('GOOGLE_RESPONSE_TOO_LARGE')
                    return json.loads(data)
            except urllib.error.HTTPError as exc:
                code='GOOGLE_HTTP_'+str(exc.code)
                if payload is not None and exc.code in (400,401,403,404,429):raise WriteRejected(code) from None
                transient=exc.code==408 or 500<=exc.code<=599
            except (TimeoutError,urllib.error.URLError,OSError) as exc:
                reason=getattr(exc,'reason',exc)
                code='GOOGLE_TIMEOUT' if isinstance(reason,TimeoutError) else 'GOOGLE_TRANSPORT'
                transient=True
            except ValueError:
                code='GOOGLE_INVALID_RESPONSE'
            if payload is None and transient and attempt==0:
                time.sleep(0.25)
                continue
            raise GoogleReadError(code) from None
    def get(self,suffix='',params=None):
        url=self.base+suffix
        if params:url+='?'+urllib.parse.urlencode(params,doseq=True)
        return self._http(url,authorization=self.read_token)
    def read_cell(self):
        data=self.get(params={'ranges':"'сводная общая'!K1",'includeGridData':'true','fields':'spreadsheetId,properties(title,timeZone,locale),sheets(properties(sheetId,title),data(rowData(values(userEnteredValue,effectiveValue,formattedValue,dataValidation,userEnteredFormat(numberFormat)))))'})
        if data.get('spreadsheetId')!=self.book or data['properties'].get('title')!='_ЭКОНОМИКА' or data['properties'].get('timeZone')!='Europe/Moscow':raise ValueError('Wrong book')
        tab=next(s for s in data['sheets'] if s['properties']['sheetId']==0)
        if tab['properties']['title']!='сводная общая':raise ValueError('Wrong source tab')
        cell=tab['data'][0]['rowData'][0]['values'][0]
        literal=cell.get('userEnteredValue',{})
        kinds=[kind for kind in ('numberValue','stringValue') if kind in literal]
        if len(kinds)!=1:raise GoogleReadError('K1_NOT_LITERAL_VALUE')
        kind=kinds[0];value=cell.get('effectiveValue',{}).get(kind)
        if value is None or value!=literal[kind]:raise GoogleReadError('K1_NOT_SETTLED')
        locale=data['properties'].get('locale')
        try:parsed=month(value,locale=locale)
        except ValueError:raise GoogleReadError('K1_UNRECOGNIZED_OR_AMBIGUOUS_PERIOD') from None
        validation=cell.get('dataValidation',{})
        if validation.get('condition',{}).get('type') not in ('ONE_OF_RANGE','ONE_OF_LIST') or not validation.get('strict') or not validation.get('showCustomUi'):
            raise GoogleReadError('K1_DROPDOWN_CONTRACT_CHANGED')
        form=cell.get('userEnteredFormat',{}).get('numberFormat',{})
        canonical=value if kind=='numberValue' else (parsed-date(1899,12,30)).days
        return {'serial':canonical,'raw_value':value,'formatted_value':cell.get('formattedValue'),'value_kind':kind,'locale':locale,'validation':validation,'format':form}
    def can_edit(self):
        data=self._http('https://www.googleapis.com/drive/v3/files/'+self.book+'?fields=id,capabilities(canEdit)',authorization=self.read_token)
        return data.get('id')==self.book and data.get('capabilities',{}).get('canEdit') is True
    def allowed_values(self,cell):
        if cell['validation']['condition']['type']=='ONE_OF_LIST':
            values=cell['validation']['condition'].get('values',[])
            if not 1<=len(values)<=400:raise ValueError('Unbounded dropdown list')
            return [v['userEnteredValue'] for v in values]
        values=cell['validation']['condition']['values']
        if len(values)!=1:raise ValueError('Ambiguous dropdown range')
        area=values[0]['userEnteredValue'].lstrip('=')
        match=re.fullmatch(r"'([^']|'')+'!\$?([A-Z]{1,3})\$?(\d{1,5}):\$?([A-Z]{1,3})\$?(\d{1,5})",area)
        if not match or match[2]!=match[4] or not 1<=int(match[5])-int(match[3])+1<=400:raise ValueError('Unbounded dropdown range')
        data=self.get('/values/'+urllib.parse.quote(area,safe=''),{'valueRenderOption':'UNFORMATTED_VALUE','dateTimeRenderOption':'SERIAL_NUMBER'})
        return [v for row in data.get('values',[]) for v in row]
    def _write_token(self):
        key=self.reader.transport.KEY
        fd=os.open(key,os.O_RDONLY|os.O_NOFOLLOW)
        with os.fdopen(fd) as stream:
            info=os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077:raise ValueError('Unsafe credential file')
            credentials=json.load(stream)
        b64=lambda value:base64.urlsafe_b64encode(value).rstrip(b'=').decode()
        seconds=int(time.time())
        claims={'iss':credentials['client_email'],'scope':'https://www.googleapis.com/auth/spreadsheets','aud':'https://oauth2.googleapis.com/token','iat':seconds,'exp':seconds+600}
        signing=(b64(b'{"alg":"RS256","typ":"JWT"}')+'.'+b64(json.dumps(claims,separators=(',',':')).encode())).encode()
        r,w=os.pipe()
        try:
            os.write(w,credentials['private_key'].encode());os.close(w);w=None
            result=subprocess.run(['openssl','dgst','-sha256','-sign','/proc/self/fd/'+str(r)],input=signing,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,pass_fds=(r,),timeout=15,check=True)
        finally:
            os.close(r)
            if w is not None:os.close(w)
        assertion=signing.decode()+'.'+b64(result.stdout)
        return self._http('https://oauth2.googleapis.com/token',payload={'grant_type':'urn:ietf:params:oauth:grant-type:jwt-bearer','assertion':assertion})['access_token']
    def set_month(self,value,before):
        if month(value,locale=before.get('locale'))!=datetime.now(MSK).date().replace(day=1):raise ValueError('Only current month authorized')
        latest=self.read_cell()
        if latest!=before or value not in self.allowed_values(latest):raise ValueError('Selector changed or value outside dropdown')
        if not self.can_edit():raise WriteRejected('NO_EDIT_PERMISSION')
        kind='stringValue' if isinstance(value,str) else 'numberValue'
        payload={'requests':[{'updateCells':{'start':{'sheetId':0,'rowIndex':0,'columnIndex':10},'rows':[{'values':[{'userEnteredValue':{kind:value}}]}],'fields':'userEnteredValue'}}]}
        self._http(self.base+':batchUpdate',payload=payload,authorization='Bearer '+self._write_token())
    def capture(self):
        data=self.get('/values:batchGet',{'ranges':["'сводная общая'!A1:K8","'План-Факт'!A1:D30"],'valueRenderOption':'FORMATTED_VALUE','dateTimeRenderOption':'FORMATTED_STRING'})
        summary,plan=[v.get('values',[]) for v in data['valueRanges']]
        if len(summary)<8 or len(plan)<29:raise ValueError('Incomplete refreshed data')
        cells={'B'+str(i+1):str(plan[i][1]).strip() if i<len(plan) and len(plan[i])>1 else '' for i in range(30)}
        return {'selector':self.read_cell(),'summary':summary,'plan_cells':cells}

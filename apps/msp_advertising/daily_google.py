"""Approved workbook reader with a verified analysis month; no implicit imports."""
from datetime import date
import hashlib
import json
import time
import urllib.parse

IMPORT_ID=2008568058
MONTHS=('янв','фев','мар','апр','май','июн','июл','авг','сен','окт','ноя','дек')

class PeriodError(ValueError):
    pass

class PeriodGoogle:
    def __init__(self, base, io, sleep=time.sleep, on_verified=None):
        self.base,self.io,self.sleep=base,io,sleep
        self.on_verified=on_verified
        self.expected=None
        self.data=None

    def fetch(self):
        params={'ranges':["'Общие данные'","'ТТ_Импорт'!A1:S2"],
                'fields':'spreadsheetId,sheets(properties(sheetId,title),data(startRow,startColumn,rowMetadata(hiddenByFilter,hiddenByUser),rowData(values(effectiveValue,userEnteredValue,formattedValue,dataValidation))))'}
        data=self.base.request('https://sheets.googleapis.com/v4/spreadsheets/'+self.io.BOOK+'?'+urllib.parse.urlencode(params,doseq=True),self.base.readonly_headers())
        if data.get('spreadsheetId')!=self.io.BOOK:
            raise PeriodError('Workbook identity mismatch')
        return data

    def rows(self,data,title,sheet_id):
        tabs=[s for s in data.get('sheets',[]) if s['properties'].get('title')==title and s['properties'].get('sheetId')==sheet_id]
        if len(tabs)!=1 or len(tabs[0].get('data',[]))!=1:
            raise PeriodError('Approved tab identity mismatch')
        block=tabs[0]['data'][0]
        if block.get('startRow',0) or block.get('startColumn',0):
            raise PeriodError('Full named range starting A1 required')
        return block.get('rowData',[])

    @staticmethod
    def at(rows,row,col):
        values=rows[row].get('values',[]) if row<len(rows) else []
        return values[col] if col<len(values) else {}

    def serial(self,target):
        return (date(target[0],target[1],1)-date(1899,12,30)).days

    def control(self,cell):
        if 'errorValue' in cell.get('effectiveValue',{}):
            raise PeriodError('Period control contains a Sheets error')
        return self.io.effective(cell)

    def verify(self,data,target):
        rows=self.rows(data,self.io.TAB,self.io.SHEET_ID)
        tt=self.rows(data,'ТТ_Импорт',IMPORT_ID)
        serial=self.serial(target)
        value=self.control(self.at(rows,0,18))
        if type(value) not in (int,float) or value!=serial:
            raise PeriodError('S1 is not the selected analysis month')
        control=self.control(self.at(tt,0,6))
        override=self.control(self.at(tt,1,6))
        if control!=serial or (override not in (None,'') and override!=serial):
            raise PeriodError('Import month override/control differs from S1')
        prefix=MONTHS[target[1]-1]+'-'+str(target[0])[-2:]
        for column,suffix in ((3,' Затраты, ₽.'),(4,' Заказов на сумму, ₽.'),(12,' Затраты, ₽.'),(13,' Заказов на сумму, ₽.')):
            if self.io.effective(self.at(tt,0,column))!=prefix+suffix:
                raise PeriodError('Imported statistics month not settled')
        return rows

    def prepare_period(self,target,store,run_key):
        self.expected=tuple(target)
        data=self.fetch()
        rows=self.rows(data,self.io.TAB,self.io.SHEET_ID)
        tt=self.rows(data,'ТТ_Импорт',IMPORT_ID)
        serial=self.serial(target)
        override=self.control(self.at(tt,1,6))
        if override not in (None,'',serial):
            raise PeriodError('Import month override differs; G2 is not writable by analyzer')
        current=self.control(self.at(rows,0,18))
        if current!=serial:
            if store.rows("SELECT key FROM advertising_effects WHERE kind='google_period' AND state<>'verified'"):
                raise PeriodError('Previous S1 write is unresolved; new date cannot authorize a repeat')
            writer_headers=self.base.write_headers()
            permission=self.base.request('https://www.googleapis.com/drive/v3/files/'+self.io.BOOK+'?fields=id,capabilities(canEdit)',self.base.readonly_headers())
            if permission.get('id')!=self.io.BOOK or permission.get('capabilities',{}).get('canEdit') is not True:
                raise PeriodError('S1 editor permission not confirmed')
            fresh=self.fetch()
            rows=self.rows(fresh,self.io.TAB,self.io.SHEET_ID)
            tt=self.rows(fresh,'ТТ_Импорт',IMPORT_ID)
            if self.control(self.at(rows,0,18))!=current or self.control(self.at(tt,0,6))!=current:
                raise PeriodError('Period controls changed before S1 write')
            if self.control(self.at(tt,1,6)) not in (None,'',serial):
                raise PeriodError('Import month override changed before S1 write')
            selector=self.at(rows,0,18)
            condition=selector.get('dataValidation',{}).get('condition',{})
            allowed=[self.io.effective(self.at(rows,i,18)) for i in (1,2)]
            if condition!={'type':'ONE_OF_RANGE','values':[{'userEnteredValue':"='Общие данные'!$S$2:$S$3"}]} or serial not in allowed:
                raise PeriodError('Target month is not an approved S1 dropdown option')
            key='daily-month:'+str(run_key)
            if not store.claim(key,'google_period'):
                raise PeriodError('Previous S1 write is unresolved; readonly reconciliation required')
            body={'requests':[{'updateCells':{'range':{'sheetId':self.io.SHEET_ID,'startRowIndex':0,'endRowIndex':1,'startColumnIndex':18,'endColumnIndex':19},'rows':[{'values':[{'userEnteredValue':{'numberValue':serial}}]}],'fields':'userEnteredValue'}}]}
            try:
                response=self.base.request('https://sheets.googleapis.com/v4/spreadsheets/'+self.io.BOOK+':batchUpdate',writer_headers,body)
                store.receipt(key,'sent',{'before':current,'target':serial,'raw':response})
            except Exception as exc:
                store.receipt(key,'unknown',{'error_type':type(exc).__name__,'before':current,'target':serial})
            # Even after a lost response only reads follow; never resend S1.
        previous=None
        failure=None
        for attempt in range(5):
            data=self.fetch()
            try:
                self.verify(data,target)
            except PeriodError as exc:
                failure=exc;previous=None;self.sleep(3);continue
            digest=hashlib.sha256(json.dumps(data,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
            if digest==previous:
                self.data=data
                receipt={'month':f'{target[0]:04d}-{target[1]:02d}','stable':True,'fingerprint':digest,'observed_at':self.io.e.now()}
                store.event(None,None,None,'daily_period_verified',dict(receipt,run_key=run_key))
                if current!=serial:
                    store.receipt('daily-month:'+str(run_key),'verified',receipt)
                if self.on_verified is not None:
                    receipt['snapshot_30d']=self.on_verified(self.data,self.expected)
                return receipt
            previous=digest
            self.sleep(3)
        raise PeriodError(str(failure) if failure else 'Advertising inputs did not settle')

    def inventory(self):
        if self.expected is None or self.data is None:
            raise PeriodError('Analysis month has not been verified')
        rows=self.verify(self.data,self.expected)
        header=[self.io.effective(c) for c in rows[0].get('values',[])]
        if header.count(self.io.HEADERS['campaign_id'])!=1:
            raise PeriodError('Campaign identity header missing/duplicated')
        index=header.index(self.io.HEADERS['campaign_id'])
        ids=[]
        for r in rows[1:]:
            values=r.get('values',[])
            value=self.io.effective(values[index]) if index<len(values) else None
            if value in (None,''):
                continue
            if type(value) not in (int,float) or value!=int(value) or not 1<=value<=9007199254740991:
                raise PeriodError('Invalid campaign identifier in inventory')
            ids.append(int(value))
        if not ids or len(ids)!=len(set(ids)):
            raise PeriodError('Empty/duplicate campaign inventory')
        return [self.io.extract_row(self.data,cid,self.base.cabinet_blocks) for cid in ids]

    def snapshot(self,campaign_id):
        if self.expected is None:
            raise PeriodError('Analysis month has not been verified')
        previous=hashlib.sha256(json.dumps(self.data,ensure_ascii=False,sort_keys=True).encode()).hexdigest() if self.data is not None else None
        for attempt in range(5):
            data=self.fetch();self.verify(data,self.expected)
            digest=hashlib.sha256(json.dumps(data,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
            if digest==previous:
                self.data=data
                return self.io.extract_row(data,campaign_id,self.base.cabinet_blocks)
            previous=digest;self.sleep(3)
        raise PeriodError('Candidate inputs did not settle; no campaign action permitted')

    def apply(self,campaign_id,expected):
        headers=self.base.write_headers()
        permission=self.base.request('https://www.googleapis.com/drive/v3/files/'+self.io.BOOK+'?fields=id,capabilities(canEdit)',self.base.readonly_headers())
        if permission.get('id')!=self.io.BOOK or permission.get('capabilities',{}).get('canEdit') is not True:
            raise PeriodError('Google editor permission not confirmed')
        # This is the final relocation read AFTER credential/permission work.
        current=self.snapshot(campaign_id)
        if current['cabinet']!=expected['cabinet'] or current['expected_blockid']!=expected['expected_blockid']:
            raise PeriodError('Campaign identity changed before status write')
        if current['status']==self.io.e.PAUSED:
            return {'already_equal':True,'readback':current}
        if current['status'] not in self.io.e.ACTIVE:
            raise PeriodError('Campaign status changed before status write')
        row,column=current['row']-1,current['status_column']
        body={'requests':[{'updateCells':{'range':{'sheetId':self.io.SHEET_ID,'startRowIndex':row,'endRowIndex':row+1,'startColumnIndex':column,'endColumnIndex':column+1},'rows':[{'values':[{'userEnteredValue':{'stringValue':self.io.e.PAUSED}}]}],'fields':'userEnteredValue'}}]}
        return self.base.request('https://sheets.googleapis.com/v4/spreadsheets/'+self.io.BOOK+':batchUpdate',headers,body)

    def apply_resume(self,campaign_id,expected,target):
        if target not in self.io.e.ACTIVE:
            raise PeriodError('Original active mode required for resume status')
        headers=self.base.write_headers()
        permission=self.base.request('https://www.googleapis.com/drive/v3/files/'+self.io.BOOK+'?fields=id,capabilities(canEdit)',self.base.readonly_headers())
        if permission.get('id')!=self.io.BOOK or permission.get('capabilities',{}).get('canEdit') is not True:
            raise PeriodError('Google editor permission not confirmed')
        current=self.snapshot(campaign_id)
        for key in ('campaign_id','cabinet','expected_blockid','sku','analysis_month','resume_controls'):
            if current.get(key)!=expected.get(key):
                raise PeriodError('Campaign identity/manual controls changed before resume status write')
        if current['status']==target:
            return {'already_equal':True,'readback':current}
        if current['status']!=self.io.e.PAUSED:
            raise PeriodError('Manual campaign status changed; no overwrite')
        row,column=current['row']-1,current['status_column']
        body={'requests':[{'updateCells':{'range':{'sheetId':self.io.SHEET_ID,'startRowIndex':row,'endRowIndex':row+1,'startColumnIndex':column,'endColumnIndex':column+1},'rows':[{'values':[{'userEnteredValue':{'stringValue':target}}]}],'fields':'userEnteredValue'}}]}
        return self.base.request('https://sheets.googleapis.com/v4/spreadsheets/'+self.io.BOOK+':batchUpdate',headers,body)

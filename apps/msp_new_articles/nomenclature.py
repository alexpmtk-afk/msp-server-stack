"""Four-field nomenclature import, conservative formula extension, no autonomous writes."""
import hashlib
import json
import re
import time
import fcntl
from datetime import datetime,timezone
from typing import Any

TAB = 'Номенклатура с категориями'
SHEET = 77147754
PREFIX = 'mspnewnom:'
MAPPING = {'marketplace':'МП','store':'Магазин','article':'Артикул наш','sku':'Артикул МП'}
REQUIRED_FORMULAS = ('артикул чистый', 'Название')


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True).encode()).hexdigest()


def get(row, col):
    return row[col] if col < len(row) else ''


def occupied(value):return value is not None and value!=''


def headers(rows):
    if not rows:
        raise ValueError('Missing nomenclature headers')
    result = {}
    for key in (*MAPPING.values(), *REQUIRED_FORMULAS):
        matches = [i for i,v in enumerate(rows[0]) if v == key]
        if len(matches) != 1:
            raise ValueError('Missing or duplicate nomenclature header: '+key)
        result[key] = matches[0]
    return result


def sku_number(value):
    value = str(value)
    if not re.fullmatch('[1-9][0-9]{0,14}', value):
        raise ValueError('SKU must retain exact positive numeric identity without leading zeros')
    return int(value)


def identity(values):
    market,store,sku = values
    if isinstance(sku,float) and sku.is_integer():
        sku = int(sku)
    return str(market),str(store),str(sku)


def shift_formula(formula, delta):
    """Shift A1 row references only; copyPaste performs the matching real shift."""
    chunks = re.split(r'("(?:[^"]|"")*"|\'(?:[^\']|\'\')*\')', formula)
    pattern = r'(?<![A-Za-zА-Яа-я0-9_.])(?P<column>\$?[A-Za-z]{1,3})(?P<fixed>\$?)(?P<row>[1-9][0-9]*)(?![A-Za-zА-Яа-я0-9_!]|\s*\()'
    for i in range(0,len(chunks),2):
        if re.search(r'(?<![\w])\$?[0-9]+:\$?[0-9]+',chunks[i]):
            raise ValueError('Row-only reference requires an explicit template review')
        def replace(m):
            if m['fixed']:
                return m[0]
            row = int(m['row']) + delta
            if row < 1:
                raise ValueError('Formula would reference a negative row')
            return m['column'] + str(row)
        chunks[i] = re.sub(pattern,replace,chunks[i])
    return ''.join(chunks)


def array_covers(formula, anchor, row):
    return bool(anchor <= row and re.match(r'=ARRAYFORMULA\(IF\(',formula,re.I)
                and re.search(r'\$?([A-Z]+)\$?[0-9]+:\$?\1\b(?![0-9])',formula,re.I))


def normalized(rows, omitted=()):
    omitted = set(tuple(x) for x in omitted)
    rows = [list(row) for row in rows]
    for ri,ci in omitted:
        while len(rows)<=ri:rows.append([])
        while len(rows[ri])<=ci:rows[ri].append('')
    output = []
    for ri,row in enumerate(rows):
        result = [None if (ri,ci) in omitted else v for ci,v in enumerate(row)]
        while result and result[-1] == '':result.pop()
        output.append(result)
    while output and not output[-1]:output.pop()
    return output


def snapshot_hash(snapshot):
    return digest({'rows':snapshot['rows'],'row_count':snapshot['row_count'],'formats':snapshot.get('formats',{}),'protected_ranges':snapshot.get('protected_ranges',[])})


def plan_items(items, snapshot):
    rows = snapshot['rows'];cols = headers(rows)
    inputs = {key:cols[name] for key,name in MAPPING.items()}
    input_columns = set(inputs.values())
    effective = snapshot.get('effective_rows',rows)
    existing = {}
    for ri,row in enumerate(rows[1:],1):
        values = effective[ri] if ri < len(effective) else row
        ident = identity([get(values,inputs[x]) for x in ('marketplace','store','sku')])
        if not any(occupied(get(row,ci)) for ci in input_columns):continue
        existing.setdefault(ident,[]).append((ri+1,str(get(values,inputs['article']))))
    added,already,seen = [],[],{}
    for item in items:
        sku_number(item['sku'])
        ident = identity([item[x] for x in ('marketplace','store','sku')])
        if ident in seen:
            if seen[ident] != item['article']:raise ValueError('Source article conflict')
            continue
        seen[ident] = item['article']
        matches = existing.get(ident,[])
        if matches:
            if any(article != item['article'] for _,article in matches):raise ValueError('Existing nomenclature identity conflicts with source article')
            already.append(item)
        else:added.append(item)
    last = max([0]+[ri for ri,row in enumerate(rows[1:],1) if any(occupied(get(row,ci)) for ci in input_columns)])
    formula_columns = sorted({ci for row in rows[1:] for ci,v in enumerate(row) if ci not in input_columns and isinstance(v,str) and v.startswith('=')} | {cols[n] for n in REQUIRED_FORMULAS})
    requests,targets,fills,covered,warnings,omitted = [],[],[],[],[],[]
    next_row = last+1
    for item in added:
        while next_row < len(rows) and any(occupied(v) and not (isinstance(v,str) and v.startswith('=')) for v in rows[next_row]):next_row+=1
        ri = next_row;next_row+=1
        original = rows[ri] if ri < len(rows) else []
        targets.append({'item':item,'row':ri+1,'columns':inputs})
        for key,ci in inputs.items():
            if occupied(get(original,ci)):raise ValueError('Input target is not empty')
            value = {'numberValue':sku_number(item[key])} if key=='sku' else {'stringValue':item[key]}
            data = {'userEnteredValue':value}
            fields = 'userEnteredValue'
            if key=='sku':
                data['userEnteredFormat']={'numberFormat':{'type':'NUMBER','pattern':'0'}}
                fields += ',userEnteredFormat.numberFormat'
            requests.append({'updateCells':{'start':{'sheetId':SHEET,'rowIndex':ri,'columnIndex':ci},'rows':[{'values':[data]}],'fields':fields}})
            omitted.append((ri,ci))
        for ci in formula_columns:
            current = get(original,ci)
            if current:
                if not (isinstance(current,str) and current.startswith('=')):
                    warnings.append({'row':ri+1,'column':ci,'header':get(rows[0],ci),'reason':'существующее ручное значение сохранено'})
                continue
            templates = [(r,get(row,ci)) for r,row in enumerate(rows[1:ri],1) if isinstance(get(row,ci),str) and get(row,ci).startswith('=')]
            arrays = [(r,f) for r,f in templates if 'ARRAYFORMULA(' in f.upper()]
            if arrays:
                if len(arrays)==1 and array_covers(arrays[0][1],arrays[0][0],ri):
                    covered.append({'row':ri+1,'column':ci,'anchor_row':arrays[0][0]+1,'formula':arrays[0][1]})
                    continue
                raise ValueError('Unconfirmed array formula coverage')
            if not templates:
                if get(rows[0],ci) in REQUIRED_FORMULAS:
                    warnings.append({'row':ri+1,'column':ci,'header':get(rows[0],ci),'reason':'нет безопасного шаблона формулы'})
                continue
            source,formula = templates[-1]
            expected = shift_formula(formula,ri-source)
            requests.append({'copyPaste':{'source':{'sheetId':SHEET,'startRowIndex':source,'endRowIndex':source+1,'startColumnIndex':ci,'endColumnIndex':ci+1},'destination':{'sheetId':SHEET,'startRowIndex':ri,'endRowIndex':ri+1,'startColumnIndex':ci,'endColumnIndex':ci+1},'pasteType':'PASTE_FORMULA','pasteOrientation':'NORMAL'}})
            fills.append({'row':ri+1,'column':ci,'source_row':source+1,'source_formula':formula,'formula':expected})
            omitted.append((ri,ci))
    expected_rows = max(snapshot['row_count'],next_row if added else snapshot['row_count'])
    if expected_rows > snapshot['row_count']:
        requests.insert(0,{'appendDimension':{'sheetId':SHEET,'dimension':'ROWS','length':expected_rows-snapshot['row_count']}})
    for protected in snapshot.get('protected_ranges',[]):
        if protected.get('warningOnly') or protected.get('requestingUserCanEdit'):continue
        area=protected.get('range',{})
        if any(area.get('startRowIndex',0)<=r<area.get('endRowIndex',expected_rows) and area.get('startColumnIndex',0)<=c<area.get('endColumnIndex',1000000) for r,c in omitted):raise PermissionError('Target input or formula cell is protected')
    return {'operation':'nomenclature','items':items,'added':added,'already':already,'targets':targets,'formula_fills':fills,'array_coverage':covered,'warnings':warnings,'body':{'requests':requests},'snapshot_hash':snapshot_hash(snapshot),'omitted':omitted,'protected_hash':digest(normalized(rows,omitted)),'expected_row_count':expected_rows,'can_edit':snapshot.get('can_edit',False)}


def verify_items(plan,snapshot):
    rows=snapshot['rows'];cols=headers(rows)
    if snapshot['row_count']<plan['expected_row_count']:raise ValueError('Grid expansion not verified')
    for target in plan['targets']:
        ri=target['row']-1;row=rows[ri] if ri<len(rows) else []
        for key,ci in target['columns'].items():
            if cols[MAPPING[key]]!=ci:raise ValueError('Target columns moved')
            expected=sku_number(target['item'][key]) if key=='sku' else target['item'][key]
            if get(row,ci)!=expected:raise ValueError('Imported value readback mismatch')
            if key=='sku':
                if snapshot.get('types',{}).get(f'{ri}:{ci}')!='numberValue':raise ValueError('SKU was not stored as a number')
                if snapshot.get('formats',{}).get(f'{ri}:{ci}')!={'type':'NUMBER','pattern':'0'}:raise ValueError('SKU numeric display format missing')
    for fill in plan['formula_fills']:
        if get(rows[fill['row']-1],fill['column'])!=fill['formula']:raise ValueError('Extended formula readback mismatch')
    if digest(normalized(rows,plan['omitted']))!=plan['protected_hash']:raise ValueError('Unchanged nomenclature cells or formulas differ')
    return {'verified':True,'operation':'nomenclature','added':plan['added'],'already':plan['already'],'targets':plan['targets'],'formula_fills':plan['formula_fills'],'array_coverage':plan['array_coverage'],'warnings':plan['warnings']}


def stamp():return datetime.now(timezone.utc).isoformat()


def import_comment(receipt):
    added=receipt.get('added',[])
    if receipt.get('verified') is not True or not added:raise ValueError('No verified newly added cards for a success comment')
    return f'Артикулы внесены в таблицу. Добавлено карточек: {len(added)}.'


class RuntimeMixin:
    store:Any
    google_factory:Any
    bridge:Any
    config:Any
    transport:Any
    root_resolver:Any
    send:Any
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        with self.store.connect() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS new_article_imports(
                token TEXT PRIMARY KEY,state TEXT NOT NULL,mid INTEGER,items_json TEXT NOT NULL,
                auth_json TEXT,plan_json TEXT,result_json TEXT,error TEXT,next_at REAL DEFAULT 0,attempts INTEGER DEFAULT 0)''')

    def import_case(self,token):
        with self.store.connect() as c:r=c.execute('SELECT * FROM new_article_imports WHERE token=?',(token,)).fetchone()
        return dict(r) if r else None

    def import_update(self,token,**fields):
        if not set(fields)<={'state','mid','auth_json','plan_json','result_json','error','next_at','attempts'}:raise ValueError('Invalid import fields')
        with self.store.connect() as c:c.execute('UPDATE new_article_imports SET '+','.join(k+'=?' for k in fields)+' WHERE token=?',[*fields.values(),token])

    def import_pending(self):
        with self.store.connect() as c:return bool(c.execute("SELECT 1 FROM new_article_imports WHERE state IN ('accepted','prepared','checking','verified') LIMIT 1").fetchone())

    def prepare_import(self,case):
        if self.import_case(case['token']):return
        items=json.loads(case['items_json'] or '[]');note=''
        try:
            plan=plan_items(items,self.google_factory().nom_snapshot())
            state='ready' if plan['added'] and plan['can_edit'] else 'not_needed' if not plan['added'] else 'blocked'
            note='К внесению в номенклатуру: '+str(len(plan['added']))+' карточек.'
            if state=='blocked':note+=' Нет права редактора основной таблицы.'
        except Exception as error:
            state='blocked';note='Подготовка переноса артикулов не завершена: '+type(error).__name__
        with self.store.connect() as c:
            c.execute('INSERT OR IGNORE INTO new_article_imports(token,state,items_json) VALUES(?,?,?)',(case['token'],state,json.dumps(items,ensure_ascii=False)))
        body=case['body']+'\n\nНоменклатура с категориями — таблица для внесения:\nhttps://docs.google.com/spreadsheets/d/1gzFWe_EX0F9d8DMMxluUarYCkmgLcxk9C3tTLdLPljM/edit#gid=77147754\n\n'+note
        self.store.update(case['token'],body=body)
        self.bridge.record_import(case,'pending',{'operation':'nomenclature','detail':note})

    def bind_import(self,case):
        row=self.import_case(case['token'])
        if row and row['state']=='ready':self.import_update(case['token'],state='waiting',mid=case['mid'])

    def remaining_keyboard(self,case,skip=None):
        keyboard=getattr(super(),'remaining_keyboard')(case,skip)
        row=self.import_case(case['token'])
        if skip!='nomenclature' and row and row['state'] in ('ready','waiting'):
            keyboard['inline_keyboard'].append([{'text':'Внести артикулы','callback_data':PREFIX+case['token']}])
        return keyboard

    def accept_import(self,token,actor,chat,topic,mid,query_id):
        if not self.config.get('enabled') or not self.config.get('nomenclature_enabled'):return False
        with self.store.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT * FROM new_article_imports WHERE token=?',(token,)).fetchone()
            if not row or row['state']!='waiting' or actor!=639699477 or chat!=-1002485321031 or topic!=758 or row['mid']!=mid:return False
            auth={'actor_id':actor,'chat_id':chat,'topic':topic,'message_id':mid,'query_id':query_id,'accepted_at':stamp(),'operation':'nomenclature'}
            c.execute("UPDATE new_article_imports SET state='accepted',auth_json=?,next_at=0 WHERE token=? AND state='waiting'",(json.dumps(auth),token))
        return True

    def execute_import(self,row):
        token=row['token'];case=self.store.case(token)
        if row['state']=='accepted':
            self.bridge.record_import(case,'authorization',json.loads(row['auth_json']))
            key='nom:disarm:'+token;previous=self.store.effect(key)
            if not previous:
                keyboard=self.remaining_keyboard(case,skip='nomenclature')
                args={'chat_id':-1002485321031,'message_id':row['mid'],'reply_markup':json.dumps(keyboard,ensure_ascii=False)}
                self.store.claim(key,args);remote=self.transport('editMessageReplyMarkup',args)
                if remote.get('message_id')!=row['mid'] or remote.get('chat',{}).get('id')!=-1002485321031 or remote.get('text')!=case['body'] or remote.get('reply_markup',{}).get('inline_keyboard',[])!=keyboard['inline_keyboard']:raise RuntimeError('Import button removal unconfirmed')
                self.store.receipt(key,'done',remote)
            elif previous['state']!='done':raise RuntimeError('Import button edit requires reconciliation')
            self.root_resolver(case['source_post'])
            plan=plan_items(json.loads(row['items_json']),self.google_factory().nom_snapshot())
            if not plan['can_edit']:raise PermissionError('No editor access to nomenclature')
            self.import_update(token,state='prepared',plan_json=json.dumps(plan,ensure_ascii=False))
            row=self.import_case(token)
        if row['state']=='prepared':
            plan=json.loads(row['plan_json']);key='nom:write:'+token
            if plan['added'] and not self.store.effect(key):
                try:
                    response=self.google_factory().nom_apply(plan,lambda:self.store.claim(key,plan))
                    self.store.receipt(key,'submitted',response)
                except Exception:
                    if not self.store.effect(key):raise
            self.import_update(token,state='checking');row=self.import_case(token)
        if row['state']=='checking':
            receipt=self.google_factory().nom_verify(json.loads(row['plan_json']));receipt['verified_at']=stamp()
            if self.store.effect('nom:write:'+token):self.store.receipt('nom:write:'+token,'done',receipt)
            self.import_update(token,state='verified',result_json=json.dumps(receipt,ensure_ascii=False),error=None)
            row=self.import_case(token)
        if row['state']=='verified':
            receipt=json.loads(row['result_json']);self.bridge.record_import(case,'verified',receipt)
            text=('Артикулы внесены в «Номенклатура с категориями»:\n' if receipt['added'] else 'Артикулы уже есть в «Номенклатура с категориями»:\n')
            text+='\n'.join(item['marketplace']+' / '+item['store']+' — '+item['sku']+' — '+item['article'] for item in (receipt['added'] or receipt['already']))
            text+='\n\nПеренесены только МП, магазин, наш артикул и SKU. Формулы сохранены.'
            if receipt['formula_fills']:text+=' Продлены недостающие формулы: '+str(len(receipt['formula_fills']))+'.'
            if receipt['warnings']:text+='\n⚠️ Требуют внимания формулы: '+', '.join('строка '+str(w['row'])+' / '+w['header']+' — '+w['reason'] for w in receipt['warnings'])
            self.send('nom:owner:'+token,-1002485321031,text,parent=row['mid'])
            if receipt['added']:
                root=self.root_resolver(case['source_post'])
                comment=self.send('nom:comment:'+token,-1003493121508,import_comment(receipt),parent=root)
                self.bridge.record_import(case,'comment_sent',comment)
            self.import_update(token,state='done',next_at=0)

    def tick(self):
        getattr(super(),'tick')()
        if not self.config.get('enabled') or not self.config.get('nomenclature_enabled'):return
        with self.store.path.with_suffix('.new-articles.lock').open('a') as lock:
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:return
            with self.store.connect() as c:r=c.execute("SELECT * FROM new_article_imports WHERE state IN ('accepted','prepared','checking','verified') AND next_at<=? ORDER BY rowid LIMIT 1",(time.time(),)).fetchone()
            if not r:return
            row=dict(r)
            try:self.execute_import(row)
            except Exception as error:
                current=self.import_case(row['token']);case=self.store.case(row['token'])
                uncertain=any(self.store.effect(prefix+row['token']) and self.store.effect(prefix+row['token'])['state']!='done' for prefix in ('nom:disarm:','nom:owner:','nom:comment:'))
                attempts=current['attempts']+1
                state='uncertain' if uncertain else 'held' if attempts>=5 else current['state']
                self.import_update(row['token'],state=state,attempts=attempts,error=type(error).__name__,next_at=time.time()+60)
                if not current['result_json']:self.bridge.record_import(case,'unknown' if uncertain else 'pending',{'operation':'nomenclature','detail':'Перенос не подтверждён: '+type(error).__name__})
                if state in ('uncertain','held') and not current['result_json']:
                    text='Внесение артикулов в номенклатуру не подтверждено: '+type(error).__name__+'. Повторная запись не выполняется; требуется проверка.'
                    self.send('nom:error:'+row['token'],-1002485321031,text,parent=current['mid'])

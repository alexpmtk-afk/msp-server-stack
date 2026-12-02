"""Read-only Google source assessment; no importer or business database calls."""
from datetime import datetime, timezone
import re
from urllib.parse import quote

def norm(x):
    return ' '.join(str(x).strip().casefold().replace('ё','е').split())

ERRORS={'#REF!','#VALUE!','#N/A','#ERROR!','#DIV/0!','#NAME?','#NUM!','#NULL!',
        '#ССЫЛКА!','#ЗНАЧ!','#Н/Д','#ОШИБКА!','#ДЕЛ/0!','#ИМЯ?','#ЧИСЛО!','#ПУСТО!'}

def cell(row,index):
    return str(row[index]).strip() if index<len(row) else ''

def assess(spec, rows):
    if spec.get('allow_empty') and not any(str(x).strip() for row in rows for x in row[:spec.get('empty_width',len(row))]):
        return {'code':'EMPTY_ALLOWED','rows':0}
    names=[norm(x) for x in (rows[0] if rows else [])]
    if any(str(x).strip().upper() in ERRORS for x in (rows[0] if rows else [])):
        return {'code':'FORMULA','rows':0}
    selected=[]
    for aliases in spec['headers']:
        found=next((norm(x) for x in aliases if norm(x) in names),None)
        if found is None or names.count(found)!=1:return {'code':'HEADER','rows':0}
        selected.append(names.index(found))
    key=next((names.index(norm(x)) for x in spec['key'] if norm(x) in names),None)
    if key is None:return {'code':'HEADER','rows':0}
    date=next((names.index(norm(x)) for x in spec.get('date',[]) if norm(x) in names),None)
    count=skipped=errors=0
    for row in rows[1:]:
        if date is not None and not cell(row,date):
            skipped+=int(any(str(x).strip() for x in row));continue
        if not cell(row,key) or cell(row,key)=='0':continue
        if any(cell(row,i).upper() in ERRORS for i in selected):errors+=1
        if cell(row,key) not in ('','0') and cell(row,key).upper() not in ERRORS:count+=1
    code='FORMULA' if errors else 'OK' if count else 'EMPTY_ALLOWED' if spec.get('allow_empty') else 'NO_EVENTS' if skipped and date is not None else 'EMPTY'
    return {'code':code,'rows':count,'formula_error_rows':errors}

def letter(n):
    result=''
    while n:
        n,r=divmod(n-1,26);result=chr(65+r)+result
    return result

def failure(exc):
    code=getattr(exc,'code',None)
    return 'HTTP_'+str(code) if type(code) is int else 'RESPONSE' if isinstance(exc,(ValueError,TypeError,KeyError)) else 'TRANSPORT'

def check_sources(specs, get):
    metas={};result=[]
    for s in specs:
        r={k:s[k] for k in ('id','sid','gid','tab')}
        r['checked_at']=datetime.now(timezone.utc).isoformat()
        sid=s['sid'];base='/v4/spreadsheets/'+sid
        if not re.fullmatch(r'[A-Za-z0-9_-]{20,120}',sid):
            result.append({**r,'code':'CONFIG'});continue
        if sid not in metas:
            try:
                meta=get(base,{'fields':'spreadsheetId,properties(title),sheets(properties(sheetId,title,gridProperties(rowCount,columnCount)))'})
                if meta['spreadsheetId']!=sid:raise ValueError('Identity mismatch')
                if not isinstance(meta['properties']['title'],str) or not isinstance(meta['sheets'],list):raise ValueError('Metadata shape')
                for sheet in meta['sheets']:
                    if type(sheet['properties']['sheetId']) is not int or not isinstance(sheet['properties']['title'],str):raise ValueError('Tab shape')
                metas[sid]=meta
            except Exception as exc:metas[sid]={'failure':failure(exc)}
        meta=metas[sid]
        if 'failure' in meta:
            result.append({**r,'code':meta['failure']});continue
        r['book']=meta['properties']['title']
        tabs=[x['properties'] for x in meta['sheets'] if x['properties']['sheetId']==s['gid']]
        if len(tabs)!=1:
            result.append({**r,'code':'TAB_MISSING'});continue
        tab=tabs[0]
        if tab['title']!=s['tab']:
            result.append({**r,'code':'TAB_RENAMED'});continue
        try:
            grid=tab['gridProperties'];nr=grid['rowCount'];nc=grid['columnCount']
            if type(nr) is not int or type(nc) is not int or not 1<=nr<=10_000_000 or not 1<=nc<=18_278:raise ValueError('Grid bounds')
            a1="'"+s['tab'].replace("'","''")+"'!A1:"+letter(nc)+str(nr)
            data=get(base+'/values/'+quote(a1,safe=''),{'valueRenderOption':'FORMATTED_VALUE','majorDimension':'ROWS'})
            rows=data.get('values',[])
            if not isinstance(rows,list) or len(rows)>nr or any(not isinstance(x,list) or len(x)>nc or any(not isinstance(v,(str,int,float,bool)) for v in x) for x in rows):raise ValueError('Response grid')
            if 'projection' in s:
                rows=[[cell(row,i) for i in s['projection']] for row in rows]
            r.update(assess(s,rows))
        except Exception as exc:r['code']=failure(exc)
        result.append(r)
    return result

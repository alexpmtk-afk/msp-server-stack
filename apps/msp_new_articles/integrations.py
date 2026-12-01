"""Fixed Google/registry/archive adapters; no Telegram polling or model calls."""
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError('Cannot load approved module')
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


e = load('msp_new_articles_engine', Path(__file__).with_name('engine.py'))
nom = load('msp_new_articles_nomenclature', Path(__file__).with_name('nomenclature.py'))


class Runtime(nom.RuntimeMixin,e.Runtime):
    pass
ARCHIVE = Path('/home/hermes/.hermes/channel-archive/messages.sqlite3')
REGISTRY = Path('/opt/mcp/data/msp/msp_signal_registry.sqlite3')
REGISTRY_MODULE = Path('/home/hermes/.local/share/msp/signal-registry/registry.py')
STORES = {'laser': 'Лазермастер', 'novok': 'ИП Новокшенов', 'ultra': 'ИП Дмитриева'}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request_json(url, headers, data=None):
    if not url.startswith(('https://www.googleapis.com/drive/v3/files/', 'https://sheets.googleapis.com/v4/spreadsheets/')):
        raise ValueError('Unexpected API endpoint')
    request = urllib.request.Request(url, headers=headers, data=json.dumps(data).encode() if data is not None else None, method='POST' if data is not None else 'GET')
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=40) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError('Google HTTP ' + str(error.code)) from None
    except (urllib.error.URLError, TimeoutError):
        raise RuntimeError('Google transport outcome unconfirmed') from None


class Google:
    def __init__(self):
        self.auth_module = load('msp_new_articles_google_auth', '/home/hermes/.hermes/google-drive/drive_audit.py')
        try:
            self.headers = {'Authorization': 'Bearer ' + self.auth_module.auth()}
        except SystemExit:
            raise RuntimeError('Google authentication failed') from None

    def get(self, book, suffix='', params=None):
        url = 'https://sheets.googleapis.com/v4/spreadsheets/' + book + suffix
        if params:
            url += '?' + urllib.parse.urlencode(params)
        return request_json(url, self.headers)

    def tab(self, book, title, sheet_id):
        metadata = self.get(book, params={'fields': 'spreadsheetId,sheets(properties(sheetId,title,gridProperties))'})
        matches = [s['properties'] for s in metadata['sheets'] if s['properties']['title'] == title and s['properties']['sheetId'] == sheet_id]
        if len(matches) != 1:
            raise ValueError('Wrong workbook tab identity')
        return matches[0]

    def read(self, book, title, render):
        return self.get(book, '/values/' + urllib.parse.quote("'" + title.replace("'", "''") + "'", safe=''), {'valueRenderOption': render}).get('values', [])

    def source(self):
        self.tab(e.SOURCE_BOOK, e.SOURCE_TAB, 1456182526)
        return self.read(e.SOURCE_BOOK, e.SOURCE_TAB, 'FORMATTED_VALUE')

    def snapshot(self):
        result = self.get(e.DUP_BOOK, params={'ranges': "'doubleArticle'", 'fields': 'sheets(properties(sheetId,title,gridProperties),data(startRow,startColumn,rowData(values(userEnteredValue))))'})
        matches = [s for s in result['sheets'] if s['properties']['title'] == e.DUP_TAB and s['properties']['sheetId'] == 0]
        if len(matches) != 1 or len(matches[0].get('data', [])) != 1:
            raise ValueError('Wrong duplicate grid identity')
        tab = matches[0]['properties']
        capability = request_json('https://www.googleapis.com/drive/v3/files/' + e.DUP_BOOK + '?fields=id,capabilities(canEdit)', self.headers)
        return {'rows': entered_rows(matches[0]['data'][0]), 'row_count': tab['gridProperties']['rowCount'], 'sheet_id': tab['sheetId'], 'can_edit': capability.get('capabilities', {}).get('canEdit', False)}

    def apply(self, plan, claim):
        from google.auth.transport.requests import Request
        from google.oauth2.service_account import Credentials
        key = self.auth_module.KEY
        stat = key.stat()
        if key.is_symlink() or stat.st_uid != os.getuid() or stat.st_mode & 0o077:
            raise PermissionError('Unsafe credential file')
        credentials = Credentials.from_service_account_file(str(key), scopes=['https://www.googleapis.com/auth/spreadsheets'])
        if credentials.service_account_email != 'hermes-drive@marketplaces-mcp-drive-archive.iam.gserviceaccount.com':
            raise PermissionError('Wrong Google identity')
        credentials.refresh(Request())
        snapshot = self.snapshot()
        if not snapshot['can_edit']:
            raise PermissionError('No editor access')
        if e.fingerprint(snapshot['rows']) != plan['snapshot_hash']:
            raise ValueError('Duplicate table changed before write')
        # Reconstruct and compare the exact two-field payload before transport entry.
        items = [{'article': p['duplicate']} for p in plan['pairs']]
        actual = e.plan_pairs(items, snapshot)
        if actual['body'] != plan['body'] or not plan['pairs']:
            raise ValueError('Payload differs from the exact current plan')
        claim()
        return request_json('https://sheets.googleapis.com/v4/spreadsheets/' + e.DUP_BOOK + ':batchUpdate', {'Authorization': 'Bearer ' + credentials.token, 'Content-Type': 'application/json'}, plan['body'])

    def verify(self, plan):
        return e.verify_plan(plan, self.snapshot())

    def nom_snapshot(self):
        result=self.get(e.SOURCE_BOOK,params={'ranges':"'"+nom.TAB+"'",'fields':'sheets(properties(sheetId,title,gridProperties),protectedRanges(range,warningOnly,requestingUserCanEdit),data(startRow,startColumn,rowData(values(userEnteredValue,effectiveValue,userEnteredFormat(numberFormat)))))'})
        matches=[s for s in result['sheets'] if s['properties']['sheetId']==nom.SHEET and s['properties']['title']==nom.TAB]
        if len(matches)!=1 or len(matches[0].get('data',[]))!=1:raise ValueError('Wrong nomenclature grid identity')
        sheet=matches[0];grid=sheet['data'][0];effective=[];formats={};types={};errors={}
        for ri,row in enumerate(grid.get('rowData',[]),grid.get('startRow',0)):
            values=[]
            for ci,value in enumerate(row.get('values',[]),grid.get('startColumn',0)):
                raw=value.get('userEnteredValue',{});eff=value.get('effectiveValue',{})
                types[f'{ri}:{ci}']=next(iter(raw),'')
                formats[f'{ri}:{ci}']=value.get('userEnteredFormat',{}).get('numberFormat',{})
                values.append(next(iter(eff.values()),''))
                if 'errorValue' in eff:errors[f'{ri}:{ci}']=eff['errorValue'].get('type','unknown')
            effective.append(values)
        capability=request_json('https://www.googleapis.com/drive/v3/files/'+e.SOURCE_BOOK+'?fields=id,capabilities(canEdit)',self.headers)
        return {'rows':entered_rows(grid),'effective_rows':effective,'row_count':sheet['properties']['gridProperties']['rowCount'],'sheet_id':nom.SHEET,'can_edit':capability.get('capabilities',{}).get('canEdit',False),'formats':formats,'types':types,'errors':errors,'protected_ranges':sheet.get('protectedRanges',[])}

    def nom_apply(self,plan,claim):
        from google.auth.transport.requests import Request
        from google.oauth2.service_account import Credentials
        key=self.auth_module.KEY;stat=key.stat()
        if key.is_symlink() or stat.st_uid!=os.getuid() or stat.st_mode&0o077:raise PermissionError('Unsafe credential file')
        credentials=Credentials.from_service_account_file(str(key),scopes=['https://www.googleapis.com/auth/spreadsheets'])
        if credentials.service_account_email!='hermes-drive@marketplaces-mcp-drive-archive.iam.gserviceaccount.com':raise PermissionError('Unexpected Google account')
        credentials.refresh(Request())
        snapshot=self.nom_snapshot()
        if not snapshot['can_edit']:raise PermissionError('No editor access')
        if nom.snapshot_hash(snapshot)!=plan['snapshot_hash']:raise ValueError('Nomenclature changed before write')
        fresh=nom.plan_items(plan['items'],snapshot)
        if fresh['body']!=plan['body'] or not plan['added']:raise ValueError('Nomenclature payload differs from the exact current plan')
        claim()
        return request_json('https://sheets.googleapis.com/v4/spreadsheets/'+e.SOURCE_BOOK+':batchUpdate',{'Authorization':'Bearer '+credentials.token,'Content-Type':'application/json'},plan['body'])

    def nom_verify(self,plan):
        snapshot=self.nom_snapshot();receipt=nom.verify_items(plan,snapshot)
        values=self.read(e.SOURCE_BOOK,nom.TAB,'UNFORMATTED_VALUE')
        for target in plan['targets']:
            ri=target['row']-1;ci=target['columns']['sku'];value=e.cell(values[ri],ci) if ri<len(values) else None
            if isinstance(value,bool) or not isinstance(value,(int,float)) or value!=int(target['item']['sku']):raise ValueError('Unformatted SKU readback is not the expected number')
            for name in nom.REQUIRED_FORMULAS:
                column=nom.headers(snapshot['rows'])[name];error=snapshot['errors'].get(f'{ri}:{column}')
                if error:receipt['warnings'].append({'row':ri+1,'column':column,'header':name,'reason':'ошибка вычисления '+error+' на момент проверки'})
        return receipt


def entered_rows(grid):
    rows = [[] for _ in range(grid.get('startRow', 0))]
    for row in grid.get('rowData', []):
        values = [''] * grid.get('startColumn', 0)
        for value in row.get('values', []):
            entered = value.get('userEnteredValue', {})
            values.append(next(iter(entered.values())) if entered else '')
        rows.append(values)
    return rows


class Bridge:
    def __init__(self, path=REGISTRY):
        self.path = Path(path)
        self.registry = load('msp_new_articles_registry', REGISTRY_MODULE)
        with closing(self.registry.connect(self.path)):
            pass

    def ensure(self, source):
        r = self.registry
        with closing(r.connect(self.path)) as c, c:
            c.execute('INSERT OR IGNORE INTO signal_types VALUES(?,?)', ('NEW-ARTICLES', 'Новые артикулы — внести в таблицу'))
            c.execute('INSERT OR IGNORE INTO signals(chat_id,message_id,type,received_at,first_read_at,last_read_at,text,source_url,historical) VALUES(?,?,?,?,?,?,?,?,0)', (str(e.CHANNEL), source['message_id'], 'NEW-ARTICLES', source['date_utc'], r.now(), r.now(), source['text'], 'https://t.me/c/3375632914/' + str(source['message_id'])))
            sid = c.execute('SELECT id FROM signals WHERE chat_id=? AND message_id=? AND type=?', (str(e.CHANNEL), source['message_id'], 'NEW-ARTICLES')).fetchone()[0]
            r.event(c, 'new-articles:source:' + str(source['message_id']), 'new_articles_received', source, sid, source['date_utc'])
        return sid

    def link(self, case, chat, mid):
        with closing(self.registry.connect(self.path)) as c, c:
            self.registry.add_link(c, chat, mid, case['sid'], 'new_articles')

    def record_import(self,case,state,payload):
        r=self.registry
        with closing(r.connect(self.path)) as c,c:
            proof={**payload,'operation':'nomenclature'}
            r.event(c,'new-articles:nom:'+case['token']+':'+state+':'+e.fingerprint(proof),'new_articles_nomenclature_'+state,proof,case['sid'],payload.get('accepted_at') or payload.get('verified_at'))
            if state not in ('pending','unknown','verified'):return
            for item in json.loads(case['items_json'] or '[]'):
                status='pending';detail=proof.get('detail','Ожидает внесения номенклатуры')
                if state=='verified':
                    def matched(x):return (x['marketplace'],x['store'],x['sku'])==(item['marketplace'],item['store'],item['sku'])
                    if any(matched(x) for x in payload['added']):status='updated';detail='Четыре поля номенклатуры записаны, SKU числом, формулы проверены'
                    elif any(matched(x) for x in payload['already']):status='already_equal';detail='Карточка уже присутствует; повторной записи нет'
                elif state=='unknown':status='unknown'
                key='new-articles:nom:'+case['token']+':'+item['marketplace']+':'+item['store']+':'+item['sku']
                r.record_action(c,case['sid'],key,item['article'],item['marketplace'],item['store'],status,detail,e.dumps(proof),payload.get('verified_at'),structured={'sku':item['sku']})

    def record(self, case, state, payload):
        r = self.registry
        with closing(r.connect(self.path)) as c, c:
            if case.get('items_json') is not None:
                extra = json.loads(c.execute('SELECT extra_json FROM signals WHERE id=?', (case['sid'],)).fetchone()[0])
                snapshot = {'origin': 'new_articles_authorized_adapter_v1', 'items': json.loads(case['items_json'])}
                if 'new_articles_snapshot' not in extra:
                    extra['new_articles_snapshot'] = snapshot
                    c.execute('UPDATE signals SET extra_json=? WHERE id=?', (e.dumps(extra), case['sid']))
                elif extra['new_articles_snapshot'] != snapshot:
                    raise ValueError('Source snapshot drift')
            r.event(c, 'new-articles:' + case['token'] + ':' + state + ':' + e.fingerprint(payload), 'new_articles_' + state, payload, case['sid'], payload.get('accepted_at') or payload.get('verified_at'))
            for item in json.loads(case['items_json'] or '[]'):
                r.subject(c, case['sid'], 'sku', item['sku'], item['marketplace'], item['store'], 'new_articles_snapshot')
                r.subject(c, case['sid'], 'internal_article', item['article'], item['marketplace'], item['store'], 'new_articles_snapshot')
                status, detail = 'pending', payload.get('detail', 'Ожидает внесения основной номенклатуры')
                if state == 'verified':
                    added = {p['duplicate'] for p in payload['added']}
                    already = {p['duplicate'] for p in payload['already']}
                    if item['article'] in added:
                        status, detail = 'updated', 'Пара дубль→основной артикул записана и подтверждена; перенос основной номенклатуры не выполнялся'
                    elif item['article'] in already:
                        status, detail = 'already_equal', 'Пара дубля уже была; новая запись не нужна. Основная номенклатура не переносилась'
                    else:
                        detail = 'Сопоставление дубля не внесено: конфликт или неподходящий формат'
                elif state == 'unknown':
                    status = 'unknown'
                    if case.get('result_json') and json.loads(case['result_json']).get('verified'):
                        continue  # A delivery error cannot downgrade a confirmed business result.
                # Events about delivery do not replace per-position business result.
                if state not in ('pending', 'unknown', 'verified'):
                    continue
                key = 'new-articles:' + case['token'] + ':' + item['marketplace'] + ':' + item['store'] + ':' + item['sku']
                r.record_action(c, case['sid'], key, item['article'], item['marketplace'], item['store'], status, detail, e.dumps(payload), payload.get('verified_at'), structured={'sku': item['sku']})


def scan_archive(runtime, archive=ARCHIVE):
    with closing(sqlite3.connect('file:' + str(archive) + '?mode=ro', uri=True)) as c:
        c.row_factory = sqlite3.Row
        rows = c.execute('SELECT chat_id,message_id,date_utc,text FROM messages WHERE chat_id=? AND message_id>? ORDER BY message_id', (str(e.CHANNEL), runtime.config['cutoff_message_id'])).fetchall()
    for row in rows:
        runtime.admit(dict(row))


def discussion_root(post, archive=ARCHIVE):
    with closing(sqlite3.connect('file:' + str(archive) + '?mode=ro', uri=True)) as c:
        c.row_factory = sqlite3.Row
        rows = c.execute('SELECT * FROM discussion WHERE channel_post_id=? AND automatic=1', (post,)).fetchall()
    valid = [row for row in rows if str(json.loads(row['author_json']).get('sender_chat_id')) == str(e.CHANNEL)]
    if len(valid) != 1:
        raise ValueError('Exact original discussion parent not available')
    return valid[0]['message_id']

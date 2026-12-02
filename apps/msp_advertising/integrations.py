"""Fixed approved sources; existing receiver/archive, no polling or LLM."""
from contextlib import closing
import importlib.util
import json
import math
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
        raise ImportError('Missing advertising component')
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


e = load('msp_advertising_engine', Path(__file__).with_name('engine.py'))
BOOK = '1vDdSF-2x1O-qSmOhgyPP6mv-og29sxLDHJbsco5uJ-g'
TAB = 'Общие данные'
SHEET_ID = 1533871927
ARCHIVE = Path('/home/hermes/.hermes/channel-archive/messages.sqlite3')
REGISTRY = Path('/opt/mcp/data/msp/msp_signal_registry.sqlite3')
REGISTRY_MODULE = Path('/home/hermes/.local/share/msp/signal-registry/registry.py')
HEADERS = {'campaign_id': 'ID РК', 'status': 'статус', 'cabinet': 'юр.лицо', 'spend': 'потратили (импорт)', 'orders_sum': 'заработали (импорт)', 'drr': 'ДРР'}


def effective(cell):
    value = cell.get('effectiveValue', {})
    for kind in ('numberValue', 'stringValue', 'boolValue'):
        if kind in value:
            return value[kind]
    return None


def extract_row(data, campaign_id, cabinet_blocks):
    if type(campaign_id) is not int or not 1 <= campaign_id <= 9223372036854775807:
        raise ValueError('Invalid campaign_id')
    tabs = [s for s in data.get('sheets', []) if s['properties']['sheetId'] == SHEET_ID and s['properties']['title'] == TAB]
    if len(tabs) != 1 or len(tabs[0].get('data', [])) != 1:
        raise ValueError('Approved workbook tab identity mismatch')
    block = tabs[0]['data'][0]
    rows = block.get('rowData', [])
    if block.get('startRow', 0) or block.get('startColumn', 0) or not rows:
        raise ValueError('Full named tab starting at A1 required')
    header = [effective(c) for c in rows[0].get('values', [])]
    indices = {}
    for name, title in HEADERS.items():
        matches = [i for i, value in enumerate(header) if value == title]
        if len(matches) != 1:
            raise ValueError('Missing or duplicate header: ' + title)
        indices[name] = matches[0]
    def at(row, index):
        values = row.get('values', [])
        return values[index] if index < len(values) else {}
    def cid(value):
        if type(value) is int:
            return value
        if type(value) is float and value.is_integer() and abs(value) <= 9007199254740991:
            return int(value)
        if type(value) is str and value.isascii() and value.isdigit():
            return int(value)
        return None
    matches = [(i + 1, row) for i, row in enumerate(rows[1:], start=1) if cid(effective(at(row, indices['campaign_id']))) == campaign_id]
    if len(matches) != 1:
        raise ValueError('Exact campaign row missing or duplicated')
    row_index, row = matches[0]
    result = {name: effective(at(row, index)) for name, index in indices.items()}
    result['campaign_id'] = campaign_id
    result.update(row=row_index, status_column=indices['status'], observed_at=e.now(), raw_cells={name: at(row, index) for name, index in indices.items()})
    result['drr_error'] = at(row, indices['drr']).get('effectiveValue', {}).get('errorValue')
    result['drr_formula'] = at(row, indices['drr']).get('userEnteredValue', {}).get('formulaValue')
    result['expected_blockid'] = cabinet_blocks.get(result['cabinet'])
    # Keep the exact pause-time comparison base for owner-authorized recovery.
    # An absent/error selector stays unknown; never infer it from today's date.
    from datetime import date, timedelta
    result['analysis_month'] = None
    selected = None
    serial = effective(at(rows[0], 18))
    if isinstance(serial, (int, float)) and not isinstance(serial, bool) and math.isfinite(serial) and serial == int(serial) and 1 <= serial <= 2958465:
        selected = date(1899, 12, 30) + timedelta(days=int(serial))
        if selected.day == 1:
            result['analysis_month'] = selected.strftime('%Y-%m')
    def named(title):
        return at(row, header.index(title)) if header.count(title) == 1 else {}
    result['sku'] = effective(named('sku (импорт)'))
    result['import_status'] = effective(named('контроль статуса'))
    result['fbo_available'] = effective(named('наличие ФБО'))
    controls = ('комментарии ', 'комментарии')
    result['resume_controls'] = ({title: effective(named(title)) for title in controls}
                                 if all(header.count(title) == 1 and 'errorValue' not in named(title).get('effectiveValue', {}) for title in controls)
                                 else None)
    result['analysis_period_verified'] = False
    imports = [s for s in data.get('sheets', []) if s.get('properties', {}).get('sheetId') == 2008568058 and s['properties'].get('title') == 'ТТ_Импорт']
    if result['analysis_month'] and selected is not None and len(imports) == 1 and len(imports[0].get('data', [])) == 1:
        imported = imports[0]['data'][0]
        tt = imported.get('rowData', [])
        cells = [at(tt[0], k) for k in (3, 4, 6, 12, 13)] if tt else []
        override = at(tt[1], 6) if len(tt) > 1 else {}
        prefix = ('янв','фев','мар','апр','май','июн','июл','авг','сен','окт','ноя','дек')[selected.month-1]+'-'+str(selected.year)[-2:]
        result['analysis_period_verified'] = (not imported.get('startRow', 0) and not imported.get('startColumn', 0)
            and len(cells) == 5 and not any('errorValue' in c.get('effectiveValue', {}) for c in [*cells, override])
            and effective(cells[2]) == serial and effective(override) in (None, '', serial)
            and [effective(c) for c in cells] == [prefix+' Затраты, ₽.', prefix+' Заказов на сумму, ₽.', serial, prefix+' Затраты, ₽.', prefix+' Заказов на сумму, ₽.'])
    return result


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class GoogleError(RuntimeError):
    def __init__(self, detail, http_code=None, raw=None):
        super().__init__(detail)
        self.http_code, self.raw = http_code, raw


def request_json(url, headers, body=None):
    allowed = ('https://www.googleapis.com/drive/v3/files/' + BOOK, 'https://sheets.googleapis.com/v4/spreadsheets/' + BOOK)
    if not any(url == base or url.startswith(base + '?') or url.startswith(base + ':') for base in allowed):
        raise ValueError('Unapproved Google endpoint')
    req = urllib.request.Request(url, headers=headers, data=e.dumps(body).encode() if body is not None else None, method='POST' if body is not None else 'GET')
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=40) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            error = json.loads(exc.read()).get('error', {})
        except (ValueError, TypeError):
            error = {}
        raise GoogleError('Google HTTP ' + str(exc.code), exc.code, error) from None
    except (urllib.error.URLError, TimeoutError):
        raise GoogleError('Google transport outcome unknown') from None


class Google:
    def __init__(self, cabinet_blocks, request=request_json, headers=None, writer_headers=None):
        self.cabinet_blocks, self.request = dict(cabinet_blocks), request
        self._headers, self._writer_headers = headers, writer_headers
        self.auth_module = None

    def readonly_headers(self):
        if self._headers is not None:
            return self._headers
        if self.auth_module is None:
            self.auth_module = load('msp_advertising_google_auth', '/home/hermes/.hermes/google-drive/drive_audit.py')
        try:
            return {'Authorization': 'Bearer ' + self.auth_module.auth()}
        except SystemExit:
            raise GoogleError('Google authentication failed') from None

    def write_headers(self):
        if self._writer_headers is not None:
            return self._writer_headers()
        from google.auth.transport.requests import Request
        from google.oauth2.service_account import Credentials
        self.readonly_headers()
        key = self.auth_module.KEY
        stat = key.stat()
        if key.is_symlink() or stat.st_uid != os.getuid() or stat.st_mode & 0o077:
            raise PermissionError('Unsafe credential file')
        credentials = Credentials.from_service_account_file(str(key), scopes=['https://www.googleapis.com/auth/spreadsheets'])
        if credentials.service_account_email != 'hermes-drive@marketplaces-mcp-drive-archive.iam.gserviceaccount.com':
            raise PermissionError('Unexpected Google identity')
        credentials.refresh(Request())
        return {'Authorization': 'Bearer ' + credentials.token, 'Content-Type': 'application/json'}

    def snapshot(self, campaign_id):
        # Grid effectiveValue is unformatted and distinguishes actual errorValue
        # from stringValue; userEnteredValue preserves formulas independently.
        params = {'ranges': ["'Общие данные'", "'ТТ_Импорт'!A1:S2"], 'fields': 'spreadsheetId,sheets(properties(sheetId,title),data(startRow,startColumn,rowData(values(effectiveValue,userEnteredValue,formattedValue,numberFormat))))'}
        # numberFormat lives under effectiveFormat, not CellData directly.
        params['fields'] = params['fields'].replace(',numberFormat', ',effectiveFormat(numberFormat)')
        url = 'https://sheets.googleapis.com/v4/spreadsheets/' + BOOK + '?' + urllib.parse.urlencode(params,doseq=True)
        data = self.request(url, self.readonly_headers())
        if data.get('spreadsheetId', BOOK) != BOOK:
            raise ValueError('Workbook identity mismatch')
        return extract_row(data, campaign_id, self.cabinet_blocks)

    def apply(self, campaign_id, expected):
        headers = self.write_headers()
        permission = self.request('https://www.googleapis.com/drive/v3/files/' + BOOK + '?fields=id,capabilities(canEdit)', self.readonly_headers())
        if permission.get('id') != BOOK or permission.get('capabilities', {}).get('canEdit') is not True:
            raise PermissionError('Google editor permission not confirmed')
        current = self.snapshot(campaign_id)
        if current['cabinet'] != expected['cabinet'] or current['expected_blockid'] != expected['expected_blockid']:
            raise ValueError('Campaign cabinet changed before Google write')
        if current['status'] == e.PAUSED:
            return {'already_equal': True, 'readback': current}
        if current['status'] not in e.ACTIVE:
            raise ValueError('Current campaign status changed; no overwrite')
        r, col = current['row'] - 1, current['status_column']
        body = {'requests': [{'updateCells': {'range': {'sheetId': SHEET_ID, 'startRowIndex': r, 'endRowIndex': r + 1, 'startColumnIndex': col, 'endColumnIndex': col + 1}, 'rows': [{'values': [{'userEnteredValue': {'stringValue': e.PAUSED}}]}], 'fields': 'userEnteredValue'}}]}
        return self.request('https://sheets.googleapis.com/v4/spreadsheets/' + BOOK + ':batchUpdate', headers, body)


def scan_archive(runtime, archive=ARCHIVE):
    with closing(sqlite3.connect('file:' + str(archive) + '?mode=ro', uri=True)) as c:
        c.row_factory = sqlite3.Row
        rows = c.execute('SELECT chat_id,message_id,date_utc,text FROM messages WHERE chat_id=? AND message_id>? ORDER BY message_id', (str(e.CHANNEL), runtime.config['cutoff_message_id'])).fetchall()
    for row in rows:
        try:
            runtime.admit(dict(row))
        except ValueError as exc:
            # Malformed source is audited without synthetic campaign identity.
            runtime.store.event(None, None, None, 'source_rejected', {'source': dict(row), 'error': e.error_info(exc)})


def discussion_root(post, source_text, archive=ARCHIVE):
    with closing(sqlite3.connect('file:' + str(archive) + '?mode=ro', uri=True)) as c:
        c.row_factory = sqlite3.Row
        rows = c.execute('SELECT * FROM discussion WHERE channel_post_id=? AND automatic=1', (post,)).fetchall()
    valid = [r for r in rows if str(json.loads(r['author_json']).get('sender_chat_id')) == str(e.CHANNEL) and r['text'] == source_text]
    if len(valid) != 1:
        raise ValueError('Exact original discussion parent not available')
    return valid[0]['message_id']


class Bridge:
    """Project campaign-keyed results into existing signals/actions/events APIs."""
    def __init__(self, path=REGISTRY):
        self.path = Path(path)
        self.r = load('msp_advertising_registry', REGISTRY_MODULE)

    def project(self, source, item):
        r = self.r
        original = json.loads(source['source_json'])
        snap = json.loads(item.get('snapshot_json') or '{}')
        result = json.loads(item.get('result_json') or '{}')
        cid = item['campaign_id']
        evidence = {'campaign_id': cid, 'cabinet_id': snap.get('expected_blockid'), 'episode_id': item.get('episode_id'), 'snapshot': snap, 'result': result}
        # connect() performs legacy DDL; use existing schema directly at runtime.
        with closing(sqlite3.connect(self.path, timeout=30)) as c, c:
            c.row_factory = sqlite3.Row
            c.execute('PRAGMA foreign_keys=ON')
            c.execute('INSERT OR IGNORE INTO signals(chat_id,message_id,type,received_at,first_read_at,last_read_at,text,source_url,historical) VALUES(?,?,?,?,?,?,?,?,0)', (str(e.CHANNEL), source['message_id'], source['signal_type'], original['date_utc'], e.now(), e.now(), original['text'], 'https://t.me/c/3375632914/' + str(source['message_id'])))
            sid = c.execute('SELECT id FROM signals WHERE chat_id=? AND message_id=? AND type=?', (str(e.CHANNEL), source['message_id'], source['signal_type'])).fetchone()[0]
            r.subject(c, sid, 'advertising_campaign', str(cid), 'wb', '', 'advertising_live_v1')
            state = item['business_state']
            status = {'paused': 'updated', 'skipped': 'declined', 'unchanged': 'failed'}.get(state, state)
            detail = result.get('detail', 'Ожидает свежей проверки рекламной кампании')
            key = 'advertising:' + str(source['message_id']) + ':' + str(cid)
            r.event(c, key + ':' + r.digest(evidence), 'advertising_campaign_result', evidence, sid)
            # record_action has a fixed stock-specific structured allowlist.
            # Campaign fields belong in evidence, not a fabricated SKU.
            cabinet = str(snap['expected_blockid']) if snap.get('expected_blockid') else ''
            structured = {'campaign_id': str(cid), 'cabinet_id': snap.get('expected_blockid'), 'operation_kind': 'advertising_pause', 'pause_status': result.get('status') if result.get('status') in ('paused','unchanged','unknown','failed') else None, 'sheet_status': e.PAUSED if result.get('google_verified') else None, 'metrics': {k:snap.get(k) for k in ('spend','orders_sum','drr','drr_error','observed_at')}, 'verified_at': result.get('google_readback_at')}
            if cabinet:
                c.execute("UPDATE actions SET cabinet=? WHERE source_key=? AND job_id=? AND cabinet='' AND offer_id=?", (cabinet, 'manual:' + key, key, str(cid)))
            try:
                r.record_action(c, sid, key, str(cid), 'wb', cabinet, status, detail, e.dumps(evidence), structured=structured)
            except ValueError as exc:
                if str(exc) != 'Unknown structured action fields':
                    raise
                # Legacy registry validation is stock-only. Preserve its exact
                # action/event API and enrich this exact advertising payload in
                # the SAME transaction, without widening the shared validator.
                r.record_action(c, sid, key, str(cid), 'wb', cabinet, status, detail, e.dumps(evidence))
                action = c.execute('SELECT id,evidence_json FROM actions WHERE source_key=? AND job_id=? AND offer_id=? AND cabinet=?', ('manual:' + key, key, str(cid), cabinet)).fetchone()
                payload = json.loads(action['evidence_json'])
                payload['structured_details'] = structured
                c.execute('UPDATE actions SET evidence_json=? WHERE id=?', (e.dumps(payload), action['id']))
                r.event(c, key + ':structured:' + r.digest(payload), 'advertising_action_structured', payload, sid)
            for effect in c.execute("SELECT * FROM advertising_effects WHERE kind='telegram_delivery' AND state='verified' AND key LIKE ?", ('%:' + str(source['id']) + ':%',)).fetchall() if c.execute("SELECT 1 FROM sqlite_master WHERE name='advertising_effects'").fetchone() else []:
                payload = json.loads(effect['receipt_json'])
                sent = payload.get('send', {})
                if sent.get('message_id'):
                    r.add_link(c, sent['chat']['id'], sent['message_id'], sid, 'advertising_result')


def pause_campaign(campaign_id):
    return load('msp_advertising_pause', Path(__file__).with_name('mcp.py')).pause_campaign(campaign_id)

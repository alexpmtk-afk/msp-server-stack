"""Durable SIG015 journal, fixed spreadsheet and A:J contract.

GoogleJournal(db, transport=..., clock=...) uses the EXISTING operational SQLite
connection (no database path or secondary database). Call source_snapshot(item)
BEFORE any mutation; place its return in evidence['source_snapshot']['sheet_snapshot'].
append(item, evidence, action) returns a receipt; ONLY state='confirmed' is success.
Unknown original source quantities remain blank, never filled from final stocks.
Transport: metadata()->Sheets metadata; get(A1)->ValueRange;
append(list_of_ten_cells)->Google values.append response. No automatic write retry.
The real transport is lazy; importing/constructing does not call Google.
"""
import importlib.util
import json
import os
import re
import sqlite3
import stat
import subprocess
import time
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

BOOK = '1NhhwgWeIKx-A7WAXwBS39PBZzoS2w3MpsKoyb1yoIMo'
JOURNAL = "'журнал'!A:J"
SOURCE = "'обнуленные остатки'!A:H"
JOURNAL_HEADERS = ('дата', 'мп', 'магазин', 'market_article', 'артикул_наш_▼',
                   'наименование 1С', 'остаток ФБС', 'остаток ФБС 2', 'действия', 'комментарии')
LIVE_JOURNAL_HEADERS = JOURNAL_HEADERS[:8] + ('остаток ФБО', 'действия')
SOURCE_HEADERS = ('мп', 'магазин', 'market_article', 'артикул_наш_▼',
                  'наименование 1С', 'остаток ФБС', 'остаток ФБС на МП', 'остаток ФБО')
CASE4_ACTION = 'Программа «Маркетплейсы» не распределила остаток по карточке.'


def valid_case_action(evidence, action):
    """The additional distribution branch supersedes only case4's text guard."""
    facts=evidence.get('facts',[])
    if 'situation8' in facts:
        try:from .distribution_balance import MESSAGE,RULE
        except ImportError:from distribution_balance import MESSAGE,RULE
        proof=evidence.get('distribution_balance',{})
        return (action==MESSAGE and proof.get('state')=='complete' and proof.get('confirmed') is True
            and proof.get('rule') in (RULE,'SIG015_SHARED_FBS_DISTRIBUTION_BALANCE_V1_20261130'))
    return 'situation4' not in facts or action==CASE4_ACTION


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class ServiceAccountSheets:
    """Approved server identity/JWT pattern, no redirects or request retries.

    The protected loader supplies KEY and b64; its read-only audit is not modified
    or reused for writes. Tokens are minted per scope, only in memory. Every
    HTTP call and openssl helper has a finite timeout. Errors never expose bodies,
    credentials, JWTs, raw helper output, or credential-bearing exception strings.
    """
    def __init__(self, *, opener=None, token_provider=None, timeout=60):
        if not 0 < timeout <= 60:
            raise ValueError('Transport timeout must be 0 < seconds <= 60')
        self.opener = opener or urllib.request.build_opener(_NoRedirect())
        self.token_provider = token_provider or self._token
        self.timeout = timeout
        self._tokens = {}
        self.base = 'https://sheets.googleapis.com/v4/spreadsheets/' + BOOK

    def _http(self, url, *, data=None, headers=None, method='GET'):
        request = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                return json.load(response)
        except Exception as exc:
            raise RuntimeError('Google transport unavailable: ' + type(exc).__name__) from None

    def _token(self, write):
        cached = self._tokens.get(write)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        try:
            spec = importlib.util.spec_from_file_location('_sig015_protected_google', '/home/hermes/.hermes/google-drive/drive_audit.py')
            if spec is None or spec.loader is None:
                raise ValueError('Protected loader missing')
            reader = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(reader)
            # O_NOFOLLOW + fstat, so a replaced symlink cannot bypass protection.
            fd = os.open(reader.KEY, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd) as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ValueError('Unsafe credential permissions')
                protected = json.load(stream)
            if protected.get('client_email') != 'hermes-drive@marketplaces-mcp-drive-archive.iam.gserviceaccount.com':
                raise ValueError('Unexpected service identity')
            seconds = int(time.time())
            claims = dict(iss=protected['client_email'], scope='https://www.googleapis.com/auth/spreadsheets' + ('' if write else '.readonly'),
                          aud='https://oauth2.googleapis.com/token', iat=seconds, exp=seconds + 600)
            signing = (reader.b64(b'{"alg":"RS256","typ":"JWT"}') + '.' + reader.b64(_json(claims).encode())).encode()
            r, w = os.pipe()
            try:
                os.write(w, protected['private_key'].encode())
                os.close(w)
                w = None
                result = subprocess.run(['openssl', 'dgst', '-sha256', '-sign', '/proc/self/fd/' + str(r)],
                                        input=signing, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        pass_fds=(r,), check=True, timeout=15)
            finally:
                os.close(r)
                if w is not None:
                    os.close(w)
            body = urllib.parse.urlencode({'grant_type': 'urn:ietf:params:oauth:grant-type:jwt-bearer',
                                           'assertion': signing.decode() + '.' + reader.b64(result.stdout)}).encode()
            token = self._http('https://oauth2.googleapis.com/token', data=body, method='POST',
                               headers={'Content-Type': 'application/x-www-form-urlencoded'})['access_token']
            self._tokens[write] = (time.monotonic() + 300, token)
            return token
        except Exception as exc:
            raise RuntimeError('Protected Google authentication unavailable: ' + type(exc).__name__) from None

    def _headers(self, write=False):
        return {'Authorization': 'Bearer ' + self.token_provider(write), 'Content-Type': 'application/json'}

    def metadata(self):
        return self._http(self.base + '?' + urllib.parse.urlencode({'fields': 'sheets(properties(sheetId,title))'}),
                          headers=self._headers())

    def get(self, area):
        # Never accept arbitrary spreadsheets/URLs/tabs from caller payloads.
        if area not in (JOURNAL, SOURCE) and not re.fullmatch(r"'журнал'!A[1-9][0-9]*:J[1-9][0-9]*", area):
            raise ValueError('Read range outside fixed SIG015 scope')
        result = self._http(self.base + '/values/' + urllib.parse.quote(area, safe='') + '?valueRenderOption=FORMATTED_VALUE',
                          headers=self._headers())
        if area not in (JOURNAL, SOURCE):
            rows = result.get('values', [])
            if len(rows) != 1 or len(rows[0]) < 4:
                raise ValueError('Missing exact journal SKU readback')
            expected = self._numeric_row([*rows[0][:4], '', '', '', '', '', ''])[3]
            # Verify the stored type, not just a display that looks numeric.
            raw = self._http(self.base + '/values/' + urllib.parse.quote(area, safe='') + '?valueRenderOption=UNFORMATTED_VALUE',headers=self._headers()).get('values', [])
            if len(raw) != 1 or len(raw[0]) < 4 or type(raw[0][3]) not in (int,float) or raw[0][3] != expected:
                raise ValueError('Journal SKU is not a stored number')
            match = re.fullmatch(r"'журнал'!A([1-9][0-9]*):J[1-9][0-9]*", area)
            if match is None:raise ValueError('Invalid exact journal range')
            n = int(match[1])
            query = urllib.parse.urlencode({'ranges':f"'журнал'!D{n}:D{n}",'fields':'sheets(properties(sheetId),data(rowData(values(userEnteredValue,userEnteredFormat.numberFormat))))'})
            grid = self._http(self.base + '?' + query,headers=self._headers())
            sheets = grid.get('sheets', [])
            if len(sheets) != 1 or sheets[0]['properties']['sheetId'] != 0:
                raise ValueError('Unexpected SKU verification sheet')
            cell = sheets[0]['data'][0]['rowData'][0]['values'][0]
            if cell.get('userEnteredValue') != {'numberValue':expected} or cell.get('userEnteredFormat',{}).get('numberFormat') != {'type':'NUMBER','pattern':'0'}:
                raise ValueError('Journal SKU numeric value/format not confirmed')
        return result

    def append(self, row):
        if not isinstance(row, list) or len(row) != 10 or not isinstance(row[9], str):
            raise ValueError('Journal append requires exactly A:J')
        row = self._numeric_row(row)
        query = urllib.parse.urlencode({'valueInputOption': 'RAW', 'insertDataOption': 'INSERT_ROWS',
                                        'includeValuesInResponse': 'true', 'responseValueRenderOption': 'FORMATTED_VALUE'})
        # One value-write attempt, including on timeout/HTTP errors/401.
        response = self._http(self.base + '/values/' + urllib.parse.quote(JOURNAL, safe='') + ':append?' + query,
                          data=_json({'majorDimension': 'ROWS', 'values': [row]}).encode(),
                          headers=self._headers(write=True), method='POST')
        self._format_numeric_sku(response['updates']['updatedRange'])
        return response

    def update(self, area, row):
        match = re.fullmatch(r"'журнал'!A([1-9][0-9]*):J([1-9][0-9]*)", area)
        if not match or match[1] != match[2] or len(row) != 10:
            raise ValueError('Update must target one exact journal row A:J')
        row = self._numeric_row(row)
        query = urllib.parse.urlencode({'valueInputOption': 'RAW', 'includeValuesInResponse': 'true'})
        response = self._http(self.base + '/values/' + urllib.parse.quote(area, safe='') + '?' + query,
                          data=_json({'majorDimension': 'ROWS', 'values': [row]}).encode(),
                          headers=self._headers(write=True), method='PUT')
        self._format_numeric_sku(area)
        return response

    @staticmethod
    def _numeric_row(row):
        result = list(row)
        token = str(result[3])
        if type(result[3]) not in (int, str) or not re.fullmatch(r'[1-9][0-9]{0,14}', token):
            raise ValueError('SKU must be an exact positive integer, at most 15 digits, without leading zeros or apostrophe')
        result[3] = int(token)
        return result

    def _format_numeric_sku(self, area):
        match = re.fullmatch(r"(?:'журнал'|журнал)!A([1-9][0-9]*):J([1-9][0-9]*)", area)
        if not match or match[1] != match[2]:
            raise ValueError('Unexpected journal range for numeric SKU format')
        n = int(match[1])
        request = {'repeatCell': {'range': dict(sheetId=0,startRowIndex=n-1,endRowIndex=n,startColumnIndex=3,endColumnIndex=4),
            'cell': {'userEnteredFormat': {'numberFormat': {'type':'NUMBER','pattern':'0'}}},
            'fields': 'userEnteredFormat.numberFormat'}}
        # Formatting is scoped to D of the acknowledged row; never retry a write.
        self._http(self.base + ':batchUpdate', data=_json({'requests':[request]}).encode(),
                   headers=self._headers(write=True), method='POST')


class GoogleJournal:
    def __init__(self, db: sqlite3.Connection, *, transport: Any = None, clock=None, action_column=None):
        if db.in_transaction:
            raise ValueError('Journal requires no outstanding caller transaction')
        self.db, self.transport = db, transport if transport is not None else ServiceAccountSheets()
        if action_column not in (None, 'I', 'J'):
            raise ValueError('Unsupported action column')
        self.required_action_column = action_column
        self.action_index = 8
        self.db.execute('PRAGMA synchronous=FULL')
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.db.execute('''CREATE TABLE IF NOT EXISTS sig015_google_journal(
            item_key TEXT PRIMARY KEY, state TEXT NOT NULL, payload_json TEXT NOT NULL,
            source_json TEXT NOT NULL, evidence_json TEXT NOT NULL, target_range TEXT,
            baseline_json TEXT NOT NULL, receipt_json TEXT NOT NULL)''')
        self.db.execute('''CREATE TABLE IF NOT EXISTS sig015_google_journal_sources(
            item_key TEXT PRIMARY KEY, snapshot_json TEXT NOT NULL)''')
        self.db.execute('''CREATE TABLE IF NOT EXISTS sig015_google_journal_events(
            event_id INTEGER PRIMARY KEY AUTOINCREMENT, item_key TEXT NOT NULL,
            state TEXT NOT NULL, at TEXT NOT NULL, receipt_json TEXT NOT NULL)''')
        self.db.commit()

    @contextmanager
    def _transaction(self):
        if self.db.in_transaction:
            raise ValueError('Journal requires no outstanding caller transaction')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            # SQL COMMIT also works on supplied autocommit=True connections.
            self.db.execute('COMMIT')
        except BaseException:
            if self.db.in_transaction:
                self.db.execute('ROLLBACK')
            raise

    def _event(self, key, receipt):
        self.db.execute('INSERT INTO sig015_google_journal_events(item_key,state,at,receipt_json) VALUES(?,?,?,?)',
                        (key, receipt['state'], self._now().isoformat(), _json(receipt)))

    def _now(self):
        value = self.clock()
        if isinstance(value, str):
            value = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if value.tzinfo is None:
            raise ValueError('Clock must have timezone')
        return value

    @staticmethod
    def _identity(item):
        item = dict(item)
        for key in ('item_key', 'marketplace', 'store', 'sku'):
            if not isinstance(item.get(key), str) or not item[key]:
                raise ValueError('Identity fields must be nonempty strings; SKU is never coerced')
        return [item['marketplace'], item['store'], item['sku']]

    def _unknown_source(self, item, reason) -> dict[str, Any]:
        return dict(state='unknown', reason=reason, observed_at=self._now().isoformat(),
                    spreadsheet_id=BOOK, sheet_id=1707372995, identity=self._identity(item),
                    row=None, values=None, historical_signal_quantities=False)

    def source_snapshot(self, item) -> dict[str, Any]:
        """Freeze the FIRST pre-action source observation; never infer historical stocks.

        A missing/ambiguous/unreadable source is explicit unknown, not a safety-check
        failure. Persist this return in the parent evidence before stock mutations.
        """
        item = dict(item)
        identity = self._identity(item)
        saved = self.db.execute('SELECT snapshot_json FROM sig015_google_journal_sources WHERE item_key=?', (item['item_key'],)).fetchone()
        if saved:
            return json.loads(saved[0])
        try:
            self._layout()
            rows = self.transport.get(SOURCE).get('values', [])
            if not rows or rows[0] != list(SOURCE_HEADERS):
                raise ValueError('Source header mismatch')
            matching = [(i + 1, r) for i, r in enumerate(rows[1:], 1)
                        if r[:3] == identity]
            if len(matching) != 1:
                snapshot = self._unknown_source(item, 'Source exact-match count: ' + str(len(matching)))
            else:
                n, row = matching[0]
                snapshot = dict(state='matched', reason='Exact pre-action source observation, not historical signal measurement',
                                spreadsheet_id=BOOK, sheet_id=1707372995, identity=identity,
                                values=row + [''] * (8 - len(row)), raw_values=row, row=n,
                                observed_at=self._now().isoformat(), historical_signal_quantities=False)
        except Exception as exc:
            snapshot = self._unknown_source(item, 'Source read unavailable: ' + type(exc).__name__)
        if self.db.in_transaction:
            raise ValueError('Journal requires no outstanding caller transaction')
        with self._transaction():
            self.db.execute('INSERT OR IGNORE INTO sig015_google_journal_sources VALUES(?,?)',
                            (item['item_key'], _json(snapshot)))
        saved = self.db.execute('SELECT snapshot_json FROM sig015_google_journal_sources WHERE item_key=?', (item['item_key'],)).fetchone()
        return json.loads(saved[0])

    capture_source = source_snapshot

    @staticmethod
    def _padded(row):
        if not isinstance(row, list) or len(row) > 10:
            raise ValueError('Invalid journal row')
        return row + [''] * (10 - len(row))

    def _layout(self):
        properties = [s['properties'] for s in self.transport.metadata()['sheets']]
        for gid, title in ((0, 'журнал'), (1707372995, 'обнуленные остатки')):
            matches = [p for p in properties if p.get('sheetId') == gid and p.get('title') == title]
            if len(matches) != 1:
                raise ValueError('Sheet title/gid mismatch')

    def _rows(self):
        rows = self.transport.get(JOURNAL).get('values')
        if not isinstance(rows, list) or not rows:
            raise ValueError('Missing journal headers')
        if rows[0] == list(LIVE_JOURNAL_HEADERS):
            self.action_index = 9
        elif rows[0] == list(JOURNAL_HEADERS):
            self.action_index = 8
        else:
            raise ValueError('Journal header mismatch')
        if self.required_action_column and self.action_index != {'I':8,'J':9}[self.required_action_column]:
            raise ValueError('Journal action header differs from approved column')
        return [self._padded(r) for r in rows]

    def _save(self, key, state, reason, target=None, **extra):
        if self.db.in_transaction:
            raise ValueError('Journal requires no outstanding caller transaction')
        snapshot_row = self.db.execute('SELECT source_json FROM sig015_google_journal WHERE item_key=?', (key,)).fetchone()
        if snapshot_row:
            extra['original_quantity_reason'] = json.loads(snapshot_row[0]).get('reason', 'Original source observation preserved')
        receipt = dict(state=state, item_key=key, reason=reason,
                       target_range=target, checked_at=self._now().isoformat(), **extra)
        with self._transaction():
            self.db.execute('UPDATE sig015_google_journal SET state=?,target_range=COALESCE(?,target_range),receipt_json=? WHERE item_key=?',
                            (state, target, _json(receipt), key))
            self._event(key, receipt)
        return receipt

    def append(self, item, evidence: dict[str, Any], action: str) -> dict[str, Any]:
        item = dict(item)
        self._identity(item)
        if not isinstance(action, str) or not action:
            return dict(state='failed', item_key=item['item_key'], reason='Nonempty exact action required')
        if not valid_case_action(evidence, action):
            return dict(state='failed', item_key=item['item_key'], reason='Situation4 requires exact canonical action')
        existing = self.status(item['item_key'])
        if existing:
            saved_payload = self.db.execute('SELECT payload_json FROM sig015_google_journal WHERE item_key=?', (item['item_key'],)).fetchone()
            payload = json.loads(saved_payload[0])
            supplied = evidence.get('source_snapshot', {}).get('sheet_snapshot') or evidence.get('journal_source_snapshot')
            claimed_action = payload[9] if payload[9] else payload[8]
            if claimed_action != action or payload[1:4] != self._identity(item) or (supplied is not None and supplied != existing['source_snapshot']):
                return dict(state='conflict', item_key=item['item_key'], reason='Immutable claimed journal payload differs; no append')
            if existing['state'] == 'confirmed':
                return existing['receipt']
            return self.reconcile(item['item_key'])
        snapshot = evidence.get('source_snapshot', {}).get('sheet_snapshot') or evidence.get('journal_source_snapshot')
        if snapshot is None:
            saved = self.db.execute('SELECT snapshot_json FROM sig015_google_journal_sources WHERE item_key=?', (item['item_key'],)).fetchone()
            snapshot = json.loads(saved[0]) if saved else self._unknown_source(item, 'No pre-action sheet snapshot supplied; not reread after actions')
        if not isinstance(snapshot, dict) or snapshot.get('spreadsheet_id') != BOOK or snapshot.get('sheet_id') != 1707372995 or snapshot.get('identity') != self._identity(item):
            return dict(state='failed', reason='Snapshot scope/identity mismatch', item_key=item['item_key'])
        frozen = self.db.execute('SELECT snapshot_json FROM sig015_google_journal_sources WHERE item_key=?', (item['item_key'],)).fetchone()
        if frozen and json.loads(frozen[0]) != snapshot:
            return dict(state='failed', reason='Snapshot differs from durable first observation', item_key=item['item_key'])
        source = snapshot.get('values') if snapshot.get('state') == 'matched' else None
        if source is not None and (not isinstance(source, list) or len(source) != 8 or source[:3] != self._identity(item)):
            return dict(state='failed', reason='Snapshot identity/row mismatch', item_key=item['item_key'])
        original = [v if v is not None else '' for v in source[:7]] if source is not None else [*self._identity(item), item.get('article', ''), item.get('name', ''), '', '']
        try:
            self._layout()
            before = self._rows()
        except ValueError:
            return dict(state='failed', item_key=item['item_key'], reason='Journal header/layout mismatch with approved action column')
        except Exception as exc:
            return dict(state='failed', item_key=item['item_key'], reason='Preflight read unavailable: ' + type(exc).__name__)
        row = [self._now().astimezone(ZoneInfo('Europe/Moscow')).strftime('%d.%m.%Y'), *original]
        row += ([source[7] if source is not None and source[7] is not None else '', action]
                if self.action_index == 9 else [action, ''])
        receipt = dict(state='uncertain', item_key=item['item_key'],
                       original_quantity_reason=snapshot.get('reason', 'Original source observation preserved'),
                       checked_at=self._now().isoformat(), reason='Claim committed before append; never replay')
        if self.db.in_transaction:
            raise ValueError('Journal requires no outstanding caller transaction')
        # This commit is the write fence. Crashes after it may only reconcile.
        try:
            with self._transaction():
                self.db.execute('INSERT INTO sig015_google_journal VALUES(?,?,?,?,?,?,?,?)',
                                (item['item_key'], 'uncertain', _json(row), _json(snapshot),
                                 _json(evidence), None, _json(before), _json(receipt)))
                self._event(item['item_key'], receipt)
        except sqlite3.IntegrityError:
            # Another item/process already owns this key or identical row payload.
            return dict(state='conflict', item_key=item['item_key'], reason='Durable key/payload already claimed; no append')

        try:
            response = self.transport.append(row)
            if response['updates']['updatedRows'] != 1:
                raise ValueError('Append did not report exactly one row')
            raw = response['updates']['updatedRange']
            match = re.fullmatch(r"(?:'журнал'|журнал)!A([1-9][0-9]*):[IJ]([1-9][0-9]*)", raw)
            if not match or match[1] != match[2] or int(match[1]) <= len(before):
                raise ValueError('Invalid append target range')
            target = f"'журнал'!A{match[1]}:J{match[1]}"
            self._save(item['item_key'], 'uncertain', 'Append acknowledged; awaiting readback', target, append_response=response)
        except Exception as exc:
            return self._save(item['item_key'], 'uncertain', 'Append response unavailable: ' + type(exc).__name__)
        return self.reconcile(item['item_key'])

    def reconcile(self, item_key):
        """Only Google GETs. An absent row NEVER releases the at-most-once fence."""
        saved = self.db.execute('SELECT payload_json,baseline_json,target_range,state,receipt_json FROM sig015_google_journal WHERE item_key=?', (item_key,)).fetchone()
        if saved is None:
            return dict(state='failed', reason='No durable append claim', item_key=item_key)
        if saved[3] in ('confirmed', 'conflict'):
            return json.loads(saved[4])
        expected, before, target = json.loads(saved[0]), json.loads(saved[1]), saved[2]
        try:
            rows = self._rows()
            if rows[:len(before)] != before:
                return self._save(item_key, 'conflict', 'Journal baseline changed; manual attribution required', target)
            matches = [i for i, row in enumerate(rows[len(before):], len(before) + 1) if row == expected]
            if len(matches) > 1:
                return self._save(item_key, 'conflict', 'Multiple exact journal rows; attribution ambiguous', target)
            if len(matches) != 1:
                return self._save(item_key, 'uncertain', 'No exact row; no replay permitted', target)
            n = matches[0]
            found = f"'журнал'!A{n}:J{n}"
            if target and found != target:
                return self._save(item_key, 'conflict', 'Append target differs from matching row', target)
            readback = self.transport.get(found).get('values', [])
            if len(readback) != 1 or self._padded(readback[0]) != expected:
                return self._save(item_key, 'uncertain', 'Exact target readback incomplete or mismatched', found)
            return self._save(item_key, 'confirmed', 'Exact target readback verified', found,
                              readback=readback, original_source_preserved=True)
        except Exception as exc:
            return self._save(item_key, 'uncertain', 'Readback unavailable: ' + type(exc).__name__, target)

    def status(self, item_key) -> dict[str, Any] | None:
        row = self.db.execute('SELECT state,source_json,evidence_json,receipt_json FROM sig015_google_journal WHERE item_key=?', (item_key,)).fetchone()
        return dict(state=row[0], source_snapshot=json.loads(row[1]), evidence=json.loads(row[2]),
                    receipt=json.loads(row[3])) if row else None

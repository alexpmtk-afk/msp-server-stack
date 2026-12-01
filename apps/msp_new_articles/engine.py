"""Owner-approved new-article notifications and one-use duplicate mapping."""
import re
import hashlib
import json
import fcntl
import asyncio
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SOURCE_BOOK = '1gzFWe_EX0F9d8DMMxluUarYCkmgLcxk9C3tTLdLPljM'
SOURCE_TAB = 'Новые артикулы'
DUP_BOOK = '1ayg7A5y3xIziWfUkqj1mdVU7aJVYJqXPgvMb2gQ3I5M'
DUP_TAB = 'doubleArticle'
CHANNEL = -1003375632914
REMOTE = -1002485321031
TOPIC = 758
DISCUSSION = -1003493121508
OWNER = 639699477
PREFIX = 'mspnew:'


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def fingerprint(value):
    return hashlib.sha256(dumps(value).encode()).hexdigest()


def cell(row, column):
    return row[column] if column < len(row) else ''


def unique_header(rows, name, limit=1):
    found = [(r, c) for r, row in enumerate(rows[:limit]) for c, value in enumerate(row) if value == name]
    if len(found) != 1:
        raise ValueError('Missing or duplicate header: ' + name)
    return found[0]


def source_items(rows):
    columns = {name: unique_header(rows, name)[1] for name in ('id_market', 'id_shop', 'market_article', 'our_article')}
    output, seen = [], {}
    for index, row in enumerate(rows[1:], 2):
        values = {name: str(cell(row, col)) for name, col in columns.items()}
        if not any(values.values()):
            continue
        if values['id_market'] not in ('oz', 'wb') or values['id_shop'] not in ('laser', 'novok', 'ultra'):
            raise ValueError('Unknown marketplace or store')
        if not re.fullmatch(r'[0-9]+', values['market_article']) or not values['market_article'].strip('0') or not values['our_article']:
            raise ValueError('Missing exact source identifiers')
        item = dict(marketplace=values['id_market'], store=values['id_shop'], sku=values['market_article'], article=values['our_article'], row=index)
        identity = (item['marketplace'], item['store'], item['sku'])
        if identity in seen:
            if seen[identity] != item['article']:
                raise ValueError('Source identity conflict')
            continue
        seen[identity] = item['article']
        output.append(item)
    return output


def plan_pairs(items, snapshot):
    rows = snapshot['rows']
    ar, ac = unique_header(rows, 'Основной артикул', 2)
    cr, cc = unique_header(rows, 'Дубль артикула', 2)
    start = max(ar, cr) + 1
    pairs = list({item['article']: {'duplicate': item['article'], 'base': base_article(item['article'])} for item in items if base_article(item['article'])}.values())
    existing = {}
    for row in rows[start:]:
        duplicate = str(cell(row, cc))
        if duplicate:
            existing.setdefault(duplicate, []).append(str(cell(row, ac)))
    missing, already, conflicts = [], [], []
    for pair in pairs:
        bases = existing.get(pair['duplicate'], [])
        if not bases:
            missing.append(pair)
        elif all(value == pair['base'] for value in bases):
            already.append(pair)
        else:
            conflicts.append({**pair, 'existing_bases': bases})
    # The remaining business values must be empty; pre-filled formulas are retained.
    free = []
    for ri in range(start, snapshot['row_count']):
        row = rows[ri] if ri < len(rows) else []
        if cell(row, ac) or cell(row, cc):
            continue
        if any(value and not (isinstance(value, str) and value.startswith('=')) for value in row):
            continue
        free.append(ri)
    if len(free) < len(missing):
        raise ValueError('No free duplicate rows; no implicit expansion')
    requests, targets = [], []
    for pair, ri in zip(missing, free):
        targets.append({**pair, 'row': ri + 1, 'base_column': ac, 'duplicate_column': cc, 'original_row': list(rows[ri]) if ri < len(rows) else []})
        for column, value in ((ac, pair['base']), (cc, pair['duplicate'])):
            requests.append({'updateCells': {'start': {'sheetId': snapshot['sheet_id'], 'rowIndex': ri, 'columnIndex': column}, 'rows': [{'values': [{'userEnteredValue': {'stringValue': value}}]}], 'fields': 'userEnteredValue'}})
    return {'pairs': missing, 'already': already, 'conflicts': conflicts, 'rows': targets, 'body': {'requests': requests}, 'snapshot_hash': fingerprint(rows), 'can_edit': snapshot.get('can_edit', False)}


def is_signal(text):
    first = str(text or '').splitlines()[0] if text else ''
    return bool(re.fullmatch(r'[^\w]*Новые\s+артикулы\s*[-—–]\s*внести\s+в\s+таблицу\s*:?\s*', first, re.I))


def base_article(article):
    match = re.fullmatch(r'([^/]+)/([0-9]+)', article or '')
    if match and any(digit != '0' for digit in match[2]) and match[1].strip() == match[1]:
        return match[1]
    return None


def now():
    return datetime.now(timezone.utc).isoformat()


def verify_plan(plan, snapshot):
    ar, ac = unique_header(snapshot['rows'], 'Основной артикул', 2)
    cr, cc = unique_header(snapshot['rows'], 'Дубль артикула', 2)
    if ar > 1 or cr > 1:
        raise ValueError('Header moved')
    for target in plan['rows']:
        row = snapshot['rows'][target['row'] - 1] if target['row'] <= len(snapshot['rows']) else []
        if target['base_column'] != ac or target['duplicate_column'] != cc or cell(row, ac) != target['base'] or cell(row, cc) != target['duplicate']:
            raise ValueError('Exact duplicate pair readback mismatch')
        original = target['original_row']
        if any(cell(row, ci) != cell(original, ci) for ci in range(max(len(row), len(original))) if ci not in (ac, cc)):
            raise ValueError('Untouched duplicate row values or formulas changed')
    for pair in plan['already']:
        bases = [cell(row, ac) for row in snapshot['rows'][max(ar, cr) + 1:] if cell(row, cc) == pair['duplicate']]
        if not bases or any(base != pair['base'] for base in bases):
            raise ValueError('Previously present pair no longer matches')
    return {'verified': True, 'added': plan['pairs'], 'already': plan['already'], 'conflicts': plan['conflicts'], 'targets': plan['rows'], 'verified_at': now()}


class Uncertain(RuntimeError):
    pass


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as c:
            c.executescript('''
            CREATE TABLE IF NOT EXISTS new_article_cases(
                token TEXT PRIMARY KEY, source_post INTEGER UNIQUE NOT NULL, source_json TEXT NOT NULL,
                sid INTEGER NOT NULL, state TEXT NOT NULL, mid INTEGER, items_json TEXT,
                pending_json TEXT, plan_json TEXT, result_json TEXT, body TEXT, auth_json TEXT,
                error TEXT, next_at REAL NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS new_article_effects(
                key TEXT PRIMARY KEY, state TEXT NOT NULL, request_json TEXT NOT NULL,
                receipt_json TEXT, created_at TEXT NOT NULL);
            ''')

    @contextmanager
    def connect(self):
        c = sqlite3.connect(self.path, timeout=20)
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA busy_timeout=20000')
        try:
            with c:
                yield c
        finally:
            c.close()

    def case(self, token):
        with self.connect() as c:
            row = c.execute('SELECT * FROM new_article_cases WHERE token=?', (token,)).fetchone()
        return dict(row) if row else None

    def update(self, token, **fields):
        allowed = {'state', 'mid', 'items_json', 'pending_json', 'plan_json', 'result_json', 'body', 'auth_json', 'error', 'next_at', 'attempts'}
        if not set(fields) <= allowed:
            raise ValueError('Invalid case fields')
        with self.connect() as c:
            c.execute('UPDATE new_article_cases SET ' + ','.join(k + '=?' for k in fields) + ' WHERE token=?', [*fields.values(), token])

    def effect(self, key):
        with self.connect() as c:
            row = c.execute('SELECT * FROM new_article_effects WHERE key=?', (key,)).fetchone()
        return dict(row) if row else None

    def claim(self, key, request):
        with self.connect() as c:
            try:
                c.execute('INSERT INTO new_article_effects VALUES(?,?,?,?,?)', (key, 'entered', dumps(request), None, now()))
            except sqlite3.IntegrityError:
                raise Uncertain('Effect already entered; reconcile only') from None

    def receipt(self, key, state, receipt):
        with self.connect() as c:
            c.execute('UPDATE new_article_effects SET state=?,receipt_json=? WHERE key=?', (state, dumps(receipt), key))


def card_body(post, note=''):
    body = ('Появились новые артикулы. Требуется внести в таблицу.\n\n'
            'Новые артикулы — открыть таблицу:\nhttps://docs.google.com/spreadsheets/d/' + SOURCE_BOOK + '/edit#gid=1456182526\n\n'
            'Дубликаты артикулов — открыть таблицу:\nhttps://docs.google.com/spreadsheets/d/' + DUP_BOOK + '/edit#gid=0\n\n'
            'Исходный сигнал — открыть сообщение:\nhttps://t.me/c/3375632914/' + str(post))
    return body + ('\n\n' + note if note else '')


class Runtime:
    def __init__(self, store, transport, google_factory, bridge, root_resolver, config):
        self.store, self.transport, self.google_factory = store, transport, google_factory
        self.bridge, self.root_resolver, self.config = bridge, root_resolver, config

    def admit(self, source):
        cfg = self.config
        if not cfg['enabled'] or str(source['chat_id']) != str(CHANNEL) or not is_signal(source['text']):
            return None
        if source['message_id'] <= cfg['cutoff_message_id'] or datetime.fromisoformat(source['date_utc'].replace('Z', '+00:00')) < datetime.fromisoformat(cfg['enabled_at']):
            return None
        sid = self.bridge.ensure(source)
        with self.store.connect() as c:
            row = c.execute('SELECT token FROM new_article_cases WHERE source_post=?', (source['message_id'],)).fetchone()
            if row:
                return row['token']
            token = secrets.token_hex(12)
            c.execute('INSERT INTO new_article_cases(token,source_post,source_json,sid,state) VALUES(?,?,?,?,?)', (token, source['message_id'], dumps(source), sid, 'queued'))
        return token

    def send(self, key, chat, body, parent=None, keyboard=None):
        previous = self.store.effect(key)
        if previous:
            if previous['state'] == 'done':
                return json.loads(previous['receipt_json'])
            raise Uncertain('Telegram delivery uncertain')
        if len(body) > 4096:
            raise ValueError('Message length exceeds Telegram limit')
        args = {'chat_id': chat, 'text': body, 'disable_web_page_preview': 'true', 'disable_notification': 'false'}
        if chat == REMOTE:
            args['message_thread_id'] = TOPIC
        if parent is not None:
            args['reply_parameters'] = dumps({'message_id': parent, 'allow_sending_without_reply': False})
        self.store.claim(key, args)
        sent = self.transport('sendMessage', args)
        self.store.receipt(key, 'sent', sent)
        if sent.get('chat', {}).get('id') != chat or sent.get('text') != body or (chat == REMOTE and sent.get('message_thread_id') != TOPIC):
            raise Uncertain('Send target or text mismatch')
        if parent is not None and sent.get('reply_to_message', {}).get('message_id') != parent:
            raise Uncertain('Reply target mismatch')
        if keyboard is not None:
            readback = self.transport('editMessageReplyMarkup', {'chat_id': chat, 'message_id': sent['message_id'], 'reply_markup': dumps(keyboard)})
            if readback.get('reply_markup') != keyboard:
                raise Uncertain('Button not verified')
        else:
            try:
                readback = self.transport('editMessageText', {'chat_id': chat, 'message_id': sent['message_id'], 'text': body, 'disable_web_page_preview': 'true'})
            except RuntimeError as error:
                if 'message is not modified' not in str(error).lower():
                    raise
                readback = sent
        if readback.get('chat', {}).get('id') != chat or readback.get('message_id') != sent['message_id'] or readback.get('text') != body:
            raise Uncertain('Message readback mismatch')
        receipt = {'sent': sent, 'readback': readback}
        self.store.receipt(key, 'done', receipt)
        return receipt

    def accept(self, token, actor, chat, topic, mid, query_id):
        with self.store.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT * FROM new_article_cases WHERE token=?', (token,)).fetchone()
            if not row or row['state'] != 'waiting' or actor != OWNER or chat != REMOTE or topic != TOPIC or row['mid'] != mid:
                return False
            auth = {'actor_id': actor, 'chat_id': chat, 'topic': topic, 'message_id': mid, 'query_id': query_id, 'accepted_at': now()}
            c.execute("UPDATE new_article_cases SET state='accepted',auth_json=?,next_at=0 WHERE token=? AND state='waiting'", (dumps(auth), token))
        return True

    def remaining_keyboard(self,case,skip=None):
        rows=[]
        if skip!='duplicates' and case['state'] in ('card_ready','waiting') and json.loads(case['pending_json'] or '[]'):
            rows.append([{'text':'Внести дубли','callback_data':PREFIX+case['token']}])
        return {'inline_keyboard':rows}

    def notify(self, case):
        token = case['token']
        if case['state'] == 'queued':
            items, pending, note = [], [], ''
            try:
                google = self.google_factory()
                items = source_items(google.source())
                plan = plan_pairs(items, google.snapshot())
                pending = plan['pairs']
                if plan['conflicts']:
                    note = 'Есть конфликтующие сопоставления дублей: требуется проверка, они не будут перезаписаны.'
                if pending and not plan['can_edit']:
                    note += ('\n' if note else '') + 'Внесение дублей недоступно: нет права редактора таблицы дублей. Адрес: hermes-drive@marketplaces-mcp-drive-archive.iam.gserviceaccount.com'
                    pending = []
            except Exception as error:
                attempts = case['attempts'] + 1
                self.store.update(token, attempts=attempts, error=type(error).__name__, next_at=time.time() + 60)
                if attempts < 5:
                    return
                note = 'Проверка новых артикулов не завершена: ' + type(error).__name__ + '. Внесение не предлагалось.'
            self.store.update(token, state='card_ready', items_json=dumps(items), pending_json=dumps(pending), body=card_body(case['source_post'], note), next_at=0)
            case = self.store.case(token)
            self.bridge.record(case, 'pending', {'detail': note or 'Ожидает внесения', 'items': items})
        if self.config.get('nomenclature_enabled'):
            getattr(self,'prepare_import')(case)
            case=self.store.case(token)
        pending = json.loads(case['pending_json'])
        keyboard=self.remaining_keyboard(case)
        receipt = self.send(getattr(self,'card_key_override',None) or 'card:' + token, REMOTE, case['body'], keyboard=keyboard if keyboard['inline_keyboard'] else None)
        self.store.update(token, state='waiting' if pending else 'notified', mid=receipt['sent']['message_id'])
        case = self.store.case(token)
        if self.config.get('nomenclature_enabled'):getattr(self,'bind_import')(case)
        self.bridge.link(case, REMOTE, case['mid'])
        self.bridge.record(case, 'card_sent', receipt)

    def execute(self, case):
        token = case['token']
        if case['state'] == 'accepted':
            self.bridge.record(case, 'authorization', json.loads(case['auth_json']))
            key = 'disarm:' + token
            previous = self.store.effect(key)
            if not previous:
                keyboard=self.remaining_keyboard(case,skip='duplicates')
                args = {'chat_id': REMOTE, 'message_id': case['mid'], 'reply_markup': dumps(keyboard)}
                self.store.claim(key, args)
                result = self.transport('editMessageReplyMarkup', args)
                if result.get('reply_markup', {}).get('inline_keyboard',[])!=keyboard['inline_keyboard'] or result.get('text') != case['body'] or result.get('message_id') != case['mid'] or result.get('chat', {}).get('id') != REMOTE:
                    raise Uncertain('Button removal not verified')
                self.store.receipt(key, 'done', result)
            elif previous['state'] != 'done':
                raise Uncertain('Button edit needs reconciliation')
            # Resolve the exact discussion parent before attempting a business write.
            self.root_resolver(case['source_post'])
            google = self.google_factory()
            saved = {p['duplicate']: p['base'] for p in json.loads(case['pending_json'])}
            items = [i for i in json.loads(case['items_json']) if i['article'] in saved]
            plan = plan_pairs(items, google.snapshot())
            if not plan['can_edit']:
                raise PermissionError('No editor access')
            self.store.update(token, state='prepared', plan_json=dumps(plan))
            case = self.store.case(token)
        if case['state'] == 'prepared':
            plan = json.loads(case['plan_json'])
            key = 'write:' + token
            if plan['pairs'] and not self.store.effect(key):
                google = self.google_factory()
                try:
                    response = google.apply(plan, lambda: self.store.claim(key, plan))
                    self.store.receipt(key, 'submitted', response)
                except Exception:
                    if not self.store.effect(key):
                        raise
                    # A possibly accepted write is reconciled by exact reads only.
            self.store.update(token, state='checking')
            case = self.store.case(token)
        if case['state'] == 'checking':
            receipt = self.google_factory().verify(json.loads(case['plan_json']))
            self.store.update(token, state='verified', result_json=dumps(receipt), error=None)
            case = self.store.case(token)
            self.bridge.record(case, 'verified', receipt)
        if case['state'] in ('verified', 'waiting_parent'):
            receipt = json.loads(case['result_json'])
            self.bridge.record(case, 'verified', receipt)
            if receipt['added']:
                root = self.root_resolver(case['source_post'])
                text = 'Дубли внесены:\n' + '\n'.join(p['duplicate'] + ' → ' + p['base'] for p in receipt['added'])
                if receipt['conflicts']:
                    text += '\n\nНе внесены из-за конфликта:\n' + '\n'.join(p['duplicate'] for p in receipt['conflicts'])
                comment = self.send('comment:' + token, DISCUSSION, text, parent=root)
                self.bridge.record(case, 'comment_sent', comment)
            self.store.update(token, state='done', next_at=0)

    def tick(self):
        with self.store.path.with_suffix('.new-articles.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            with self.store.connect() as c:
                row = c.execute("SELECT * FROM new_article_cases WHERE state IN ('queued','card_ready','accepted','prepared','checking','verified','waiting_parent') AND next_at<=? ORDER BY source_post LIMIT 1", (time.time(),)).fetchone()
            if not row:
                return
            case = dict(row)
            try:
                if case['state'] in ('queued', 'card_ready'):
                    self.notify(case)
                else:
                    self.execute(case)
            except Exception as error:
                case = self.store.case(case['token'])
                uncertain = isinstance(error, Uncertain) or any(self.store.effect(prefix + case['token']) and self.store.effect(prefix + case['token'])['state'] != 'done' for prefix in ('card:', 'comment:', 'disarm:'))
                state = 'uncertain' if uncertain else case['state']
                self.store.update(case['token'], state=state, error=type(error).__name__, next_at=time.time() + 60)
                self.bridge.record(self.store.case(case['token']), 'unknown' if uncertain else 'pending', {'detail': 'Требуется сверка результата' if uncertain else 'Ожидает безопасной проверки', 'error_type': type(error).__name__})


def build_handler(runtime, stop):
    async def handler(update, context):
        query = getattr(update, 'callback_query', None)
        nom=bool(query and str(query.data or '').startswith('mspnewnom:'))
        if query and (str(query.data or '').startswith(PREFIX) or nom):
            try:
                token = str(query.data).split(':',1)[1]
                message = query.message
                actor = query.from_user
                if not re.fullmatch('[0-9a-f]{24}', token) or not message or not actor or actor.is_bot or getattr(getattr(message, 'from_user', None), 'id', None) != context.bot.id:
                    await query.answer('Этот запрос недоступен.', show_alert=True)
                    return
                action=getattr(runtime,'accept_import',None) if nom else runtime.accept
                accepted = await asyncio.to_thread(action, token, actor.id, message.chat_id, getattr(message, 'message_thread_id', None), message.message_id, query.id) if action else False
                await query.answer(('Принято. Вношу артикулы.' if nom else 'Принято. Вношу дубли.') if accepted else 'Запрос недоступен или уже принят.', show_alert=not accepted)
            finally:
                raise stop
        post = getattr(update, 'channel_post', None)
        if post and post.chat_id == CHANNEL and not getattr(update, 'edited_channel_post', None):
            await asyncio.to_thread(runtime.admit, {'chat_id': str(post.chat_id), 'message_id': post.message_id, 'date_utc': post.date.astimezone(timezone.utc).isoformat(), 'text': post.text or post.caption or ''})
    return handler

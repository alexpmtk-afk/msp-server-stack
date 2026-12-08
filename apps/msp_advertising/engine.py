"""Durable WB advertising signal workflow, no implicit external transport."""
import re

CHANNEL = -1003375632914
OWNER_CHAT = -1002485321031
OWNER_THREAD = 758
DISCUSSION_CHAT = -1003493121508
TITLES = {'SIG-021': 'Превышен расход по РК', 'SIG-022': 'Аномально высокий ДРР'}
ACTIVE = ('активна', 'активна, без ФБО')
PAUSED = 'отключена временно'


def parse(text):
    lines = text.splitlines()
    if not lines:
        return None
    title = re.sub(r'^[^\w]+', '', lines[0]).strip()
    codes = [code for code, name in TITLES.items() if re.fullmatch(re.escape(name) + r'\s*:?(?:\s+(?:https?://\S+|@[A-Za-z0-9_]+))*\s*', title)]
    if not codes:
        return None
    ids = []
    for line in lines[1:]:
        market = re.fullmatch(r'РК\s+([A-Za-z]+)\s*', line.strip(), re.I)
        if market and market[1].lower() != 'wb':
            raise ValueError('Площадка сигнала не Wildberries; действие запрещено')
        # A comma followed by a new campaign token separates campaigns;
        # decimal commas inside the metric are not separators.
        for token in re.split(r',\s*(?=[0-9]+_)', line.strip()):
            match = re.fullmatch(r'([0-9]+)_([^\s]+)', token.strip())
            if match:
                cid = int(match[1])
                if not 1 <= cid <= 9223372036854775807:
                    raise ValueError('ID РК вне разрешённого диапазона')
                if cid not in ids:
                    ids.append(cid)
    if not ids:
        raise ValueError('В сигнале не найдены однозначные ID РК')
    return codes[0], ids


import json
import math
import sqlite3
import fcntl
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def instant(value):
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        raise ValueError('Timestamp requires explicit timezone')
    return dt


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def applicable(code, snapshot):
    k, m = snapshot.get('spend'), snapshot.get('drr')
    if snapshot.get('status') not in ACTIVE or not number(k):
        return False
    if code == 'SIG-021':
        return (number(m) and m > .1 and k > 3000) or (bool(snapshot.get('drr_error')) and k > 2000)
    return code == 'SIG-022' and number(m) and m > .25 and k > 1000


def error_info(exc):
    result = {'error_type': type(exc).__name__, 'detail': str(exc)[:500]}
    for key in ('http_code', 'status_code', 'raw', 'retry_after'):
        value = getattr(exc, key, None)
        if value is not None:
            result[key] = value
    return result


SCHEMA = '''
CREATE TABLE IF NOT EXISTS advertising_sources (
 id INTEGER PRIMARY KEY, message_id INTEGER UNIQUE NOT NULL, signal_type TEXT NOT NULL,
 source_json TEXT NOT NULL, body TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS advertising_episodes (
 id INTEGER PRIMARY KEY, campaign_id INTEGER NOT NULL, snapshot_json TEXT NOT NULL,
 pause_state TEXT NOT NULL DEFAULT 'pending', google_state TEXT NOT NULL DEFAULT 'pending',
 result_json TEXT, created_at TEXT NOT NULL, finished_at TEXT, inactive_verified INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS advertising_campaign_episode ON advertising_episodes(campaign_id,id);
CREATE TABLE IF NOT EXISTS advertising_items (
 source_id INTEGER NOT NULL REFERENCES advertising_sources(id), campaign_id INTEGER NOT NULL,
 episode_id INTEGER REFERENCES advertising_episodes(id), business_state TEXT NOT NULL DEFAULT 'pending',
 snapshot_json TEXT, result_json TEXT, PRIMARY KEY(source_id,campaign_id));
CREATE TABLE IF NOT EXISTS advertising_effects (
 key TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL, started_at TEXT NOT NULL,
 finished_at TEXT, receipt_json TEXT);
CREATE TABLE IF NOT EXISTS advertising_history (
 id INTEGER PRIMARY KEY, source_id INTEGER, campaign_id INTEGER, episode_id INTEGER,
 stage TEXT NOT NULL, at TEXT NOT NULL, payload_json TEXT NOT NULL);
'''


class Store:
    """Schema changes are explicit installer work; runtime never migrates DB."""
    @staticmethod
    def initialize(path):
        c = sqlite3.connect(path)
        try:
            c.executescript(SCHEMA)
            c.commit()
        finally:
            c.close()

    def __init__(self, path):
        self.path = Path(path)
        if not self.path.is_file():
            raise FileNotFoundError('Existing shared registry required')

    @contextmanager
    def connect(self):
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
        try:
            with c:
                yield c
        finally:
            c.close()

    def rows(self, sql, args=()):
        with self.connect() as c:
            return [dict(row) for row in c.execute(sql, args)]

    def items(self):
        return self.rows('SELECT * FROM advertising_items ORDER BY source_id,campaign_id')

    def effect_states(self):
        return self.rows('SELECT * FROM advertising_effects ORDER BY key')

    def event(self, source, cid, episode, stage, payload):
        with self.connect() as c:
            c.execute('INSERT INTO advertising_history(source_id,campaign_id,episode_id,stage,at,payload_json) VALUES(?,?,?,?,?,?)', (source, cid, episode, stage, now(), dumps(payload)))

    def claim(self, key, kind):
        with self.connect() as c:
            entered = c.execute('INSERT OR IGNORE INTO advertising_effects(key,kind,state,started_at) VALUES(?,?,?,?)', (key, kind, 'claimed', now())).rowcount == 1
            if entered:
                c.execute('INSERT INTO advertising_history(stage,at,payload_json) VALUES(?,?,?)', ('effect_claim', now(), dumps({'key': key, 'kind': kind})))
            return entered

    def receipt(self, key, state, payload):
        with self.connect() as c:
            c.execute('INSERT INTO advertising_history(stage,at,payload_json) VALUES(?,?,?)', ('effect_receipt', now(), dumps({'key': key, 'state': state, 'receipt': payload})))
            c.execute('UPDATE advertising_effects SET state=?,finished_at=?,receipt_json=? WHERE key=?', (state, now(), dumps(payload), key))


class Runtime:
    def __init__(self, store, google, pause, transport, discussion_root, config, bridge=None):
        self.store, self.google, self.pause = store, google, pause
        self.transport, self.discussion_root, self.config = transport, discussion_root, dict(config)
        self.bridge = bridge
        instant(self.config['cutoff_at'])

    def admit(self, source):
        if str(source['chat_id']) != str(CHANNEL):
            return False
        if source['message_id'] <= self.config['cutoff_message_id'] or instant(source['date_utc']) <= instant(self.config['cutoff_at']):
            return False
        rejected_body = None
        try:
            parsed = parse(source['text'])
        except ValueError as exc:
            from zoneinfo import ZoneInfo
            code = next(c for c, title in TITLES.items() if title in source['text'].splitlines()[0])
            ids = []
            stamp = datetime.now(ZoneInfo('Europe/Moscow')).strftime('%d.%m.%Y %H:%M:%S МСК')
            rejected_body = dumps(['Сигнал: ' + TITLES[code] + '\nПауза не отправлена: ' + str(exc) + '.\nПроверка: ' + stamp])
        else:
            if parsed is None:
                return False
            code, ids = parsed
        with self.store.connect() as c:
            inserted = c.execute('INSERT OR IGNORE INTO advertising_sources(message_id,signal_type,source_json,created_at,body) VALUES(?,?,?,?,?)', (source['message_id'], code, dumps(source), now(), rejected_body)).rowcount
            if not inserted:
                return False
            sid = c.execute('SELECT id FROM advertising_sources WHERE message_id=?', (source['message_id'],)).fetchone()[0]
            for cid in ids:
                c.execute('INSERT INTO advertising_items(source_id,campaign_id) VALUES(?,?)', (sid, cid))
        return True

    def tick(self):
        # One process/thread owns workflow at a time, including transport calls.
        with open(str(self.store.path) + '.advertising.lock', 'a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            for source in self.store.rows('SELECT * FROM advertising_sources ORDER BY id'):
                items = self.store.rows('SELECT * FROM advertising_items WHERE source_id=? ORDER BY campaign_id', (source['id'],))
                for item in items:
                    if item['business_state'] == 'pending':
                        self.process(source, item)
                self.deliver(source)

    def finish_item(self, item, snapshot, result, episode=None):
        with self.store.connect() as c:
            c.execute('UPDATE advertising_items SET business_state=?,snapshot_json=?,result_json=?,episode_id=? WHERE source_id=? AND campaign_id=?', (result['status'], dumps(snapshot), dumps(result), episode, item['source_id'], item['campaign_id']))
        self.store.event(item['source_id'], item['campaign_id'], episode, 'business_result', result)

    def process(self, source, item):
        cid = item['campaign_id']
        try:
            snapshot = self.google.snapshot(cid)
            if snapshot.get('campaign_id') != cid:
                raise ValueError('Google campaign identity mismatch')
        except Exception as exc:
            failure = error_info(exc)
            # A new source's read failure is not a result of an old pause.
            # Recover only this item's unfinished episode with a confirmed receipt.
            known = self.store.rows('SELECT * FROM advertising_episodes WHERE id=? AND campaign_id=? AND finished_at IS NULL AND result_json IS NULL', (item['episode_id'], cid))
            if known:
                episode = known[0]
                pause = self.store.rows('SELECT * FROM advertising_effects WHERE key=? AND kind=? AND state=?', ('pause:' + str(episode['id']), 'mcp_pause', 'done'))
                if pause:
                    raw = json.loads(pause[0]['receipt_json'] or '{}')
                    original = json.loads(episode['snapshot_json'])
                    confirmed = raw.get('status') == 'paused' and type(raw.get('campaign_id')) is int and raw['campaign_id'] == cid and original.get('campaign_id') == cid and type(raw.get('blockid')) is int and raw['blockid'] == original.get('expected_blockid')
                    if confirmed:
                        result = {'status': 'paused', 'detail': 'Пауза WB подтверждена.', 'google': 'Статус Google не подтверждён: ' + failure['detail'], 'pause': raw, 'google_error': failure}
                        self.complete_episode(episode, item, {}, result)
                        return
            self.finish_item(item, {}, dict(status='failed', detail='Проверка таблицы не выполнена: ' + failure['detail'], error=failure), item['episode_id'])
            return
        self.store.event(source['id'], cid, None, 'sheet_observation', snapshot)
        # The latest episode is shared by both SIGs, even after an unknown send.
        # Only an inactive state positively read back after OUR pause, followed
        # by a newer source and a fresh active row, permits another episode.
        with self.store.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT * FROM advertising_episodes WHERE campaign_id=? ORDER BY id DESC LIMIT 1', (cid,)).fetchone()
            episode = dict(row) if row else None
            source_at = instant(json.loads(source['source_json'])['date_utc'])
            reactivated = episode and episode['inactive_verified'] and episode['finished_at'] and source_at > instant(episode['finished_at']) and snapshot.get('status') in ACTIVE
            if item['episode_id']:
                episode = dict(c.execute('SELECT * FROM advertising_episodes WHERE id=?', (item['episode_id'],)).fetchone())
            elif not episode or reactivated:
                if not applicable(source['signal_type'], snapshot):
                    episode = None
                elif type(snapshot.get('expected_blockid')) is not int or snapshot['expected_blockid'] <= 0:
                    episode = None
                else:
                    c.execute('INSERT INTO advertising_episodes(campaign_id,snapshot_json,created_at) VALUES(?,?,?)', (cid, dumps(snapshot), now()))
                    episode = dict(c.execute('SELECT * FROM advertising_episodes WHERE id=last_insert_rowid()').fetchone())
            if episode:
                c.execute('UPDATE advertising_items SET episode_id=? WHERE source_id=? AND campaign_id=?', (episode['id'], source['id'], cid))
        if not episode:
            detail = 'Условие сигнала по текущей таблице больше не выполняется; пауза не отправлена.'
            status = 'skipped'
            if snapshot.get('status') not in ACTIVE:
                detail = 'Статус кампании в таблице: ' + str(snapshot.get('status')) + '; активность не подтверждена, пауза не отправлена.'
            elif not number(snapshot.get('spend')):
                detail = 'Расход не подтверждён числом; условие не установлено, пауза не отправлена.'
            elif not number(snapshot.get('drr')) and not snapshot.get('drr_error'):
                detail = 'ДРР не подтверждён числом или фактической ошибкой Sheets; условие не установлено, пауза не отправлена.'
            if applicable(source['signal_type'], snapshot):
                status, detail = 'failed', 'Кабинет таблицы не сопоставлен однозначно; пауза не отправлена.'
            self.finish_item(item, snapshot, dict(status=status, detail=detail))
            return
        eid = episode['id']
        if episode['result_json']:
            self.finish_item(item, snapshot, json.loads(episode['result_json']), eid)
            return
        key = 'pause:' + str(eid)
        existing = self.store.rows('SELECT * FROM advertising_effects WHERE key=?', (key,))
        if not existing:
            original = json.loads(episode['snapshot_json'])
            if not applicable(source['signal_type'], snapshot) or snapshot.get('expected_blockid') != original.get('expected_blockid') or snapshot.get('cabinet') != original.get('cabinet'):
                self.finish_item(item, snapshot, {'status': 'skipped', 'detail': 'Условие/кабинет изменились до отправки; пауза не отправлена.'}, eid)
                return
        if self.store.claim(key, 'mcp_pause'):
            self.store.event(source['id'], cid, eid, 'pause_started', {'campaign_id': cid})
            try:
                response = self.pause(cid)
            except Exception as exc:
                response = dict(status='unknown', **error_info(exc))
            self.store.receipt(key, 'done', response)
        else:
            effect = self.store.rows('SELECT * FROM advertising_effects WHERE key=?', (key,))[0]
            response = json.loads(effect['receipt_json']) if effect['receipt_json'] else {'status': 'unknown', 'detail': 'Прервано после фиксации попытки; требуется ручная проверка WB, без повтора.'}
        status = response.get('status', 'unknown')
        if status not in ('paused', 'unchanged', 'failed', 'unknown'):
            status = 'unknown'
        if status == 'paused' and (type(response.get('campaign_id')) is not int or response['campaign_id'] != cid or type(response.get('blockid')) is not int or response['blockid'] != snapshot.get('expected_blockid')):
            status = 'unknown'
            response = dict(response, identity_error='Кабинет/ID ответа MCP не совпал с таблицей')
        with self.store.connect() as c:
            c.execute('UPDATE advertising_episodes SET pause_state=? WHERE id=?', (status, eid))
        self.store.event(source['id'], cid, eid, 'pause_result', response)
        if status != 'paused':
            descriptions = {'unchanged': 'WB оставил прежний статус; пауза не подтверждена.', 'failed': 'Пауза не выполнена.', 'unknown': 'Исход паузы неизвестен; нужна ручная проверка WB, без повтора.'}
            detail = descriptions[status]
            reason = response.get('identity_error') or response.get('detail') or response.get('error')
            if reason:
                detail += ' ' + str(reason)[:250]
            if response.get('http_code') or response.get('status_code'):
                detail += ' HTTP ' + str(response.get('http_code') or response.get('status_code')) + '.'
            result = {'status': status, 'detail': detail, 'google': 'Статус Google не изменён.', 'pause': response}
            self.complete_episode(episode, item, snapshot, result)
            return
        gkey = 'google:' + str(eid)
        google_error, raw, verified = None, None, None
        if self.store.claim(gkey, 'google_status'):
            try:
                # Adapter re-reads the full named tab and verifies exact row
                # identity immediately before the one-cell request.
                raw = self.google.apply(cid, snapshot)
                self.store.receipt(gkey, 'sent', {'raw': raw})
            except Exception as exc:
                google_error = error_info(exc)
                self.store.receipt(gkey, 'unknown', google_error)
        # A claimed/sent/unknown Google attempt is READ ONLY on recovery.
        try:
            verified = self.google.snapshot(cid)
            ok = verified.get('campaign_id') == cid and verified.get('status') == PAUSED and verified.get('expected_blockid') == snapshot.get('expected_blockid')
        except Exception as exc:
            google_error, ok = error_info(exc), False
        receipt = {'raw': raw, 'readback': verified, 'error': google_error}
        self.store.receipt(gkey, 'verified' if ok else 'unknown', receipt)
        self.store.event(source['id'], cid, eid, 'google_result', receipt)
        result = {'status': 'paused', 'detail': 'Пауза WB подтверждена.', 'google': 'Статус Google: отключена временно — подтверждён.' if ok else 'Статус Google не подтверждён; без повторной записи.', 'pause': response, 'google_verified': ok, 'google_readback_at': verified.get('observed_at') if ok else None, 'google_error': google_error}
        self.complete_episode(episode, item, snapshot, result, ok)

    def complete_episode(self, episode, item, snapshot, result, inactive=False):
        with self.store.connect() as c:
            c.execute('UPDATE advertising_episodes SET google_state=?,result_json=?,finished_at=?,inactive_verified=? WHERE id=?', ('verified' if inactive else 'not_confirmed', dumps(result), now(), int(inactive), episode['id']))
        self.finish_item(item, snapshot, result, episode['id'])

    def body(self, source, items):
        from zoneinfo import ZoneInfo
        heading = 'Сигнал: ' + TITLES[source['signal_type']]
        lines, cabinet = [heading, 'Wildberries'], None
        def value(s, key, missing):
            v = s.get(key)
            if v is None:
                return missing
            return str(v)
        for item in sorted(items, key=lambda i: (json.loads(i['snapshot_json'] or '{}').get('cabinet') or '', i['campaign_id'])):
            s = json.loads(item['snapshot_json'] or '{}')
            r = json.loads(item['result_json'])
            name = s.get('cabinet') or 'Кабинет не установлен'
            if name != cabinet:
                lines.append(name)
                cabinet = name
            m = s.get('drr')
            drr = (format(m * 100, '.6g') + '%') if number(m) else str(m) if m is not None else ('Ошибка Sheets: ' + str(s['drr_error'].get('type', 'unknown'))) if s.get('drr_error') else 'не установлен'
            observed = instant(s.get('observed_at') or now()).astimezone(ZoneInfo('Europe/Moscow')).strftime('%d.%m.%Y %H:%M:%S МСК')
            lines.extend(['РК ' + str(item['campaign_id']), 'Затраты на рекламу: ' + value(s, 'spend', 'не установлены'), 'ДРР: ' + drr, 'Заказы, сумма по таблице: ' + value(s, 'orders_sum', 'не установлена'), r['detail'], r.get('google', 'Статус Google не изменён.'), 'Проверка: ' + observed, ''])
        chunks, current = [], ''
        for line in lines:
            # Imported legal names and errors must never make an unsendable part.
            line = line[:1000]
            candidate = current + ('\n' if current else '') + line
            if len(candidate.encode('utf-16-le')) // 2 > 3500:
                chunks.append(current)
                current = heading + '\nWildberries\n' + (cabinet or '') + '\n' + line
            else:
                current = candidate
        if current:
            chunks.append(current.rstrip())
        return chunks

    def send(self, key, args):
        if not self.store.claim(key, 'telegram_delivery'):
            return
        sent = None
        try:
            sent = self.transport('sendMessage', args)
            self.store.receipt(key, 'sent', {'send': sent, 'request': args})
            if sent.get('text') != args['text'] or str(sent.get('chat', {}).get('id')) != str(args['chat_id']) or not sent.get('message_id'):
                raise ValueError('Telegram send identity mismatch')
            if 'reply_to_message_id' in args and sent.get('reply_to_message', {}).get('message_id') != args['reply_to_message_id']:
                raise ValueError('Telegram exact original reply not verified')
            try:
                checked = self.transport('editMessageText', {'chat_id': args['chat_id'], 'message_id': sent['message_id'], 'text': args['text']})
            except RuntimeError as exc:
                if 'message is not modified' not in str(exc).lower():
                    raise
                checked = {'message_id': sent['message_id'], 'chat': sent['chat'], 'text': args['text'], 'same_text_readback': True}
            if checked.get('text') != args['text'] or checked.get('message_id') != sent['message_id'] or str(checked.get('chat', {}).get('id')) != str(args['chat_id']):
                raise ValueError('Telegram readback mismatch')
            self.store.receipt(key, 'verified', {'send': sent, 'readback': checked, 'request': args})
        except Exception as exc:
            self.store.receipt(key, 'unknown', {'send': sent, 'request': args, 'error': error_info(exc)})

    def project(self, source):
        if self.bridge:
            for item in self.store.rows('SELECT * FROM advertising_items WHERE source_id=?', (source['id'],)):
                self.bridge.project(source, item)

    def deliver(self, source):
        self.project(source)
        items = self.store.rows('SELECT * FROM advertising_items WHERE source_id=? ORDER BY campaign_id', (source['id'],))
        if any(item['business_state'] == 'pending' for item in items):
            return
        bodies = json.loads(source['body']) if source['body'] else self.body(source, items)
        with self.store.connect() as c:
            c.execute('UPDATE advertising_sources SET body=COALESCE(body,?) WHERE id=?', (dumps(bodies), source['id']))
        for part, body in enumerate(bodies):
            self.send('owner:' + str(source['id']) + ':' + str(part), {'chat_id': OWNER_CHAT, 'message_thread_id': OWNER_THREAD, 'text': body, 'disable_web_page_preview': 'true'})
        try:
            parent = self.discussion_root(source['message_id'])
        except ValueError:
            return  # Wait for the existing archive to receive the automatic parent.
        for part, body in enumerate(bodies):
            self.send('comment:' + str(source['id']) + ':' + str(part), {'chat_id': DISCUSSION_CHAT, 'reply_to_message_id': parent, 'text': body, 'disable_web_page_preview': 'true'})
        self.project(source)


def build_handler(runtime, stop):
    async def handler(update, context):
        post = getattr(update, 'channel_post', None)
        if post is None or str(post.chat.id) != str(CHANNEL):
            return
        text = post.text or post.caption or ''
        source = {'chat_id': CHANNEL, 'message_id': post.message_id, 'date_utc': post.date.isoformat(), 'text': text}
        try:
            runtime.admit(source)
        except ValueError as exc:
            runtime.store.event(None, None, None, 'source_rejected', {'source': source, 'error': error_info(exc)})
        # The existing archive collector runs later (-95). Do not stop dispatch:
        # its read-only channel hook already excludes these posts from LLM work.
    return handler

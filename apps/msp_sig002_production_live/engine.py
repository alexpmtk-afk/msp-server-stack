"""Durable SIG-002 production chain. No price execution, Telegram polling or idle AI."""
from __future__ import annotations
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import re
from pathlib import Path
import sqlite3
import sys
import time

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / 'production-correspondence'))
from runtime import Book

OWNER_TARGET = (-1002485321031, 758)
TABLE_ONLY_SOURCES = frozenset({'wood'})  # Owner: no wood contacts yet, 02.12.2026.
ROUTES = {
    'sewing': {'handles': ['lubov_artamonova1', 'kezim3000'], 'target': (-1002138996472, 1)},
    'metal': {'handles': ['mvn_antlazer', 'nixonkos'], 'target': (-1002126220691, 5)},
}
DDL = '''
CREATE TABLE IF NOT EXISTS ingress(message_id INTEGER,fingerprint TEXT,date_utc TEXT,text TEXT,status TEXT DEFAULT 'queued',error TEXT,PRIMARY KEY(message_id,fingerprint));
CREATE TABLE IF NOT EXISTS cases(id TEXT PRIMARY KEY,status TEXT NOT NULL,data_json TEXT NOT NULL,updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS case_sources(case_id TEXT,message_id INTEGER,PRIMARY KEY(case_id,message_id));
CREATE TABLE IF NOT EXISTS deliveries(key TEXT PRIMARY KEY,case_id TEXT,chat_id INTEGER,topic_id INTEGER,text TEXT,status TEXT,receipt TEXT);
CREATE TABLE IF NOT EXISTS handled_inputs(case_id TEXT,chat_id INTEGER,message_id INTEGER,text_hash TEXT,PRIMARY KEY(case_id,chat_id,message_id,text_hash));
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,case_id TEXT,kind TEXT,payload TEXT,at TEXT);
CREATE TABLE IF NOT EXISTS interpretations(input_key TEXT PRIMARY KEY,case_id TEXT,handle TEXT,result TEXT,at TEXT);
CREATE TABLE IF NOT EXISTS delivery_intents(key TEXT PRIMARY KEY,kwargs_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS context_queries(key TEXT PRIMARY KEY,chat_id INTEGER,source_json TEXT,candidates_json TEXT,status TEXT);
CREATE TABLE IF NOT EXISTS reminders(case_id TEXT PRIMARY KEY,due_date TEXT NOT NULL,data_json TEXT NOT NULL,status TEXT NOT NULL,retry_at REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS arrival_checks(case_id TEXT PRIMARY KEY,due_date TEXT NOT NULL,data_json TEXT NOT NULL,status TEXT NOT NULL,retry_at REAL NOT NULL DEFAULT 0);
'''

def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')

def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)

def fingerprint(value):
    return hashlib.sha256(dumps(value).encode()).hexdigest()

def display_date(value):
    return date.fromisoformat(value).strftime('%d.%m.%Y') if value else 'не установлена'

@contextmanager
def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(path, timeout=20)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA journal_mode=WAL')
    db.executescript(DDL)
    path.chmod(0o600)
    try:
        with db:
            yield db
    finally:
        db.close()

class DeliveryUncertain(RuntimeError):
    pass

class Engine:
    def __init__(self, path, book, *, sender, interpreter, registry_sink, evaluator=None, clock=time.time,
                 recover=False, markup_provider=None, markup_binder=None, arrival_reader=None):
        self.path, self.book = Path(path), book
        self.sender, self.interpreter, self.registry_sink = sender, interpreter, registry_sink
        self.evaluator, self.clock = evaluator, clock
        self.arrival_reader = arrival_reader
        self.markup_provider, self.markup_binder = markup_provider, markup_binder
        with connect(self.path) as db:
            if recover:
                db.execute("UPDATE deliveries SET status='uncertain' WHERE status='sending'")
            rows = db.execute("SELECT id,data_json FROM cases WHERE status IN ('dispatching','analyzing')").fetchall() if recover else []
            for row in rows:
                case = json.loads(row['data_json'])
                case['status'] = 'waiting' if row['id'] and case.get('dispatched') else 'queued'
                db.execute('UPDATE cases SET status=?,data_json=? WHERE id=?', (case['status'], dumps(case), row['id']))

    def case(self, case_id):
        with connect(self.path) as db:
            row = db.execute('SELECT data_json,status FROM cases WHERE id=?', (case_id,)).fetchone()
            if not row:
                raise KeyError(case_id)
            return dict(json.loads(row['data_json']), status=row['status'])

    def _save(self, case, status=None):
        if status is not None:
            case['status'] = status
        with connect(self.path) as db:
            db.execute('INSERT INTO cases VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,data_json=excluded.data_json,updated_at=excluded.updated_at',
                       (case['id'], case['status'], dumps(case), utcnow()))

    def _record(self, case, kind, payload):
        # Central registry is a required sink, never bypassed silently.
        self.registry_sink(case, kind, payload)
        with connect(self.path) as db:
            db.execute('INSERT INTO events(case_id,kind,payload,at) VALUES(?,?,?,?)', (case['id'], kind, dumps(payload), utcnow()))

    @staticmethod
    def contact_plan(item):
        if item.get('decision') != 'RAISE' or not item.get('boundary') or item.get('source_errors'):
            return None
        boundary = date.fromisoformat(item['boundary'])
        rows = [r for r in item.get('rows', []) if r.get('assessment') == 'after_boundary'
                and Decimal(r.get('remaining_qty') or '0') > 0 and r.get('confirmed_date')]
        if not rows:
            return None
        earliest = min(date.fromisoformat(r['confirmed_date']) for r in rows)
        matching = [r for r in rows if date.fromisoformat(r['confirmed_date']) == earliest]
        routes = {r.get('source') for r in matching}
        if routes & TABLE_ONLY_SOURCES:
            return None
        if len(routes) != 1 or not routes.issubset(ROUTES) or not 1 <= (earliest - boundary).days <= 10:
            return None
        return {'route': next(iter(routes)), 'planned_date': earliest.isoformat(), 'party_rows': matching}

    def admit(self, mid, source_date, text, item):
        scopes = sorted((str(r.get('marketplace') or ''), str(r.get('store') or ''))
                        for r in item.get('listings', []))
        # Existing source/card identity is immutable, including pre-rule cases.
        # Neither a fresh import nor edited text may re-arm its correspondence.
        with connect(self.path) as db:
            prior = db.execute('SELECT c.id,c.data_json FROM cases c JOIN case_sources s ON s.case_id=c.id WHERE s.message_id=?', (mid,)).fetchall()
        for row in prior:
            previous = json.loads(row['data_json'])
            previous_scopes = sorted((str(r.get('marketplace') or ''), str(r.get('store') or ''))
                                     for r in previous.get('evidence', {}).get('listings', []))
            if str(previous.get('sku') or '') == str(item.get('sku') or '') and previous_scopes == scopes:
                return row['id']
        plan = self.contact_plan(item)
        identity = [str(item.get('internal_article') or item.get('sku')).strip().casefold(),
                    item.get('boundary'), plan['route'] if plan else None,
                    plan['planned_date'] if plan else None]
        signal_at = datetime.fromisoformat(source_date.replace('Z', '+00:00'))
        if signal_at.tzinfo is None:
            raise ValueError('Timezone-aware source date required')
        if signal_at >= datetime(2026, 11, 19, 21, tzinfo=timezone.utc):
            # SIG002_NEW_SIGNAL_CYCLE_V1_20261119: 20.11.2026 00:00 MSK.
            # A new source is a new cycle, never a replay of an old delivery.
            identity.extend(['source_cycle_v1', mid, str(item.get('sku') or ''), scopes])
        elif plan is None:
            identity.append(mid)
        case_id = fingerprint(identity)[:24]
        with connect(self.path) as db:
            exists = db.execute('SELECT 1 FROM cases WHERE id=?', (case_id,)).fetchone()
            db.execute('INSERT OR IGNORE INTO case_sources VALUES(?,?)', (case_id, mid))
        if exists:
            case = self.case(case_id)
            self._record(case, 'related_signal', {'message_id': mid})
            return case_id
        listing = (item.get('listings') or [{}])[0]
        case = {'id': case_id, 'status': 'queued' if plan else 'reporting', 'source_mid': mid,
                'source_date': source_date, 'source_text': text, 'source_fingerprint': hashlib.sha256(text.encode()).hexdigest(),
                'article': item.get('internal_article') or '', 'product_name': listing.get('product_name') or '',
                'sku': item.get('sku'), 'boundary': item.get('boundary'), 'evidence': item,
                'route': plan['route'] if plan else None, 'planned_date': plan['planned_date'] if plan else None,
                'prefix': 'sig002-live:' + case_id + ':', 'responder': None, 'agreed_date': None,
                'agreed_quantity': None, 'result': None, 'attempts': 0, 'retry_at': 0,
                'decision': item.get('decision'), 'created_at': utcnow(), 'dispatched': False,
                'contact_policy': 'wood_table_only' if plan is None and any(
                    r.get('source') in TABLE_ONLY_SOURCES and r.get('assessment') not in ('completed','cancelled')
                    for r in item.get('rows', [])) else 'standard'}
        self._save(case)
        self._record(case, 'admitted', {'item': item, 'plan': plan, 'is_test': False})
        return case_id

    def _deliver(self, case, action, chat, topic, text, **kwargs):
        key = case['id'] + ':' + action
        with connect(self.path) as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM deliveries WHERE key=?', (key,)).fetchone()
            if old:
                intent = db.execute('SELECT kwargs_json FROM delivery_intents WHERE key=?', (key,)).fetchone()
                if (json.loads(intent['kwargs_json']) if intent else {}) != kwargs:
                    raise DeliveryUncertain('Immutable delivery metadata mismatch')
                if (old['chat_id'], old['topic_id'], old['text']) != (chat, topic, text):
                    raise DeliveryUncertain('Immutable delivery payload mismatch')
                if old['status'] != 'sent':
                    raise DeliveryUncertain('Existing delivery must be reconciled')
                return json.loads(old['receipt'])
            db.execute('INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)', (key, case['id'], chat, topic, text, 'sending', None))
            db.execute('INSERT INTO delivery_intents VALUES(?,?)', (key, dumps(kwargs)))
        try:
            receipt = self.sender(chat, topic, text, **kwargs)
            if (not receipt.get('success') or str(receipt.get('chat_id')) != str(chat)
                    or str(receipt.get('thread_id')) != str(topic) or int(receipt.get('message_id', 0)) <= 0
                    or receipt.get('text') != text):
                raise DeliveryUncertain('Exact delivery receipt absent')
            with connect(self.path) as db:
                db.execute("UPDATE deliveries SET status='sent',receipt=? WHERE key=?", (dumps(receipt), key))
                saved = db.execute('SELECT status,receipt FROM deliveries WHERE key=?', (key,)).fetchone()
                if saved['status'] != 'sent' or json.loads(saved['receipt']) != receipt:
                    raise DeliveryUncertain('Receipt journal readback failed')
            return receipt
        except Exception:
            with connect(self.path) as db:
                db.execute("UPDATE deliveries SET status='uncertain' WHERE key=? AND status='sending'", (key,))
            raise DeliveryUncertain('Delivery outcome uncertain; automatic retry prohibited') from None

    def _private_sender(self, chat, text, **kwargs):
        return self.sender(chat, None, text, **kwargs)

    def _outgoing(self, case):
        with self.book.connection() as db:
            return [dict(r) for r in db.execute('SELECT * FROM outbox WHERE substr(operation_key,1,?)=?', (len(case['prefix']), case['prefix']))]

    def _dispatch(self, case):
        from report_format import order_reference
        party_rows = [r for r in case['evidence'].get('rows', [])
                      if r.get('source') == case['route'] and r.get('assessment') == 'after_boundary'
                      and r.get('confirmed_date') == case['planned_date']
                      and Decimal(r.get('remaining_qty') or '0') > 0]
        order = order_reference(party_rows)
        self._record(case, 'dispatch_start', {'route': case['route']})
        self._save(case, 'dispatching')
        handles = ROUTES[case['route']]['handles']
        def send(handle):
            name = self.book.allowed[handle]
            boundary = date.fromisoformat(case['boundary']).strftime('%d.%m.%Y')
            planned = date.fromisoformat(case['planned_date']).strftime('%d.%m.%Y')
            text = (f'{name}, привет! Подскажи, пожалуйста, по товару «{case["product_name"]}», наш артикул {case["article"]}. '
                    f'{order[0].upper() + order[1:]}. '
                    f'По расчёту остатка хватит до {boundary}, а передача с производства запланирована на {planned}. '
                    f'Сможете отдать товар не позднее {boundary} включительно? Если да, сколько штук сможете передать к этой дате? '
                    'Хочется по возможности обойтись без повышения цены. Спасибо!')
            return self.book.send(handle, text, case['prefix'] + 'question:' + handle, self._private_sender)
        # Both recipients are attempted now; one failure never prevents trying the other.
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(send, h) for h in handles]
            outcomes = []
            for future in futures:
                try:
                    outcomes.append(future.result())
                except Exception as error:
                    outcomes.append({'error_class': type(error).__name__})
        if any(not r.get('success') for r in outcomes):
            self._save(case, 'blocked_delivery')
            self._record(case, 'dispatch_incomplete', {'outcomes': outcomes})
            self._alert(case, 'dispatch', 'Не подтверждена отправка запросов обоим представителям. Повторные отправки удержаны до сверки.')
            return
        case['dispatched'] = True
        self._save(case, 'waiting')
        self._record(case, 'questions_sent', {'receipts': outcomes})

    def _messages(self, case):
        outgoing = [r for r in self._outgoing(case) if r['status'] == 'sent' and r['receipt']]
        with connect(self.path) as db:
            for handle in ROUTES.get(case.get('route'), {}).get('handles', []):
                row = db.execute("SELECT * FROM deliveries WHERE key=? AND status='sent' AND receipt IS NOT NULL",
                                 (case['id'] + ':reminder:' + handle,)).fetchone()
                if row:
                    outgoing.append({'handle': handle, 'chat_id': row['chat_id'], 'receipt': row['receipt'],
                                     'operation_key': case['prefix'] + 'reminder:' + handle})
        result = []
        with self.book.connection() as db:
            latest = {}
            for row in db.execute('SELECT * FROM captured_messages ORDER BY received_at,message_id,rowid'):
                latest[(row['chat_id'], row['message_id'])] = dict(row)
            for r in latest.values():
                same = [o for o in outgoing if o['handle'] == r['handle'] and o['chat_id'] == r['chat_id'] == r['user_id']]
                ids = {int(json.loads(o['receipt'])['message_id']) for o in same}
                keys = {o['operation_key'] for o in same}
                if ((r['delivery_mode'] == 'reply' and r['reply_to_message_id'] in ids)
                        or (r['link_status'] in ('linked', 'linked_context') and r['context_operation_key'] in keys)):
                    result.append(r)
        latest = {}
        for message in result:
            latest[(message['chat_id'], message['message_id'])] = message
        return sorted(latest.values(), key=lambda m: (m['received_at'], m['message_id']))

    def _bind_context(self, source, target):
        handle = source['handle']
        if self.book.resolve(handle) != source['chat_id'] or source['chat_id'] != source['user_id']:
            raise ValueError('Private context identity mismatch')
        key = target['prefix'] + 'question:' + handle
        with self.book.connection() as db:
            outgoing = db.execute("SELECT * FROM outbox WHERE operation_key=? AND handle=? AND chat_id=? AND status='sent'",
                                  (key, handle, source['chat_id'])).fetchone()
            if not outgoing or type(source.get('source_date')) is not int:
                raise ValueError('Verified context request missing')
            if source['source_date'] < int(datetime.fromisoformat(outgoing['updated_at']).timestamp()):
                raise ValueError('Message predates the context request')
            db.execute("UPDATE captured_messages SET context_operation_key=?,context_message_id=?,link_status='linked_context' WHERE chat_id=? AND message_id=?",
                       (key, int(json.loads(outgoing['receipt'])['message_id']), source['chat_id'], source['message_id']))
        self._record(target, 'context_bound', {'chat_id': source['chat_id'], 'message_id': source['message_id'],
                                              'method': 'unique_open_context_or_explicit_article_clarification'})

    def _adopt_context(self):
        with connect(self.path) as db:
            resolved = [r['key'] for r in db.execute("SELECT key FROM context_queries WHERE status='resolved'")]
            active = [dict(json.loads(r['data_json']), status=r['status']) for r in db.execute(
                "SELECT * FROM cases WHERE status IN ('waiting','retry','retry_operation','reporting')")]
        for key in resolved:
            self.book.close_request(key)
        active = [c for c in active if c.get('dispatched') and not c.get('finished_at')]
        if not active:
            return
        earliest = min(int(datetime.fromisoformat(c['created_at']).timestamp()) for c in active)
        with self.book.connection() as db:
            pending = [dict(r) for r in db.execute("SELECT * FROM captured_messages WHERE processing_status='pending' AND source_date>=? ORDER BY received_at,message_id,rowid", (earliest,))]
        for message in pending:
            if not (message['delivery_mode'] == 'chat' and message['link_status'] in ('ambiguous','unmatched')
                    or str(message.get('context_operation_key') or '').startswith('sig002-context:')):
                continue
            candidates = []
            for case in active:
                if message['handle'] not in ROUTES[case['route']]['handles']:
                    continue
                question = next((r for r in self._outgoing(case) if r['operation_key'] == case['prefix'] + 'question:' + message['handle'] and r['status'] == 'sent'), None)
                if question and type(message.get('source_date')) is int and message['source_date'] >= int(datetime.fromisoformat(question['updated_at']).timestamp()):
                    candidates.append(case)
            if not candidates:
                continue
            named = [c for c in candidates if re.search(r'(?<![\w.])' + re.escape(c['article']) + r'(?![\w.])', message['text'], re.I)]
            with connect(self.path) as db:
                query = db.execute("SELECT * FROM context_queries WHERE chat_id=? AND status='waiting' ORDER BY rowid LIMIT 1", (message['chat_id'],)).fetchone()
            chosen = named[0] if len(named) == 1 else candidates[0] if len(candidates) == 1 else None
            if chosen:
                if query and named:
                    ids = json.loads(query['candidates_json'])
                    if chosen['id'] in ids:
                        self._bind_context(json.loads(query['source_json']), chosen)
                        self._bind_context(message, chosen)
                        with connect(self.path) as db:
                            db.execute("UPDATE context_queries SET status='resolved' WHERE key=?", (query['key'],))
                        self.book.close_request(query['key'])
                self._bind_context(message, chosen)
                continue
            if query:
                continue
            key = 'sig002-context:' + str(message['chat_id']) + ':' + str(message['message_id'])
            text = 'Уточни, пожалуйста, к какому артикулу относится твоё сообщение? Открыты вопросы: ' + ', '.join(c['article'] for c in candidates) + '. Можно написать артикул обычным сообщением.'
            with connect(self.path) as db:
                db.execute('INSERT OR IGNORE INTO context_queries VALUES(?,?,?,?,?)', (key, message['chat_id'], dumps(message), dumps([c['id'] for c in candidates]), 'waiting'))
            try:
                self.book.send(message['handle'], text, key, self._private_sender, reply_to_message_id=message['message_id'])
            except Exception:
                with connect(self.path) as db:
                    db.execute("UPDATE context_queries SET status='blocked_delivery' WHERE key=?", (key,))
                self._alert(candidates[0], 'context', 'Не подтверждена отправка уточнения артикула; автоматический повтор удержан до сверки.')

    def _unhandled(self, case, messages):
        with connect(self.path) as db:
            seen = {(r['chat_id'], r['message_id'], r['text_hash']) for r in db.execute('SELECT * FROM handled_inputs WHERE case_id=?', (case['id'],))}
        return [m for m in messages if (m['chat_id'], m['message_id'], m['text_hash']) not in seen]

    def _ack(self, case, messages):
        with connect(self.path) as db:
            db.executemany('INSERT OR IGNORE INTO handled_inputs VALUES(?,?,?,?)',
                           [(case['id'], m['chat_id'], m['message_id'], m['text_hash']) for m in messages])
        with self.book.connection() as db:
            for m in messages:
                db.execute("UPDATE captured_messages SET processing_status='processed' WHERE chat_id=? AND message_id=? AND text_hash=?",
                           (m['chat_id'], m['message_id'], m['text_hash']))

    def _clarify(self, case, messages, kind):
        handle = case['responder']
        key = case['prefix'] + 'clarify:' + handle + ':' + kind
        old = next((o for o in self._outgoing(case) if o['operation_key'] == key), None)
        if old:
            if old['status'] != 'sent':
                raise DeliveryUncertain('Clarification must be reconciled')
            return
        last = messages[-1]
        if kind == 'quantity':
            when = date.fromisoformat(case['agreed_date']).strftime('%d.%m.%Y')
            text = f'Спасибо! Уточни, пожалуйста, сколько штук {case["article"]} сможете передать к {when}?'
        elif kind == 'date':
            text = f'Спасибо! Уточни, пожалуйста, какого числа сможете передать {case["article"]}?'
        else:
            text = f'Уточни, пожалуйста, какого числа и сколько штук {case["article"]} сможете передать?'
        receipt = self.book.send(handle, text, key, self._private_sender, reply_to_message_id=last['message_id'])
        self._record(case, 'clarification_sent', {'kind': kind, 'receipt': receipt})

    def _alert(self, case, kind, detail):
        text = f'SIG-002 | {case["article"] or case.get("sku")} — {case["product_name"]}\n{detail}\nЦена автоматически не менялась.'
        try:
            receipt = self._deliver(case, 'alert:' + kind, *OWNER_TARGET, text)
            self._record(case, 'operator_alert', {'kind': kind, 'receipt': receipt, 'detail': detail})
        except Exception:
            # Local persistent blocked status remains authoritative even if Telegram is down.
            pass

    def _retry(self, case, error):
        case['attempts'] += 1
        case['last_error'] = type(error).__name__
        waits = [60, 300, 900, 1800, 3600]
        if case['attempts'] > len(waits):
            self._save(case, 'blocked_model')
            self._alert(case, 'model_blocked', 'Ответ сохранён, но разбор не восстановился после повторных попыток. Нужна проверка доступа к модели; запросы и итоги не потеряны.')
        else:
            case['retry_at'] = self.clock() + waits[case['attempts'] - 1]
            self._save(case, 'retry')
            self._alert(case, 'model_retry', 'Ответ получен и сохранён. Разбор временно недоступен; повторная обработка запланирована, повторять ответ сотруднику не нужно.')
        self._record(case, 'analysis_retry', {'attempt': case['attempts'], 'error_class': case['last_error'], 'retry_at': case.get('retry_at')})

    def _retry_operation(self, case, error):
        previous = case['status']
        case['resume_stage'] = 'queued' if previous == 'dispatching' else previous
        case['retry_at'] = self.clock() + 60
        case['last_error'] = type(error).__name__
        self._save(case, 'retry_operation')
        self._alert(case, 'operation', 'Обработка временно остановлена из-за технической ошибки. Входящие и квитанции сохранены; повторная сверка запланирована без повторения подтверждённых отправок.')

    def _interpret_once(self, case, handle, group):
        if case.get('responder') and handle != case['responder']:
            case = dict(case, agreed_date=None, agreed_quantity=None)
        key = fingerprint([case['id'], handle, case.get('agreed_date'), case.get('agreed_quantity'),
                           [(m['message_id'], m['text_hash']) for m in group]])
        with connect(self.path) as db:
            saved = db.execute('SELECT result FROM interpretations WHERE input_key=?', (key,)).fetchone()
        if saved:
            return json.loads(saved['result'])
        semantic_group = [dict(m, received_at=datetime.fromtimestamp(m['source_date'], timezone.utc).isoformat())
                          if type(m.get('source_date')) is int else m for m in group]
        result = self.interpreter(case, semantic_group)
        with connect(self.path) as db:
            db.execute('INSERT OR IGNORE INTO interpretations VALUES(?,?,?,?,?)', (key, case['id'], handle, dumps(result), utcnow()))
        return result

    def _process(self, case):
        messages = self._messages(case)
        fresh = self._unhandled(case, messages)
        if not fresh or case.get('retry_at', 0) > self.clock():
            return
        handles = list(dict.fromkeys(m['handle'] for m in fresh))
        for handle in handles:
            group = [m for m in messages if m['handle'] == handle]
            new_group = [m for m in fresh if m['handle'] == handle]
            if case['responder'] and handle != case['responder'] and not case.get('finished_at'):
                continue
            self._save(case, 'analyzing')
            try:
                result = self._interpret_once(case, handle, group)
            except Exception as error:
                self._retry(case, error)
                return
            self._record(case, 'response_interpreted', {'handle': handle, 'messages': new_group, 'result': result})
            if case.get('finished_at'):
                conflict = (result['outcome'] == 'refused' and case['decision'] == 'NO_RAISE'
                            or result['outcome'] == 'confirmed' and result.get('confirmed_date')
                            and result['confirmed_date'] != case.get('agreed_date')
                            or result['outcome'] == 'confirmed' and result.get('quantity') is not None
                            and result['quantity'] != case.get('agreed_quantity'))
                self._ack(case, new_group)
                self._save(case, 'needs_review' if conflict else 'done')
                if conflict:
                    self._alert(case, 'conflict', 'После итогового решения получен противоречивый ответ производства. Нужна сверка; прежние сообщения и ценовые команды повторно не отправлялись.')
                return
            if result['outcome'] in ('irrelevant', 'unclear'):
                if result['outcome'] == 'unclear' and result.get('clarification'):
                    case['responder'] = handle
                    case['result'] = result
                    case['agreed_date'] = result.get('confirmed_date')
                    case['agreed_quantity'] = result.get('quantity')
                    self._save(case, 'waiting')
                    self._clarify(case, group, result['clarification'])
                    self._ack(case, new_group)
                    return
                self._ack(case, new_group)
                self._save(case, 'waiting')
                continue
            case['responder'] = handle
            case['result'] = result
            case['attempts'], case['retry_at'] = 0, 0
            if result['outcome'] == 'refused':
                case['decision'] = 'RAISE'
                self._save(case, 'reporting')
                self._ack(case, new_group)
                self._finalize(case)
                return
            case['agreed_date'] = result.get('confirmed_date')
            case['agreed_quantity'] = result.get('quantity')
            if not case['agreed_date'] or not case['agreed_quantity']:
                kind = 'both' if not case['agreed_date'] and not case['agreed_quantity'] else 'date' if not case['agreed_date'] else 'quantity'
                self._save(case, 'waiting')
                self._clarify(case, group, kind)
                self._ack(case, new_group)
                return
            delay = (date.fromisoformat(case['agreed_date']) - date.fromisoformat(case['boundary'])).days
            case['decision'] = 'NO_RAISE' if delay <= 1 else 'RAISE'
            self._save(case, 'reporting')
            self._ack(case, new_group)
            self._finalize(case)
            return

    def _finalize(self, case):
        if case['route'] and not case.get('finished_at'):
            messages = self._messages(case)
            new = self._unhandled(case, messages)
            for handle in dict.fromkeys(m['handle'] for m in new if m['handle'] != case['responder']):
                group = [m for m in messages if m['handle'] == handle]
                fresh = [m for m in new if m['handle'] == handle]
                try:
                    other = self._interpret_once(case, handle, group)
                except Exception as error:
                    case['resume_after_model'] = 'reporting'
                    self._retry(case, error)
                    return
                self._record(case, 'response_interpreted', {'handle': handle, 'messages': fresh, 'result': other})
                self._ack(case, fresh)
                conflict = (other['outcome'] == 'refused' and case['decision'] == 'NO_RAISE'
                            or other['outcome'] == 'confirmed' and other.get('confirmed_date')
                            and other['confirmed_date'] != case.get('agreed_date')
                            or other['outcome'] == 'confirmed' and other.get('quantity') is not None
                            and other['quantity'] != case.get('agreed_quantity'))
                if conflict:
                    self._save(case, 'needs_review')
                    self._alert(case, 'conflict', 'Представители производства прислали противоречивые ответы. Итог удержан до уточнения; цену автоматически не меняем.')
                    return
        if case['route']:
            name = self.book.allowed[case['responder']]
            if case['decision'] == 'RAISE' and case['result']['outcome'] == 'refused':
                info = f'{name} сообщил(а): передать товар для МП до {display_date(case["boundary"])} включительно не смогут.'
            else:
                info = f'{name} подтвердил(а): передать товар для МП смогут к {display_date(case["agreed_date"])} в количестве {case["agreed_quantity"]} шт.'
            mentions = ' '.join('@' + h for h in ROUTES[case['route']]['handles'])
            group = f'По артикулу {case["article"]} — {case["product_name"]}, {info}\n\n{mentions}'
            receipt = self._deliver(case, 'production', *ROUTES[case['route']]['target'], group)
            self._record(case, 'production_notice_sent', {'receipt': receipt})
        from report_format import owner_report
        owner = owner_report(case, self.book.allowed)
        markup = self.markup_provider(case) if self.markup_provider else None
        kwargs = {'reply_markup': markup} if markup is not None else {}
        receipt = self._deliver(case, 'owner', *OWNER_TARGET, owner, **kwargs)
        if self.markup_binder:
            self.markup_binder(case, receipt)
        self._record(case, 'owner_report_sent', {'receipt': receipt, 'decision': case['decision']})
        from reminders import schedule
        schedule(self, case)
        from arrivals import schedule as schedule_arrival
        schedule_arrival(self, case)
        case['finished_at'] = utcnow()
        for row in self._outgoing(case):
            if ':question:' in row['operation_key']:
                self.book.close_request(row['operation_key'])
        self._record(case, 'completed', {'decision': case['decision'], 'agreed_date': case.get('agreed_date'), 'quantity': case.get('agreed_quantity')})
        case['last_error'] = None
        self._save(case, 'done')

    def ingest_pending(self):
        if self.evaluator is None:
            return
        with connect(self.path) as db:
            rows = [dict(r) for r in db.execute("SELECT * FROM ingress WHERE status='queued' ORDER BY message_id LIMIT 10")]
        for row in rows:
            try:
                evidence = self.evaluator(row['text'], row['date_utc'])
                for item in evidence:
                    self.admit(row['message_id'], row['date_utc'], row['text'], item)
                with connect(self.path) as db:
                    db.execute("UPDATE ingress SET status='processed',error=NULL WHERE message_id=? AND fingerprint=?", (row['message_id'], row['fingerprint']))
            except Exception as error:
                with connect(self.path) as db:
                    db.execute('UPDATE ingress SET error=? WHERE message_id=? AND fingerprint=?', (type(error).__name__, row['message_id'], row['fingerprint']))

    def tick(self):
        self.ingest_pending()
        self._adopt_context()
        with self.book.connection() as db:
            pending_roots = {r[0].split(':')[1] for r in db.execute("SELECT DISTINCT context_operation_key FROM captured_messages WHERE processing_status='pending' AND context_operation_key LIKE 'sig002-live:%'") if r[0] and len(r[0].split(':')) > 2}
            unbound_native = bool(db.execute("SELECT 1 FROM captured_messages WHERE processing_status='pending' AND delivery_mode='reply' AND context_operation_key IS NULL LIMIT 1").fetchone())
        with connect(self.path) as db:
            ids = [r['id'] for r in db.execute("SELECT id FROM cases WHERE status IN ('queued','waiting','retry','retry_operation','reporting','done') ORDER BY updated_at")]
        for case_id in ids:
            case = self.case(case_id)
            try:
                if case['status'] in ('waiting','done') and case_id not in pending_roots and not unbound_native:
                    continue
                if case['status'] == 'retry_operation':
                    if case.get('retry_at', 0) > self.clock():
                        continue
                    resume = case.get('resume_stage', 'waiting')
                    self._save(case, 'waiting' if resume == 'analyzing' else resume)
                if case['status'] == 'retry' and case.get('resume_after_model') == 'reporting':
                    if case.get('retry_at', 0) > self.clock():
                        continue
                    case.pop('resume_after_model', None)
                    self._save(case, 'reporting')
                if case['status'] == 'queued':
                    self._dispatch(case)
                elif case['status'] == 'reporting':
                    self._finalize(case)
                else:
                    self._process(case)
            except DeliveryUncertain:
                self._save(case, 'blocked_delivery')
                self._record(case, 'delivery_uncertain', {'automatic_retry': False})
                self._alert(case, 'delivery', 'Результат одной из отправок не подтверждён. Автоматический повтор запрещён; нужна сверка доставки.')
            except Exception as error:
                self._retry_operation(case, error)

        from reminders import process
        process(self)
        from arrivals import process as process_arrivals
        process_arrivals(self)

    def status(self):
        with connect(self.path) as db:
            return {'cases': [dict(json.loads(r['data_json']), status=r['status']) for r in db.execute('SELECT * FROM cases ORDER BY updated_at')],
                    'ingress': [dict(r) for r in db.execute('SELECT message_id,status,error FROM ingress ORDER BY message_id')],
                    'uncertain_deliveries': [dict(r) for r in db.execute("SELECT key,case_id,status FROM deliveries WHERE status!='sent'")]}

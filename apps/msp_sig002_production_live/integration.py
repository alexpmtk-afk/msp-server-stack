"""Narrow SIG-002 adapters. Import/ingress never constructs Engine or calls AI."""
from __future__ import annotations
from contextlib import closing
from datetime import datetime, timezone
from functools import lru_cache
import importlib.util
import json
from pathlib import Path
import sqlite3

ROOT = Path(__file__).resolve().parent
SETTINGS_PATH = ROOT / 'live_settings.json'
ENGINE_DB = ROOT / 'workflow.sqlite3'
BOOK_DB = ROOT.parent / 'production-correspondence/contacts.sqlite3'
REGISTRY_DB = Path('/opt/mcp/data/msp/msp_signal_registry.sqlite3')
V2_ROOT = ROOT.parent / 'sig002-production-v2-20261106'
FORUM_TARGETS = frozenset({(-1002485321031, 758), (-1002138996472, 1), (-1002126220691, 5)})
PINNED_CONTACTS = {'mvn_antlazer': 1106785337, 'lubov_artamonova1': 8013328692,
                   'nixonkos': 524244090, 'kezim3000': 920712133}
BOT_ID = 8972422965


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError('Timezone-aware ISO timestamp required')
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None:
        raise ValueError('Timezone-aware ISO timestamp required')
    return result.astimezone(timezone.utc)


def settings(path=SETTINGS_PATH):
    try:
        value = json.loads(Path(path).read_text())
        if not isinstance(value, dict) or value.get('enabled') is not True:
            return {'enabled': False}
        if type(value.get('cutoff_message_id')) is not int or value['cutoff_message_id'] < 0:
            raise ValueError('cutoff missing')
        timestamp(value.get('activated_at'))
        return value
    except (OSError, ValueError, TypeError):
        return {'enabled': False}


def enqueue_signal(mid, date, text, settings_path=SETTINGS_PATH):
    config = settings(settings_path)
    if not config['enabled']:
        return {'accepted': False, 'reason': 'disabled_or_invalid_settings'}
    if type(mid) is not int or mid <= 0 or not isinstance(text, str) or not text.strip():
        return {'accepted': False, 'reason': 'invalid_signal'}
    try:
        source_date = timestamp(date)
    except (ValueError, TypeError):
        return {'accepted': False, 'reason': 'invalid_date'}
    if mid <= config['cutoff_message_id'] or source_date <= timestamp(config['activated_at']):
        return {'accepted': False, 'reason': 'before_activation'}
    engine = ingress_engine()
    digest = engine.fingerprint(text)
    with engine.connect(config.get('engine_db', ENGINE_DB)) as db:
        old = db.execute('SELECT date_utc,text FROM ingress WHERE message_id=? AND fingerprint=?', (mid, digest)).fetchone()
        if old and (old['date_utc'], old['text']) != (date, text):
            raise ValueError('Immutable ingress identity mismatch')
        db.execute('INSERT OR IGNORE INTO ingress(message_id,fingerprint,date_utc,text) VALUES(?,?,?,?)', (mid, digest, date, text))
        saved = db.execute('SELECT date_utc,text FROM ingress WHERE message_id=? AND fingerprint=?', (mid, digest)).fetchone()
        if not saved or (saved['date_utc'], saved['text']) != (date, text):
            raise RuntimeError('Ingress readback failed')
    return {'accepted': True, 'duplicate': old is not None, 'message_id': mid, 'fingerprint': digest}


def sender(chat, topic, text, reply_to_message_id=None, reply_markup=None, *, bot_factory=None):
    """Native configured bot only; strict outbound destination/receipt allowlist."""
    if type(chat) is not int or (chat, topic) not in FORUM_TARGETS and not (chat in PINNED_CONTACTS.values() and topic is None):
        raise ValueError('Destination not authorized')
    if not isinstance(text, str) or not text.strip():
        raise ValueError('Empty text')
    if reply_to_message_id is not None and (type(reply_to_message_id) is not int or reply_to_message_id <= 0):
        raise ValueError('Invalid reply anchor')
    import asyncio
    from telegram import ReplyParameters, InlineKeyboardMarkup
    if bot_factory is None:
        bot_factory = load_module('sig002_live_sender_runtime', ROOT.parent / 'production-correspondence/runtime.py').configured_telegram_bot
    async def send():
        async with bot_factory() as bot:
            kwargs = {'chat_id': chat, 'text': text}
            if topic not in (None, 1):
                kwargs['message_thread_id'] = topic
            if reply_to_message_id is not None:
                kwargs['reply_parameters'] = ReplyParameters(message_id=reply_to_message_id, allow_sending_without_reply=False)
            if reply_markup is not None:
                kwargs['reply_markup'] = InlineKeyboardMarkup.de_json(reply_markup, bot)
            msg = await bot.send_message(**kwargs)
            native_topic = msg.message_thread_id
            user = msg.from_user
            if (msg.chat_id != chat or msg.chat.id != chat or type(msg.message_id) is not int or msg.message_id <= 0
                    or msg.text != text or not user or user.id != BOT_ID or user.is_bot is not True
                    or msg.chat.type != ('private' if chat > 0 else 'supergroup')
                    or (native_topic not in (None, 1) if topic == 1 else native_topic != topic)):
                raise ValueError('Native receipt mismatch')
            anchor = msg.reply_to_message
            if reply_to_message_id is not None and (not anchor or anchor.message_id != reply_to_message_id or anchor.chat_id != chat):
                raise ValueError('Reply receipt mismatch')
            if reply_markup is not None and (not msg.reply_markup or msg.reply_markup.to_dict() != reply_markup):
                raise ValueError('Markup receipt mismatch')
            return {'success': True, 'chat_id': chat, 'thread_id': topic, 'message_id': msg.message_id,
                    'text': msg.text, 'reply_to_message_id': reply_to_message_id,
                    'reply_markup': reply_markup}
    try:
        return asyncio.run(send())
    except Exception:
        raise RuntimeError('Telegram delivery unconfirmed; no automatic retry') from None


class RegistrySink:
    def __init__(self, path=REGISTRY_DB, module=None):
        self.path = Path(path)
        self.registry = module or load_module('sig002_live_registry', ROOT.parent / 'signal-registry/registry.py')

    def __call__(self, case, kind, payload):
        r = self.registry
        messages = payload.get('messages', []) if kind == 'response_interpreted' else []
        for m in messages:
            if (PINNED_CONTACTS.get(m.get('handle')) != m.get('user_id') or m.get('chat_id') != m.get('user_id')
                    or m.get('handle') != payload.get('handle') or type(m.get('message_id')) is not int or m['message_id'] <= 0):
                raise ValueError('Staff feedback identity mismatch')
        data = {'case_id': case['id'], 'source': {'message_id': case['source_mid'], 'date_utc': case['source_date'],
                'text': case['source_text'], 'fingerprint': case.get('source_fingerprint')},
                'article': case.get('article'), 'sku': case.get('sku'), 'boundary': case.get('boundary'),
                'evidence': case.get('evidence'), 'payload': payload, 'marketplace_execution': False}
        key = 'sig002-production:' + case['id'] + ':' + kind + ':' + r.digest(data)
        with closing(r.connect(self.path)) as db, db:
            ids = r.sid_for(db, case['source_mid'], 'SIG-002')
            if not ids:
                # Restrict admission to this exact approved type, never classify unrelated source text.
                if r.classify(case['source_text']) != ['SIG-002']:
                    raise ValueError('Source is not uniquely SIG-002')
                r.ingest_signal(db, {'message_id': case['source_mid'], 'date_utc': case['source_date'], 'text': case['source_text']})
                ids = r.sid_for(db, case['source_mid'], 'SIG-002')
            if len(ids) != 1:
                raise RuntimeError('Exact registry identity absent')
            sid = ids[0]
            r.event(db, key, 'sig002_production_' + kind, data, sid=sid,
                    at=r.now(), chat=r.SOURCE, mid=case['source_mid'])
            for m in messages:
                old = db.execute('SELECT signal_id FROM feedback WHERE chat_id=? AND message_id=?', (str(m['chat_id']), str(m['message_id']))).fetchone()
                if old and old['signal_id'] != sid:
                    raise ValueError('Feedback already linked to another signal')
                at = datetime.fromtimestamp(m['source_date'], timezone.utc).isoformat() if type(m.get('source_date')) is int else None
                r.capture_message(db, {'chat_id': m['chat_id'], 'message_id': m['message_id'], 'actor_id': m['user_id'],
                    'text': m['text'], 'at': at or m['received_at'], 'reply_id': m.get('reply_to_message_id'), 'thread_id': None, 'is_bot': False})
                r.add_link(db, m['chat_id'], m['message_id'], sid, 'sig002_exact_staff_context')
                # Canonical method preserves real mid for the direct: namespace.
                r.feedback_record(db, 'direct:sig002-production:' + case['id'] + ':' + str(m['chat_id']) + ':' + str(m['message_id']) + ':' + r.digest(m['text']),
                    [sid], m['text'], at, actor=m['user_id'], chat=m['chat_id'], mid=m['message_id'])
                # Canonical legacy adapter intentionally does not replace edited text.
                # Keep its immutable version events; project latest exact text into feedback.
                db.execute('UPDATE feedback SET text=? WHERE chat_id=? AND message_id=? AND signal_id=?',
                           (m['text'], str(m['chat_id']), str(m['message_id']), sid))
                row = db.execute('SELECT * FROM feedback WHERE chat_id=? AND message_id=?', (str(m['chat_id']), str(m['message_id']))).fetchone()
                if not row or (row['signal_id'], row['text'], row['actor_id']) != (sid, m['text'], str(m['user_id'])):
                    raise RuntimeError('Staff feedback readback failed')
            receipt = payload.get('receipt') or {}
            if kind in ('owner_report_sent', 'operator_alert', 'arrival_report_sent') and receipt.get('chat_id') == -1002485321031 and receipt.get('thread_id') == 758 and type(receipt.get('message_id')) is int and receipt['message_id'] > 0:
                r.add_link(db, receipt['chat_id'], receipt['message_id'], sid, 'sig002_owner_receipt')
            db.commit()
            saved = db.execute('SELECT signal_id,kind,payload_json FROM events WHERE key=?', (key,)).fetchone()
            if not saved or saved['signal_id'] != sid or json.loads(saved['payload_json']) != data:
                raise RuntimeError('Registry event readback failed')
        return key


@lru_cache(maxsize=1)
def ingress_engine():
    return load_module('sig002_live_ingress_engine', ROOT / 'engine.py')


@lru_cache(maxsize=2)
def v2_module(name):
    return load_module('sig002_live_v2_' + name, V2_ROOT / 'apps/msp_signal_notify' / (name + '.py'))


def evaluator(text, source_date, **kwargs):
    return v2_module('production_advice').evaluate(text, source_date, **kwargs)


def arrival_mcp(method, params):
    """Fixed read-only tools through the existing protected client; no credentials in argv."""
    import subprocess
    if method not in ('stocks_1c', 'stock_1c_history'):
        raise ValueError('Only 1C stock reads authorized')
    result = subprocess.run(['/home/hermes/.local/bin/hermes-qrsite', 'call', method,
                             '--params', json.dumps(params, ensure_ascii=False)],
                            capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise RuntimeError('MCP stock read failed')
    value = json.loads(result.stdout)
    data = value.get('data', {})
    if value.get('success') is not True or data.get('isError'):
        raise RuntimeError('MCP stock read refused')
    if not isinstance(data.get('structuredContent'), dict):
        raise RuntimeError('MCP structured stock response absent')
    return data['structuredContent']


def arrival_stock(article, block, agreed_date, *, call=None):
    from datetime import date, timedelta
    call = call or arrival_mcp
    def pages(method, params):
        rows, seen, first = [], set(), None
        for _ in range(10):
            key = json.dumps(params, sort_keys=True)
            if key in seen or params.get('blockid') != block or params.get('offer_id') != article:
                raise ValueError('1C pagination identity mismatch')
            seen.add(key)
            value = call(method, params)
            first = first or dict(value)
            rows.extend(value.get('results', []))
            next_args = value.get('next_arguments')
            if next_args is None:
                return dict(first, results=rows, next_arguments=None)
            if method == 'stocks_1c' and next_args.get('date') != first.get('date'):
                raise ValueError('1C pagination changed slice')
            params = next_args
        raise ValueError('1C pagination incomplete')
    current = pages('stocks_1c', {'blockid': block, 'offer_id': article, 'aggregate': False, 'page': 1, 'page_size': 50})
    result = {'current': current}
    try:
        result['history'] = pages('stock_1c_history', {'blockid': block, 'offer_id': article,
            'date_from': (date.fromisoformat(agreed_date)-timedelta(days=2)).isoformat(),
            'date_to': agreed_date, 'aggregate': False, 'page': 1, 'page_size': 50})
    except Exception:
        result['history_error'] = 'History read unavailable or incomplete'
    return result


def price_markup(case, *, db_path=None):
    if case.get('decision') != 'RAISE':
        return None
    module = v2_module('price_buttons')
    with closing(module.connect(db_path or module.DB_PATH)) as db:
        token, already_sent = module.reserve(db, case['source_mid'], str(case['sku']), fingerprint=case['source_fingerprint'])
        # Sending is protected separately by immutable engine delivery journal.
        # Return the same markup on receipt recovery; never issue a new token.
        return module.markup(token)


def bind_price(case, receipt, *, db_path=None):
    if case.get('decision') != 'RAISE':
        return None
    if (receipt.get('success') is not True or receipt.get('chat_id') != -1002485321031 or receipt.get('thread_id') != 758
            or type(receipt.get('message_id')) is not int or receipt['message_id'] <= 0):
        raise ValueError('Exact owner receipt required')
    module = v2_module('price_buttons')
    with closing(module.connect(db_path or module.DB_PATH)) as db:
        row = db.execute('SELECT token,sent_message_id FROM price_buttons WHERE source_message_id=? AND sku=? AND fingerprint=?',
                         (case['source_mid'], str(case['sku']), case['source_fingerprint'])).fetchone()
        if not row or receipt.get('reply_markup') != module.markup(row[0]):
            raise ValueError('Reserved markup not confirmed')
        if row[1] is not None and row[1] != receipt['message_id']:
            raise RuntimeError('Buttons already bound to another receipt')
        module.bind_sent(db, row[0], receipt['message_id'])
        saved = db.execute('SELECT sent_message_id FROM price_buttons WHERE token=?', (row[0],)).fetchone()
        if not saved or saved[0] != receipt['message_id']:
            raise RuntimeError('Button binding readback failed')
        return row[0]

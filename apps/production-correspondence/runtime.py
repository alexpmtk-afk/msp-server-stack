"""Production contacts: scoped passive replies + explicit outbound CLI. No bot poller."""
from __future__ import annotations
import argparse
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess

ROOT = Path('/home/hermes/.local/share/msp/production-correspondence')
DB = ROOT / 'contacts.sqlite3'
DIRECTORY = Path('/opt/mcp/projects/msp-server-stack/docs/production/PRODUCTION_DIRECTORY.md')


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def allowed_contacts():
    text = DIRECTORY.read_text(encoding='utf-8').split('## Контакты', 1)[1].split('\n## ', 1)[0]
    result = {}
    for line in text.splitlines():
        cells = [x.strip() for x in line.split('|')]
        found = re.search(r'@([A-Za-z][A-Za-z0-9_]{4,31})', line)
        if found and len(cells) > 2 and 'владелец' not in cells[1].casefold():
            result[found[1].casefold()] = cells[1]
    return result


class Book:
    def __init__(self, path=DB, allowed=None):
        self.path = Path(path)
        self.allowed = allowed_contacts() if allowed is None else {k.lstrip('@').casefold(): v for k, v in allowed.items()}
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.connection() as db:
            first_capture = not db.execute("SELECT 1 FROM sqlite_master WHERE name='captured_messages'").fetchone()
            db.executescript('''
            CREATE TABLE IF NOT EXISTS contacts(handle TEXT PRIMARY KEY,user_id INTEGER UNIQUE NOT NULL,
              chat_id INTEGER NOT NULL,name TEXT NOT NULL,enrolled_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS inbox(chat_id INTEGER NOT NULL,message_id INTEGER NOT NULL,
              text_hash TEXT NOT NULL,handle TEXT NOT NULL,user_id INTEGER NOT NULL,text TEXT NOT NULL,
              reply_to_message_id INTEGER NOT NULL,parent_text TEXT NOT NULL,source_date INTEGER,
              received_at TEXT NOT NULL,PRIMARY KEY(chat_id,message_id,text_hash));
            CREATE TABLE IF NOT EXISTS outbox(operation_key TEXT PRIMARY KEY,handle TEXT NOT NULL,
              chat_id INTEGER NOT NULL,text TEXT NOT NULL,status TEXT NOT NULL,receipt TEXT,updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS captured_messages(
              chat_id INTEGER NOT NULL,message_id INTEGER NOT NULL,text_hash TEXT NOT NULL,
              handle TEXT NOT NULL,user_id INTEGER NOT NULL,text TEXT NOT NULL,
              reply_to_message_id INTEGER,parent_text TEXT NOT NULL,source_date INTEGER,received_at TEXT NOT NULL,
              delivery_mode TEXT NOT NULL,context_operation_key TEXT,context_message_id INTEGER,
              link_status TEXT NOT NULL,processing_status TEXT NOT NULL,
              PRIMARY KEY(chat_id,message_id,text_hash));
            ''')
            db.execute('BEGIN IMMEDIATE')
            if 'reply_to_message_id' not in {r['name'] for r in db.execute('PRAGMA table_info(outbox)')}:
                db.execute('ALTER TABLE outbox ADD COLUMN reply_to_message_id INTEGER')
            columns = {r['name'] for r in db.execute('PRAGMA table_info(outbox)')}
            if 'is_open' not in columns:
                db.execute('ALTER TABLE outbox ADD COLUMN is_open INTEGER NOT NULL DEFAULT 0')
                db.execute('ALTER TABLE outbox ADD COLUMN request_root_key TEXT')
            if first_capture:
                self._import_legacy(db, 'legacy')
        self.path.chmod(0o600)

    @staticmethod
    def _import_legacy(db, status='pending'):
        db.execute('''INSERT OR IGNORE INTO captured_messages
          SELECT chat_id,message_id,text_hash,handle,user_id,text,reply_to_message_id,parent_text,
                 source_date,received_at,'reply',NULL,NULL,'unmatched',? FROM inbox''', (status,))

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def contacts(self):
        with self.connection() as db:
            return [dict(r) for r in db.execute('SELECT * FROM contacts ORDER BY handle')]

    def resolve(self, handle):
        handle = handle.lstrip('@').casefold()
        if handle not in self.allowed:
            raise ValueError('Контакт не разрешён справочником.')
        with self.connection() as db:
            row = db.execute('SELECT chat_id FROM contacts WHERE handle=?', (handle,)).fetchone()
        if not row:
            raise ValueError('Контакт ещё не открыл бота. Нужен /start в личном чате с ботом.')
        return row[0]

    @staticmethod
    def _message_context(db, chat, handle, msg, native_parent):
        previous = db.execute('SELECT * FROM captured_messages WHERE chat_id=? AND message_id=? ORDER BY rowid LIMIT 1',
                              (chat, msg['message_id'])).fetchone()
        if previous:
            return previous['context_operation_key'], previous['context_message_id'], previous['link_status']
        rows = [dict(r) for r in db.execute("SELECT * FROM outbox WHERE handle=? AND chat_id=? AND status='sent' ORDER BY updated_at DESC,operation_key", (handle, chat))]
        candidates = []
        for row in rows:
            receipt = json.loads(row['receipt']) if row['receipt'] else {}
            if str(receipt.get('chat_id')) != str(chat) or not str(receipt.get('message_id', '')).isdecimal():
                continue
            mid = int(receipt['message_id'])
            if native_parent is not None and mid == native_parent:
                return row['operation_key'], mid, 'linked' if row['is_open'] else 'closed_request'
            if native_parent is None and row['is_open']:
                candidates.append((row, mid))
        if native_parent is not None or not candidates:
            return None, None, 'unmatched'
        if len({r['request_root_key'] or r['operation_key'] for r, _ in candidates}) != 1:
            return None, None, 'ambiguous'
        row, mid = candidates[0]
        source_date = msg.get('date')
        if type(source_date) is not int or source_date < int(datetime.fromisoformat(row['updated_at']).timestamp()):
            return None, None, 'out_of_context_time'
        return row['operation_key'], mid, 'linked'

    def receive(self, update, bot_id):
        msg = update.get('message') or update.get('edited_message')
        if not msg or msg.get('chat', {}).get('type') != 'private':
            return {'status': 'unscoped'}
        sender = msg.get('from') or {}
        user_id = sender.get('id')
        handle = str(sender.get('username') or '').casefold()
        with self.connection() as db:
            known = db.execute('SELECT * FROM contacts WHERE user_id=?', (user_id,)).fetchone()
            if known and known['handle'] in self.allowed:
                handle = known['handle']
            if handle not in self.allowed or sender.get('is_bot'):
                return {'status': 'unscoped'}
            result = {'status': 'ignored', 'handle': handle}
            chat_id = msg['chat'].get('id')
            if not isinstance(user_id, int) or chat_id != user_id:
                return result
            bound = db.execute('SELECT user_id FROM contacts WHERE handle=?', (handle,)).fetchone()
            if bound and bound[0] != user_id:
                return dict(result, status='identity_conflict')
            text = msg.get('text') or ''
            parent = msg.get('reply_to_message') or {}
            own_reply = (parent.get('from', {}).get('id') == bot_id
                         and parent.get('from', {}).get('is_bot') is True
                         and parent.get('chat', {}).get('id') == chat_id
                         and isinstance(parent.get('message_id'), int))
            if msg.get('forward_origin') or msg.get('forward_date'):
                return result
            enrolling = bool(re.fullmatch(r'/start(?:@[A-Za-z0-9_]+)?(?:\s+[^\s]+)?', text.strip()))
            if not enrolling and (not text.strip() or (parent and not own_reply)
                                  or (not own_reply and not bound)):
                return result
            db.execute('BEGIN IMMEDIATE')
            # Trust Telegram's current sender identity once; never replace a pinned ID by handle.
            db.execute('INSERT OR IGNORE INTO contacts VALUES(?,?,?,?,?)',
                       (handle, user_id, chat_id, self.allowed[handle], now()))
            if enrolling:
                return dict(result, status='enrolled')
            digest = hashlib.sha256(text.encode()).hexdigest()
            native_parent = parent.get('message_id') if own_reply else None
            context_key, context_id, link_status = self._message_context(db, chat_id, handle, msg, native_parent)
            values = (chat_id, msg['message_id'], digest, handle, user_id, text,
                      native_parent, parent.get('text') or parent.get('caption') or '', msg.get('date'), now())
            if own_reply:
                db.execute('INSERT OR IGNORE INTO inbox VALUES(?,?,?,?,?,?,?,?,?,?)', values)
            db.execute('INSERT OR IGNORE INTO captured_messages VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (*values, 'reply' if own_reply else 'chat', context_key, context_id, link_status, 'pending'))
            saved = db.execute('SELECT text FROM captured_messages WHERE chat_id=? AND message_id=? AND text_hash=?',
                               (chat_id, msg['message_id'], digest)).fetchone()
            if not saved or saved[0] != text:
                raise RuntimeError('Ответ не подтверждён чтением реестра.')
            return dict(result, status='accepted', message_id=msg['message_id'],
                        delivery_mode='reply' if own_reply else 'chat', link_status=link_status)

    def inbox(self, limit=30):
        with self.connection() as db:
            self._import_legacy(db)
            return [dict(r) for r in db.execute('SELECT * FROM captured_messages ORDER BY received_at DESC,rowid DESC LIMIT ?', (limit,))]

    def pending(self, limit=100):
        with self.connection() as db:
            self._import_legacy(db)
            return [dict(r) for r in db.execute("SELECT * FROM captured_messages WHERE processing_status='pending' ORDER BY received_at,message_id LIMIT ?", (limit,))]

    def close_request(self, operation_key):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT request_root_key,operation_key FROM outbox WHERE operation_key=?', (operation_key,)).fetchone()
            if not row:
                raise ValueError('Запрос не найден.')
            root = row['request_root_key'] or row['operation_key']
            db.execute("UPDATE captured_messages SET processing_status='processed' WHERE context_operation_key IN (SELECT operation_key FROM outbox WHERE request_root_key=?)", (root,))
            db.execute('UPDATE outbox SET is_open=0 WHERE request_root_key=?', (root,))

    def send(self, handle, text, key, sender=None, *, reply_to_message_id=None):
        handle = handle.lstrip('@').casefold()
        chat_id = self.resolve(handle)
        if not text.strip() or not key.strip():
            raise ValueError('Нужны текст и уникальный ключ отправки.')
        if reply_to_message_id is not None and (type(reply_to_message_id) is not int or reply_to_message_id <= 0):
            raise ValueError('Нужен положительный целый ID сохранённого ответа.')
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM outbox WHERE operation_key=?', (key,)).fetchone()
            if old:
                if (old['handle'], old['chat_id'], old['text'], old['reply_to_message_id']) != (handle, chat_id, text, reply_to_message_id):
                    raise ValueError('Ключ уже связан с другой отправкой.')
                if old['status'] == 'sent':
                    return json.loads(old['receipt'])
                raise RuntimeError('Исход прежней попытки не подтверждён. Повтор запрещён.')
            if reply_to_message_id is not None and not db.execute('''
                SELECT 1 FROM inbox i JOIN contacts c
                  ON i.handle=c.handle AND i.chat_id=c.chat_id AND i.user_id=c.user_id
                WHERE i.handle=? AND i.chat_id=? AND i.message_id=?
                UNION ALL
                SELECT 1 FROM captured_messages i JOIN contacts c
                  ON i.handle=c.handle AND i.chat_id=c.chat_id AND i.user_id=c.user_id
                WHERE i.delivery_mode='chat' AND i.handle=? AND i.chat_id=? AND i.message_id=?''',
                (handle, chat_id, reply_to_message_id, handle, chat_id, reply_to_message_id)).fetchone():
                raise ValueError('Ответ не найден во входящих этого контакта и чата.')
            root = key
            if reply_to_message_id is not None:
                source = db.execute('''SELECT o.request_root_key,o.operation_key FROM captured_messages i
                  JOIN outbox o ON o.operation_key=i.context_operation_key
                  WHERE i.handle=? AND i.chat_id=? AND i.message_id=? AND o.is_open=1
                  ORDER BY i.received_at DESC LIMIT 1''', (handle, chat_id, reply_to_message_id)).fetchone()
                if source:
                    root = source['request_root_key'] or source['operation_key']
            db.execute('INSERT INTO outbox(operation_key,handle,chat_id,text,status,receipt,updated_at,reply_to_message_id,request_root_key) VALUES(?,?,?,?,?,?,?,?,?)',
                       (key,handle,chat_id,text,'sending',None,now(),reply_to_message_id,root))
        try:
            kwargs = {} if reply_to_message_id is None else {'reply_to_message_id': reply_to_message_id}
            receipt = (sender or cli_sender)(chat_id, text, **kwargs)
            if (not receipt.get('success') or str(receipt.get('chat_id')) != str(chat_id)
                    or not str(receipt.get('message_id', '')).isdecimal()
                    or int(receipt['message_id']) <= 0
                    or (reply_to_message_id is not None and
                        receipt.get('reply_to_message_id') != reply_to_message_id)):
                raise ValueError('Нет точной квитанции отправки.')
            with self.connection() as db:
                db.execute("UPDATE outbox SET is_open=0 WHERE handle=? AND chat_id=? AND request_root_key=?", (handle, chat_id, root))
                db.execute("UPDATE outbox SET status='sent',receipt=?,updated_at=?,is_open=1 WHERE operation_key=?",
                           (json.dumps(receipt, ensure_ascii=False), now(), key))
                saved = db.execute('SELECT receipt FROM outbox WHERE operation_key=?', (key,)).fetchone()
                if json.loads(saved[0]) != receipt:
                    raise ValueError('Нет квитанции в журнале.')
            return receipt
        except Exception:
            with self.connection() as db:
                db.execute("UPDATE outbox SET status='uncertain',updated_at=? WHERE operation_key=? AND status='sending'", (now(), key))
            raise RuntimeError('Отправка не подтверждена; автоматически не повторять.') from None


def configured_telegram_bot():
    """Construct the configured Bot offline using the installed CLI bootstrap."""
    try:
        from hermes_cli.env_loader import load_hermes_dotenv
        load_hermes_dotenv()
        # send's bridge respects the active profile secret scope; discovery
        # registers Telegram's config/env hooks before load_gateway_config.
        from hermes_cli.send_cmd import _load_hermes_env
        _load_hermes_env()
        from tools.send_message_tool import prepare_send_message_platforms
        prepare_send_message_platforms()
        from gateway.config import load_gateway_config, Platform
        from telegram import Bot
        token = load_gateway_config().platforms[Platform.TELEGRAM].token
        if not isinstance(token, str) or not token.strip():
            raise ValueError('Нет настроенного токена Telegram.')
        return Bot(token)
    except Exception:
        raise RuntimeError('Не удалось загрузить настроенного бота Telegram.') from None


def cli_sender(chat_id, text, *, reply_to_message_id=None):
    if reply_to_message_id is not None:
        try:
            from telegram import ReplyParameters
            async def run():
                async with configured_telegram_bot() as bot:
                    msg = await bot.send_message(chat_id=chat_id, text=text,
                        reply_parameters=ReplyParameters(message_id=reply_to_message_id,
                            allow_sending_without_reply=False))
                    anchor = msg.reply_to_message
                    if (str(msg.chat_id) != str(chat_id) or type(msg.message_id) is not int
                            or msg.message_id <= 0 or not anchor
                            or anchor.message_id != reply_to_message_id):
                        raise ValueError('Нет точной квитанции ответа.')
                    return {'success': True, 'chat_id': msg.chat_id, 'message_id': msg.message_id,
                            'reply_to_message_id': anchor.message_id}
            return asyncio.run(run())
        except Exception:
            raise RuntimeError('Отправка ответа не подтверждена; автоматически не повторять.') from None
    executable = shutil.which('hermes')
    if not executable:
        raise RuntimeError('Штатный Hermes CLI не найден.')
    result = subprocess.run([executable, 'send', '--to', f'telegram:{chat_id}', '--json', text],
                            capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise RuntimeError('Штатная отправка вернула ошибку.')
    return json.loads(result.stdout)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('action', choices=['status', 'inbox', 'pending', 'send'])
    p.add_argument('--contact')
    p.add_argument('--text')
    p.add_argument('--key')
    p.add_argument('--reply-to', type=int)
    p.add_argument('--limit', type=int, default=30)
    args = p.parse_args()
    book = Book()
    try:
        if args.action == 'status':
            bound = {r['handle']: r for r in book.contacts()}
            result = {h: bound.get(h) or {'name': name, 'state': 'awaiting_start'} for h, name in book.allowed.items()}
        elif args.action == 'inbox':
            result = book.inbox(args.limit)
        elif args.action == 'pending':
            result = book.pending(args.limit)
        else:
            if not all((args.contact, args.text, args.key)):
                p.error('send требует --contact, --text и --key')
            result = book.send(args.contact, args.text, args.key, reply_to_message_id=args.reply_to)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, RuntimeError) as exc:
        print(json.dumps({'error': str(exc)}, ensure_ascii=False))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

"""Durable SIG-016 result comments, bound to exact channel-post discussion."""
import importlib.util
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

CHANNEL = -1003375632914
DISCUSSION = -1003493121508
ARCHIVE = Path('/home/hermes/.hermes/channel-archive/messages.sqlite3')


def now():
    return datetime.now(timezone.utc).isoformat()


def telegram_api(method, arguments):
    # Reuse the installed bot transport; no new credential reader or Telegram poller.
    spec = importlib.util.spec_from_file_location('_sig016_comment_transport',
                '/home/hermes/.local/share/msp/sig032-approval/flow.py')
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.api(method, arguments)


class CommentOutbox:
    def __init__(self, db, archive, api, receipt, record_event):
        self.db, self.archive, self.api = db, Path(archive), api
        self.receipt, self.event = receipt, record_event
        self.db.row_factory = sqlite3.Row
        self.db.execute('''CREATE TABLE IF NOT EXISTS sig016_auto_comments(
            signal_id INTEGER PRIMARY KEY,state TEXT NOT NULL,chat_id INTEGER NOT NULL,
            parent_id INTEGER,text TEXT NOT NULL,message_id INTEGER,attempted_at TEXT,
            verified_at TEXT,receipt_json TEXT,error TEXT)''')
        self.db.execute('''CREATE TABLE IF NOT EXISTS sig016_auto_notices(
            notice_key TEXT PRIMARY KEY,signal_id INTEGER NOT NULL,state TEXT NOT NULL,
            chat_id INTEGER NOT NULL,parent_id INTEGER,text TEXT NOT NULL,
            message_id INTEGER,attempted_at TEXT,verified_at TEXT,receipt_json TEXT,error TEXT)''')
        self.db.commit()

    def recover(self):
        # Caller holds the same process-wide SIG-016 cycle lock as mutations/outbox.
        self.db.execute("UPDATE sig016_auto_comments SET state='uncertain',error='restart during send' WHERE state='sending'")
        self.db.execute("UPDATE sig016_auto_notices SET state='uncertain',error='restart during send' WHERE state='sending'")
        self.db.commit()

    def parent(self, signal):
        with closing(sqlite3.connect(self.archive.resolve().as_uri()+'?mode=ro',uri=True)) as archive:
            archive.row_factory=sqlite3.Row
            rows=archive.execute('SELECT message_id,author_json,text FROM discussion WHERE channel_post_id=? AND automatic=1',
                                 (signal['message_id'],)).fetchall()
        valid=[]
        for row in rows:
            author=json.loads(row['author_json'])
            if (str(author.get('sender_chat_id'))==str(CHANNEL)
                and row['text']==signal['text'] and type(row['message_id']) is int):
                valid.append(row['message_id'])
        return valid[0] if len(valid)==1 else None

    def failure_comment_text(self, signal, text):
        """Keep the owner's result; date only a new failed-processing comment."""
        tables={r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'sig016_auto_jobs' not in tables:return text
        jobs=self.db.execute('SELECT state,payload FROM sig016_auto_jobs WHERE signal_id=?',(signal['id'],)).fetchall()
        if not any(r['state'] not in ('confirmed','already_equal') or json.loads(r['payload']).get('authorization_denied') for r in jobs):return text
        dates=[]
        if {'sig016_retry_rounds','sig016_retry_cycles'}<=tables:
            dates.extend(r[0] for r in self.db.execute('SELECT r.completed_at FROM sig016_retry_rounds r JOIN sig016_retry_cycles c ON c.cycle_key=r.cycle_key WHERE c.signal_id=? AND r.completed_at IS NOT NULL',(signal['id'],)))
        if 'sig016_authorization_checks' in tables:
            dates.extend(r[0] for r in self.db.execute('SELECT completed_at FROM sig016_authorization_checks WHERE signal_id=? AND completed_at IS NOT NULL',(signal['id'],)))
        parsed=[]
        for value in dates:
            try:
                stamp=datetime.fromisoformat(value.replace('Z','+00:00'))
                if stamp.tzinfo is not None:parsed.append(stamp)
            except (ValueError,TypeError,AttributeError):continue
        stamp=max(parsed) if parsed else datetime.fromisoformat(now())
        label='Время обработки' if parsed else 'Время комментария'
        return text+'\n'+label+': '+stamp.astimezone(ZoneInfo('Europe/Moscow')).strftime('%d.%m.%Y %H:%M МСК.')

    def deliver(self, signal):
        if str(signal['chat_id']) != str(CHANNEL):
            raise ValueError('Unexpected source channel')
        result=self.db.execute('SELECT text FROM sig016_auto_outbox WHERE signal_id=?',(signal['id'],)).fetchone()
        if result is None:
            return
        # A dated failure comment is separate from the immutable owner-result body.
        # Existing sent/pending/uncertain texts are never reformatted or replayed.
        existing=self.db.execute('SELECT 1 FROM sig016_auto_comments WHERE signal_id=?',(signal['id'],)).fetchone()
        text=result['text'] if existing else self.failure_comment_text(signal,result['text'])
        self.db.execute('INSERT OR IGNORE INTO sig016_auto_comments(signal_id,state,chat_id,text) VALUES(?,?,?,?)',
                        (signal['id'],'waiting_parent',DISCUSSION,text))
        self.db.commit()
        self._deliver(signal,'sig016_auto_comments','signal_id',signal['id'])

    def deliver_notice(self, signal, notice_key, text):
        if str(signal['chat_id']) != str(CHANNEL):
            raise ValueError('Unexpected source channel')
        if not isinstance(notice_key,str) or not notice_key or not isinstance(text,str) or not text:
            raise ValueError('Notice key and immutable text required')
        self.db.execute('''INSERT OR IGNORE INTO sig016_auto_notices
            (notice_key,signal_id,state,chat_id,text) VALUES(?,?,?,?,?)''',
            (notice_key,signal['id'],'waiting_parent',DISCUSSION,text))
        self.db.commit()
        saved=self.db.execute('SELECT signal_id,text FROM sig016_auto_notices WHERE notice_key=?',(notice_key,)).fetchone()
        if saved['signal_id']!=signal['id'] or saved['text']!=text:
            raise ValueError('Immutable notice scope/text conflict')
        self._deliver(signal,'sig016_auto_notices','notice_key',notice_key)

    def flush_notices(self, signal):
        if str(signal['chat_id']) != str(CHANNEL):
            raise ValueError('Unexpected source channel')
        rows=self.db.execute('''SELECT notice_key FROM sig016_auto_notices
            WHERE signal_id=? AND state IN ('waiting_parent','pending') ORDER BY rowid''',
            (signal['id'],)).fetchall()
        for row in rows:
            self._deliver(signal,'sig016_auto_notices','notice_key',row['notice_key'])

    def _deliver(self, signal, table, column, key):
        # Identifiers are fixed internal constants, never source-message input.
        if (table,column) not in {('sig016_auto_comments','signal_id'),('sig016_auto_notices','notice_key')}:
            raise ValueError('Invalid comment destination')
        out=self.db.execute(f'SELECT * FROM {table} WHERE {column}=?',(key,)).fetchone()
        if out['state'] not in ('waiting_parent','pending'):
            return
        notice=table=='sig016_auto_notices'
        receipt_key=('notice-'+hashlib.sha256(str(key).encode()).hexdigest()) if notice else 'signal-'+str(signal['id'])
        try:
            parent=self.parent(signal)
        except Exception as exc:
            self.db.execute(f'UPDATE {table} SET error=? WHERE {column}=?',
                            ('Parent lookup: '+type(exc).__name__,key))
            self.db.commit()
            return
        if parent is None:
            return
        self.db.execute('BEGIN IMMEDIATE')
        changed=self.db.execute(f"UPDATE {table} SET state='sending',parent_id=?,attempted_at=?,error=NULL WHERE {column}=? AND state IN ('waiting_parent','pending')",
                                (parent,now(),key)).rowcount
        self.db.commit()
        if not changed:
            return
        text=out['text']
        try:
            if len(text)>3900:
                raise ValueError('Comment too long; no truncation')
            arguments=dict(chat_id=DISCUSSION,text=text,disable_web_page_preview='true',
                           reply_parameters=json.dumps(dict(message_id=parent,allow_sending_without_reply=False)))
            self.receipt(receipt_key,'comment_sending',dict(arguments=arguments))
            response=self.api('sendMessage',arguments)
            self.receipt(receipt_key,'comment_response',response)
            self.db.execute(f'UPDATE {table} SET receipt_json=?,message_id=? WHERE {column}=?',
                            (json.dumps(response,ensure_ascii=False),response.get('message_id'),key))
            self.db.commit()
            mid=response.get('message_id')
            if (type(mid) is not int or mid<=0 or response.get('chat',{}).get('id')!=DISCUSSION
                or response.get('reply_to_message',{}).get('message_id')!=parent
                or response.get('text')!=text or response.get('from',{}).get('is_bot') is not True):
                raise ValueError('Comment target, author, text or reply mismatch')
            try:
                checked=self.api('editMessageText',dict(chat_id=DISCUSSION,message_id=mid,text=text,
                                                       disable_web_page_preview='true'))
                if (checked.get('chat',{}).get('id')!=DISCUSSION or checked.get('message_id')!=mid
                    or checked.get('text')!=text or checked.get('reply_to_message',{}).get('message_id')!=parent):
                    raise ValueError('Comment readback mismatch')
            except RuntimeError as exc:
                if 'message is not modified' not in str(exc).lower():
                    raise RuntimeError('Comment readback unconfirmed') from None
            verified=now()
            payload=dict(receipt=response,readback_verified=True,source_channel_id=CHANNEL,
                         source_post_id=signal['message_id'],discussion_parent_id=parent,
                         verified_at=verified,owner_result_same_text=True)
            owner=self.db.execute('SELECT text FROM sig016_auto_outbox WHERE signal_id=?',(signal['id'],)).fetchone()
            payload.update(owner_result_same_text=bool(owner and owner['text']==text),
                           owner_result_body_preserved=bool(owner and (owner['text']==text or text.startswith(owner['text']+'\nВремя '))))
            if notice:payload.update(notice_key=key)
            event_key=('sig016-auto-notice:'+str(signal['id'])+':'+str(key)) if notice else 'sig016-auto-comment:'+str(signal['id'])
            self.event(key=event_key,kind='sig016_retry_comment' if notice else 'sig016_result_comment',
                       payload=payload,sid=signal['id'],at=verified,chat=str(DISCUSSION),mid=mid,
                       actor=str(response['from']['id']))
            self.db.execute(f"UPDATE {table} SET state='sent',verified_at=?,error=NULL WHERE {column}=?",(verified,key))
            self.db.commit()
        except Exception as exc:
            self.db.rollback()
            self.db.execute(f"UPDATE {table} SET state='uncertain',error=? WHERE {column}=?",(type(exc).__name__,key))
            self.db.commit()

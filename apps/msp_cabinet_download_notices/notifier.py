"""Rootless extra notification subscriber. Never invokes a marketplace loader."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import tempfile
import time
from zoneinfo import ZoneInfo
sys.path.insert(0, str(Path(__file__).resolve().parent))
from notice_model import canonical_day, ready, render, signature

MSK = ZoneInfo('Europe/Moscow')
CHAT, THREAD = -1002485321031, 1214
ROOT = Path('/home/hermes/.local/share/msp/cabinet-download-notices')
SOURCE = Path('/var/lib/msp-finance-notices/outbox')
RULE = 'MSP_CABINET_DAILY_DOWNLOAD_NOTICES_V1_20261130'
WEEKLY_RULE = 'MSP_CABINET_WEEKLY_WB_DOWNLOAD_NOTICES_V1_20261130'


def period_key(kind, day):
    if kind not in ('daily', 'weekly'):
        raise ValueError('Unsupported source kind')
    return ('weekly-' if kind == 'weekly' else '') + canonical_day(day)


def completed_week_end(now):
    day = now.astimezone(MSK).date()
    return day - timedelta(days=day.weekday() + 1)


def atomic(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.notice-')
    try:
        with os.fdopen(fd, 'w') as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def workload(root, rows, *, replace=True):
    # Read model for the existing generic task panel, not a second download queue.
    path = root / 'queue.sqlite3'
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS items (id TEXT PRIMARY KEY, state TEXT NOT NULL)')
        if replace:
            db.execute('DELETE FROM items')
        for row in rows:
            db.execute('INSERT OR REPLACE INTO items VALUES (?, ?)',
                       (period_key(row.get('kind', 'daily'), row['day']), row['status']))
    os.chmod(path, 0o600)


def trusted_json(path, uid):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022 or info.st_nlink != 1:
            raise ValueError('Untrusted source snapshot')
        with os.fdopen(fd, 'rb', closefd=False) as handle:
            raw = handle.read(262145)
        if len(raw) > 262144:
            raise ValueError('Source snapshot exceeds bound')
        value = json.loads(raw)
        return value, {'source_path': str(path), 'source_sha256': hashlib.sha256(raw).hexdigest(),
                       'source_published_mtime_ns': info.st_mtime_ns}
    finally:
        os.close(fd)


def latest_source(source, day, uid=0, *, kind='daily'):
    canonical_day(day)
    period_key(kind, day)
    files = [p for p in source.iterdir()
             if re.fullmatch(kind + '-' + day + r'(?:-update-[0-9a-f]{24})?\.json', p.name)]
    if not files:
        return None
    # Root publisher atomically writes each immutable snapshot. Filename hashes
    # are not chronological. This is publication time, not download completion.
    path = max(files, key=lambda p: p.lstat().st_mtime_ns)
    value, evidence = trusted_json(path, uid)
    expected = kind + '-' + day + ('-update-' + value['update_id'] if value.get('update_id') else '') + '.json'
    if path.name != expected or value.get('day') != day or value.get('kind') != kind:
        raise ValueError('Source snapshot identity mismatch')
    return value, evidence


class Notifier:
    def __init__(self, root, source, first_day, *, api, source_uid=0, first_weekly_end=None):
        self.root, self.source = Path(root), Path(source)
        self.first_day = datetime.fromisoformat(canonical_day(first_day)).date()
        self.api, self.source_uid = api, source_uid
        self.first_weekly_end = (datetime.fromisoformat(canonical_day(first_weekly_end)).date()
                                 if first_weekly_end is not None else None)
        if self.first_weekly_end is not None and self.first_weekly_end.weekday() != 6:
            raise ValueError('Weekly cutoff must be Sunday')

    def deliver(self, report, evidence):
        path = self.root / 'deliveries' / (period_key(report['kind'], report['day']) + '.json')
        ledger = json.loads(path.read_text()) if path.exists() else {'day': report['day'], 'entries': []}
        if any(e['status'] in ('SENDING', 'ACCEPTED', 'UNCERTAIN') for e in ledger['entries']):
            return 'DELIVERY_UNCERTAIN_NO_REPLAY', 0
        fingerprint = signature(report)
        if ledger['entries'] and ledger['entries'][-1]['signature'] == fingerprint:
            return 'SENT', 0
        text = render(report, update=bool(ledger['entries']))
        entry = {'signature': fingerprint, 'status': 'SENDING', 'text': text,
                 'chat_id': CHAT, 'thread_id': THREAD, **evidence}
        ledger['entries'].append(entry)
        atomic(path, ledger)  # Durable claim before any Telegram call.
        try:
            workload(self.root, [{'day': report['day'], 'kind': report['kind'], 'status': 'SENDING'}], replace=False)
            answer = self.api('sendMessage', {'chat_id': CHAT, 'message_thread_id': THREAD, 'text': text,
                                             'disable_web_page_preview': True, 'disable_notification': False})
            mid = answer.get('message_id')
            if (type(mid) is not int or answer.get('chat', {}).get('id') != CHAT or
                    answer.get('message_thread_id') != THREAD or answer.get('text') != text):
                raise ValueError('Telegram response identity mismatch')
            entry.update(status='ACCEPTED', message_id=mid)
            atomic(path, ledger)
            try:
                back = self.api('editMessageText', {'chat_id': CHAT, 'message_id': mid, 'text': text})
                confirmed = (back.get('message_id') == mid and back.get('chat', {}).get('id') == CHAT and
                             back.get('message_thread_id') == THREAD and back.get('text') == text)
            except RuntimeError as exc:
                confirmed = 'message is not modified' in str(exc).lower()
            entry.update(status='SENT' if confirmed else 'UNCERTAIN', content_readback=bool(confirmed))
        except Exception as exc:
            entry.update(status='UNCERTAIN', error_type=type(exc).__name__)
        atomic(path, ledger)
        return ('SENT' if entry['status'] == 'SENT' else 'DELIVERY_UNCERTAIN_NO_REPLAY'), 1

    def tick(self, now):
        now = now.astimezone(MSK)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.root / 'worker.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {'status': 'BUSY'}
            day, last = self.first_day, now.date() - timedelta(days=1)
            pending, sent, unknown, daily_delivered = [], 0, False, set()
            while day <= last:
                key = day.isoformat()
                try:
                    item = latest_source(self.source, key, self.source_uid)
                    if item is None:
                        pending.append({'day': key, 'status': 'WAITING_FOR_SOURCE'})
                    elif not ready(item[0]):
                        pending.append({'day': key, 'status': 'WAITING_FOR_DOWNLOAD_COMPLETION'})
                    else:
                        status, attempts = self.deliver(*item)
                        sent += attempts
                        if status != 'SENT':
                            pending.append({'day': key, 'status': status})
                        else:
                            daily_delivered.add(key)
                except Exception as exc:
                    unknown = True
                    pending.append({'day': key, 'status': 'SOURCE_OR_LOCAL_ERROR', 'error_type': type(exc).__name__})
                day += timedelta(days=1)
            week, last_week = self.first_weekly_end, completed_week_end(now)
            while week is not None and week <= last_week:
                key = week.isoformat()
                try:
                    item = latest_source(self.source, key, self.source_uid, kind='weekly')
                    if item is None:
                        pending.append({'day': key, 'kind': 'weekly', 'status': 'WAITING_FOR_SOURCE'})
                    elif not ready(item[0]):
                        pending.append({'day': key, 'kind': 'weekly', 'status': 'WAITING_FOR_DOWNLOAD_COMPLETION'})
                    elif key not in daily_delivered:
                        pending.append({'day': key, 'kind': 'weekly', 'status': 'WAITING_FOR_DAILY_DELIVERY'})
                    else:
                        status, attempts = self.deliver(*item)
                        sent += attempts
                        if status != 'SENT':
                            pending.append({'day': key, 'kind': 'weekly', 'status': status})
                except Exception as exc:
                    unknown = True
                    pending.append({'day': key, 'kind': 'weekly', 'status': 'SOURCE_OR_LOCAL_ERROR',
                                    'error_type': type(exc).__name__})
                week += timedelta(days=7)
            value = {'status': 'UNKNOWN' if unknown else ('WAITING' if pending else 'IDLE'),
                     'queue_size': None if unknown else len(pending), 'pending': pending,
                     'notification_attempts': sent, 'checked_at_msk': now.isoformat(), 'llm_calls': 0,
                     'marketplace_requests': 0, 'rule_id': RULE}
            workload(self.root, pending)
            atomic(self.root / 'status.json', value)
            return value


def transport(cfg):
    path = Path(cfg['transport_path'])
    if hashlib.sha256(path.read_bytes()).hexdigest() != cfg['transport_sha256']:
        raise ValueError('Existing Telegram helper changed; inspect before use')
    spec = importlib.util.spec_from_file_location('_cabinet_status_transport', path)
    if spec is None or spec.loader is None:
        raise ValueError('Existing Telegram helper unavailable')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.api


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('serve', 'once', 'preview', 'verify'))
    parser.add_argument('--kind', choices=('daily', 'weekly'), default='daily', help='Preview/verify report kind')
    args = parser.parse_args()
    cfg = json.loads((ROOT / 'policy.json').read_text())
    if cfg['destination'] != {'chat_id': CHAT, 'thread_id': THREAD} or cfg['source'] != str(SOURCE):
        raise ValueError('Scope configuration mismatch')
    if args.action == 'preview':
        day = (completed_week_end(datetime.now(MSK)) if args.kind == 'weekly' else
               datetime.now(MSK).date() - timedelta(days=1)).isoformat()
        item = latest_source(SOURCE, day, kind=args.kind)
        if item is None:
            raise ValueError('No completed source snapshot')
        print(render(item[0]))
        return
    if args.action == 'verify':
        day = (completed_week_end(datetime.now(MSK)) if args.kind == 'weekly' else
               datetime.now(MSK).date() - timedelta(days=1)).isoformat()
        item = latest_source(SOURCE, day, kind=args.kind)
        if item is None:
            raise ValueError('No completed source snapshot')
        ledger = json.loads((ROOT / 'deliveries' / (period_key(args.kind, day) + '.json')).read_text())
        entry = ledger['entries'][-1]
        if entry['status'] != 'SENT' or not entry['content_readback'] or entry['signature'] != signature(item[0]):
            raise ValueError('Delivery acceptance not verified')
        if entry['chat_id'] != CHAT or entry['thread_id'] != THREAD:
            raise ValueError('Wrong delivery scope')
        print(json.dumps({'verified': True, 'day': day, 'message_id': entry['message_id'], 'thread_id': THREAD}))
        return
    service = Notifier(ROOT, SOURCE, cfg['first_business_day'], api=transport(cfg),
                       first_weekly_end=cfg.get('first_weekly_end'))
    if args.action == 'serve':
        atomic(ROOT / 'ready.json', {'pid': os.getpid(), 'rule_id': RULE, 'mode': 'serve', 'llm_calls': 0,
                                    'weekly_enabled': service.first_weekly_end is not None,
                                    'runtime_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()})
    while True:
        service.tick(datetime.now(MSK))
        if args.action != 'serve':
            return
        time.sleep(cfg['poll_seconds'])


if __name__ == '__main__':
    main()

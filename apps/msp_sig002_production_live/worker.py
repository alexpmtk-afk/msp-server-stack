#!/usr/bin/env python3
"""Independent SIG-002 worker: five-second local ticks, event-only lazy AI."""
from __future__ import annotations
import argparse
from contextlib import contextmanager, closing
from datetime import datetime, timezone
import fcntl
from functools import partial
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import tempfile
import subprocess
import time
from urllib.parse import quote
import integration as adapters

ROOT = Path(__file__).resolve().parent
SERVICE = 'msp-sig002-production-live.service'
INTERVAL = 5



# Offline candidate: shared idle helper is installed separately, fail-open if absent.
class _MspFastGate:
    reason = 'helper_unavailable'
    def due(self): return True
    def completed(self): pass
    def failed(self): pass

def _msp_idle_gate(component, **paths):
    try:
        import importlib.util as _idle_import
        _spec = _idle_import.spec_from_file_location('_msp_idle_polling_v1', '/home/hermes/.local/share/msp/polling/msp_idle_polling.py')
        _module = _idle_import.module_from_spec(_spec)
        _spec.loader.exec_module(_module)
        return _module.make_gate(component, **paths)
    except Exception:
        return _MspFastGate()

@contextmanager
def worker_lock(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.open('a') as handle:
        path.chmod(0o600)
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def service_readiness():
    """Only nonsecret user-unit properties; never install/start/reload anything."""
    try:
        result = subprocess.run(['systemctl', '--user', 'show', SERVICE,
            '--property=ActiveState,SubState,MainPID,ExecStart'], capture_output=True, text=True, timeout=10)
        props = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
        pid = int(props.get('MainPID', '0'))
        argv_match = re.search(r'argv\[\]=(.*?)\s*;', props.get('ExecStart', ''))
        argv = shlex.split(argv_match[1]) if argv_match else []
        script = str(ROOT / 'worker.py')
        script_index = argv.index(script) if script in argv else -1
        exact_worker = script_index >= 0 and argv[script_index + 1:script_index + 2] == ['run']
        ready = (result.returncode == 0 and props.get('ActiveState') == 'active'
                 and props.get('SubState') == 'running' and pid > 0 and exact_worker)
        return {'unit': SERVICE, 'ready': ready, 'main_pid': pid,
                'active': props.get('ActiveState') == 'active'}
    except Exception:
        return {'unit': SERVICE, 'ready': False, 'main_pid': 0, 'active': False}


def snapshot_counts(path, scratch_dir=None):
    """Read source bytes only; SQLite may create shm ONLY in private scratch.

    Even SQLite mode=ro can create/change live -wal/-shm files. Copy main+WAL
    without source SQLite opens, reject a changing copy, then let SQLite recover
    committed frames in the disposable copy. Never use immutable on live WAL.
    """
    path = Path(path)
    wal = Path(str(path) + '-wal')
    def signature():
        result = []
        for file in (path, wal):
            try:
                st = file.stat()
                result.append((st.st_ino, st.st_size, st.st_mtime_ns))
            except FileNotFoundError:
                result.append(None)
        return result
    with tempfile.TemporaryDirectory(prefix='sig002-status-', dir=scratch_dir or os.environ.get('TMPDIR')) as folder:
        copied = Path(folder) / 'snapshot.sqlite3'
        for attempt in range(3):
            before = signature()
            try:
                shutil.copyfile(path, copied)
                copied.chmod(0o600)
                copied_wal = Path(str(copied) + '-wal')
                copied_wal.unlink(missing_ok=True)
                if before[1] is not None:
                    shutil.copyfile(wal, copied_wal)
                    copied_wal.chmod(0o600)
            except FileNotFoundError:
                continue
            if before == signature():
                break
        else:
            raise sqlite3.OperationalError('Read-only snapshot changed during capture')
        with closing(sqlite3.connect('file:' + quote(str(copied), safe='/') + '?mode=ro', uri=True)) as db:
            db.execute('PRAGMA query_only=ON')
            tables = ['cases', 'ingress', 'deliveries']
            for extra in ('reminders', 'arrival_checks'):
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (extra,)).fetchone():
                    tables.append(extra)
            return {table: dict(db.execute('SELECT status,COUNT(*) FROM ' + table + ' GROUP BY status').fetchall())
                    for table in tables}


def status(settings_path=adapters.SETTINGS_PATH):
    """Read-only: no Engine/Book construction, migrations, WAL writes or chmod."""
    config = adapters.settings(settings_path)
    path = Path(config.get('engine_db', adapters.ENGINE_DB))
    result = {'enabled': config['enabled'], 'service': service_readiness(), 'database_present': path.is_file(),
              'cases': {}, 'ingress': {}, 'deliveries': {}}
    if path.is_file():
        try:
            result.update(snapshot_counts(path, config.get('status_scratch_dir')))
        except (sqlite3.Error, OSError) as error:
            result['database_error'] = type(error).__name__
    result['ready'] = config['enabled'] and result['service']['ready'] and result['database_present'] and 'database_error' not in result
    return result


def interpret(case, messages):
    if not messages:
        raise ValueError('Model input must be nonempty')
    from semantic import interpret as semantic_interpret
    return semantic_interpret(case, messages)


def build_engine(config):
    """Caller MUST hold flock. Only worker once/run calls this constructor."""
    from engine import Engine, Book
    book = Book(config.get('book_db', adapters.BOOK_DB))
    # Runtime's first enrollment is pinned; adapter also refuses any other ID.
    bound = {row['handle']: row for row in book.contacts()}
    for handle, expected in adapters.PINNED_CONTACTS.items():
        if handle in bound and (bound[handle]['chat_id'], bound[handle]['user_id']) != (expected, expected):
            raise ValueError('Pinned production identity mismatch')
    kwargs = {'sender': adapters.sender, 'interpreter': interpret,
              'registry_sink': adapters.RegistrySink(config.get('registry_db', adapters.REGISTRY_DB)),
              'evaluator': adapters.evaluator, 'markup_provider': adapters.price_markup,
              'markup_binder': adapters.bind_price, 'recover': True,
              'arrival_reader': adapters.arrival_stock}
    if config.get('buttons_db'):
        kwargs['markup_provider'] = partial(adapters.price_markup, db_path=config['buttons_db'])
        kwargs['markup_binder'] = partial(adapters.bind_price, db_path=config['buttons_db'])
    if config.get('production_db'):
        kwargs['evaluator'] = partial(adapters.evaluator, db_path=config['production_db'])
    return Engine(config.get('engine_db', adapters.ENGINE_DB), book, **kwargs)


def health(config, state, error=None):
    value = {'state': state, 'at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
             'pid': os.getpid(), 'idle_ai': False}
    if error is not None:
        value['error_class'] = type(error).__name__
    path = Path(config.get('health_path', ROOT / 'health.json'))
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name(path.name + '.' + str(os.getpid()) + '.tmp')
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as out:
            json.dump(value, out, sort_keys=True)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    return value


def once(settings_path=adapters.SETTINGS_PATH):
    config = adapters.settings(settings_path)
    if not config['enabled']:
        return {'state': 'disabled', 'idle_ai': False}
    with worker_lock(config.get('lock_path', ROOT / 'worker.lock')):
        try:
            engine = build_engine(config)
            engine.tick()
            return health(config, 'tick_ok')
        except Exception as error:
            health(config, 'error', error)
            raise


def run(settings_path=adapters.SETTINGS_PATH):
    supervised = service_readiness()
    if not supervised['ready'] or supervised.get('main_pid') != os.getpid() or not os.environ.get('INVOCATION_ID'):
        raise RuntimeError('Independent systemd user supervision required')
    config = adapters.settings(settings_path)
    if not config['enabled']:
        return {'state': 'disabled', 'idle_ai': False}
    with worker_lock(config.get('lock_path', ROOT / 'worker.lock')):
        try:
            engine = build_engine(config)
            idle_gate = _msp_idle_gate('sig002-production-live', engine=engine.path, book=config.get('book_db', adapters.BOOK_DB), settings=settings_path)
            while adapters.settings(settings_path).get('enabled'):
                if idle_gate.due():
                    engine.tick()
                    idle_gate.completed()
                    health(config, 'tick_ok')
                else:
                    health(config, 'idle')
                time.sleep(INTERVAL)
            return health(config, 'disabled')
        except Exception as error:
            health(config, 'error', error)
            raise


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=['status', 'once', 'run'])
    p.add_argument('--settings', default=str(adapters.SETTINGS_PATH))
    args = p.parse_args(argv)
    try:
        result = globals()[args.action](args.settings)
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception as error:
        print(json.dumps({'state': 'error', 'error_class': type(error).__name__, 'idle_ai': False}, sort_keys=True))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

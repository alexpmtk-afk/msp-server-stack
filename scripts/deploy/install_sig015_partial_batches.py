#!/usr/bin/env python3
"""Owner-authorized SIG015 partial-batch installation, never a business run.

Uses the existing runtime lock; refuses active items/operations or drift. Only
additive backed-up schema migration and an explicit seven-file release are
installed. No systemd/Gateway/AGENTS edits, no credentials or network calls.
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

# Fixed installed release baseline, not HEAD^ (which changes on review commits).
BASELINE = '11cc86acbfeefc36c466810483ea02b98ddde6e6'
FILES = ('worker.py', 'live.py', 'human_exception.py', 'daily_reuse.py',
         'runtime.py', 'connection_retry.py', 'partial_batches.py')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def history(db):
    result = {}
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'sig015_*' ORDER BY name"):
        if name in ('sig015_result_batches', 'sig015_result_claims', 'sig015_stage_outbox'):
            continue
        # name is an SQLite identifier, quoted rather than external SQL input.
        rows = db.execute('SELECT * FROM "'+name.replace('"', '""')+'" ORDER BY rowid').fetchall()
        encoded = json.dumps(rows, ensure_ascii=False, default=lambda x:x.hex()).encode()
        result[name] = dict(rows=len(rows), sha256=digest(encoded))
    return result


def atomic(path, content):
    tmp = path.with_name(path.name+'.partial-install')
    with tmp.open('xb') as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def install(root, runtime, evidence, commit):
    os.umask(0o077)
    root, runtime, evidence = Path(root).resolve(), Path(runtime).resolve(), Path(evidence).resolve()
    head = subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True).strip()
    if head != commit:
        raise ValueError('Exact published commit required')
    if subprocess.check_output(['git', '-C', str(root), 'status', '--porcelain'], text=True).strip():
        raise ValueError('Release checkout is dirty')
    settings_path = runtime/'settings.json'
    settings = json.loads(settings_path.read_text())
    if settings.get('partial_human_batches'):
        raise ValueError('Already enabled; verify existing acceptance instead of reinstalling')
    lock_path = Path(settings.get('lock_file', settings['registry_db']+'.sig015-test.lock'))
    with lock_path.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        db_path = Path(settings['registry_db']).resolve()
        with closing(sqlite3.connect(db_path.as_uri()+'?mode=ro', uri=True)) as db:
            if db.execute("SELECT 1 FROM sig015_live_operations WHERE state NOT IN ('finished','finished_uncertain') LIMIT 1").fetchone():
                raise ValueError('Active business operation: installation refused')
            if db.execute("SELECT 1 FROM sig015_test_items WHERE state!='done' LIMIT 1").fetchone():
                raise ValueError('Active item: installation refused')
            before = history(db)
        # Never overwrite concurrent runtime edits or a different installed base.
        for name in FILES:
            path = runtime/name
            if path.is_symlink():
                raise ValueError('Runtime symlink refused')
            baseline = subprocess.run(['git', '-C', str(root), 'show', BASELINE+':apps/msp_sig015_test/'+name], capture_output=True)
            if baseline.returncode == 0:
                if not path.is_file() or path.read_bytes() != baseline.stdout:
                    raise ValueError('Installed base differs: '+name)
            elif path.exists():
                raise ValueError('Unexpected new module already installed: '+name)
        evidence.mkdir(parents=True, exist_ok=False)
        backup = evidence/'code-before'
        backup.mkdir()
        for name in (*FILES, 'settings.json', 'OPERATIONS.md'):
            if (runtime/name).exists():
                shutil.copy2(runtime/name, backup/name)
        sys.path.insert(0, str(root))
        from apps.msp_sig015_test.partial_batches import migrate
        migrate(db_path, evidence/'registry-before.sqlite3')
        with closing(sqlite3.connect(db_path.as_uri()+'?mode=ro', uri=True)) as db:
            if history(db) != before:
                raise ValueError('Historical SIG015 rows changed')
        for name in FILES:
            atomic(runtime/name, (root/'apps/msp_sig015_test'/name).read_bytes())
        cutoff = datetime.now(timezone.utc).isoformat()
        settings.update(partial_human_batches=True, partial_human_cutoff=cutoff)
        atomic(settings_path, (json.dumps(settings, ensure_ascii=False, indent=2)+'\n').encode())
        readback = json.loads(settings_path.read_text())
        if readback != settings:
            raise ValueError('Settings readback failed')
        hashes = {}
        for name in FILES:
            content = (runtime/name).read_bytes()
            if content != (root/'apps/msp_sig015_test'/name).read_bytes():
                raise ValueError('Installed code readback failed: '+name)
            hashes[name] = digest(content)
        result = dict(installed=True, commit=commit, runtime=str(runtime), installed_at=cutoff,
            cutoff=cutoff, runtime_sha256=hashes, history_before=before,
            sig015_history_unchanged=True, backup=str(evidence/'registry-before.sqlite3'),
            business_calls=0, telegram_calls=0, google_calls=0,
            agents_update='blocked_by_instruction_file_guard', future_live_signal='not_simulated')
        atomic(evidence/'installation.json', (json.dumps(result, ensure_ascii=False, indent=2)+'\n').encode())
        return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', required=True, type=Path)
    p.add_argument('--runtime', required=True, type=Path)
    p.add_argument('--evidence', required=True, type=Path)
    p.add_argument('--commit', required=True)
    args = p.parse_args()
    print(json.dumps(install(args.root, args.runtime, args.evidence, args.commit), ensure_ascii=False))


if __name__ == '__main__':
    main()

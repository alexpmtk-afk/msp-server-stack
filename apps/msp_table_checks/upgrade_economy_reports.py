"""Scoped economy-report date extension: locked, backed up, no network or replay."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))
import checks
from upgrade_freshness import atomic_bytes

ROOT = Path('/home/hermes/.local/share/msp/table-checks')
IDS = {'economy_oz_laser', 'economy_oz_novok', 'economy_wb_novok', 'economy_oz_ultra', 'economy_wb_laser', 'economy_wb_ultra'}
EXISTING = {'checks.py', 'runtime.py'}
ADDED = {'economy_reports.py'}


def digest(value):
    return hashlib.sha256(value).hexdigest()


def main():
    os.umask(0o077)
    manifest = json.loads((APP.parents[1] / 'deploy/table-checks/release.json').read_text())
    expected = manifest['economy_reports_upgrade']['before_code_sha256']
    if set(expected) != EXISTING:
        raise ValueError('UPGRADE_SCOPE')
    templates = json.loads((APP / 'registry.example.json').read_text())
    additions = [s for s in templates['sources'] if s['id'] in IDS]
    bindings = json.loads((ROOT / 'economy-source-bindings.json').read_text())
    if {s['id'] for s in additions} != IDS or len(additions) != 6 or set(bindings) != IDS:
        raise ValueError('SOURCE_SCOPE')
    if len({v['book'] for v in bindings.values()}) != 1 or len({v['gid'] for v in bindings.values()}) != 6:
        raise ValueError('BINDING_IDENTITY')
    for source in additions:
        binding = bindings[source['id']]
        if binding['tab'] != source['tab'] or type(binding['gid']) is not int or binding['gid'] < 0:
            raise ValueError('BINDING_IDENTITY')
        source.update(book=binding['book'], gid=binding['gid'])
    backup = ROOT / 'upgrades/economy-reports-20261209'
    with (ROOT / 'worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = subprocess.run(['systemctl', '--user', 'is-active', 'msp-table-checks-worker.service'],
                               capture_output=True, text=True, timeout=15).stdout.strip()
        if state != 'inactive':
            raise ValueError('WORKER_NOT_IDLE')
        paths = {name: ROOT / 'release' / name for name in EXISTING | ADDED | {'registry.json'}}
        before = {name: path.read_bytes() if path.exists() else None for name, path in paths.items()}
        raw_registry = before['registry.json']
        if raw_registry is None:
            raise ValueError('MISSING_REGISTRY')
        config = json.loads(raw_registry)
        existing = [s for s in config['sources'] if s['id'] in IDS]
        if existing:
            if existing == additions and all(before[n] == (APP / n).read_bytes() for n in EXISTING | ADDED):
                print('{"status":"ALREADY_INSTALLED"}')
                return
            raise ValueError('PRIOR_SOURCE_REQUIRES_INSPECTION')
        if backup.exists():
            raise ValueError('PRIOR_UPGRADE_REQUIRES_INSPECTION')
        if any(before[n] is not None for n in ADDED):
            raise ValueError('UNEXPECTED_ADDED_MODULE')
        for name, sha in expected.items():
            raw = before[name]
            if raw is None or digest(raw) != sha:
                raise ValueError('BEFORE_CODE_DRIFT')
        config['sources'].extend(additions)
        checks.validate(config)
        after = {n: (APP / n).read_bytes() for n in EXISTING | ADDED}
        after['registry.json'] = (json.dumps(config, ensure_ascii=False, indent=2) + '\n').encode()
        backup.mkdir(parents=True, mode=0o700)
        for name, value in before.items():
            if value is not None:
                atomic_bytes(backup / name, value)
        try:
            for name in ('economy_reports.py', 'checks.py', 'runtime.py', 'registry.json'):
                atomic_bytes(paths[name], after[name])
            if not all(paths[n].read_bytes() == value for n, value in after.items()):
                raise ValueError('AFTER_READBACK')
            result = {'status': 'INSTALLED', 'source_ids_added': sorted(IDS),
                      'before_sha256': {n: digest(v) if v is not None else None for n, v in before.items()},
                      'after_sha256': {n: digest(v) for n, v in after.items()},
                      'daily_history_modified': False, 'network_calls': 0, 'model_calls': 0,
                      'telegram_calls': 0, 'services_started': False}
            atomic_bytes(backup / 'installation.json', (json.dumps(result, indent=2) + '\n').encode())
        except Exception:
            for name, value in before.items():
                if value is None:
                    paths[name].unlink(missing_ok=True)
                else:
                    atomic_bytes(paths[name], value)
            raise
    print(json.dumps(result))


if __name__ == '__main__':
    main()

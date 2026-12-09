"""Locked SPP-source upgrade, no network/notifications/services/history replay."""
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
IDS = {'wb_spp', 'oz_spp'}


def digest(value):
    return hashlib.sha256(value).hexdigest()


def main():
    os.umask(0o077)
    manifest = json.loads((APP.parents[1] / 'deploy/table-checks/release.json').read_text())
    expected = manifest['spp_upgrade']['before_code_sha256']
    if set(expected) != {'checks.py', 'runtime.py'}:
        raise ValueError('UPGRADE_SCOPE')
    templates = json.loads((APP / 'registry.example.json').read_text())
    additions = [s for s in templates['sources'] if s['id'] in IDS]
    if {s['id'] for s in additions} != IDS or len(additions) != 2:
        raise ValueError('SOURCE_SCOPE')
    bindings = json.loads((ROOT / 'spp-source-bindings.json').read_text())
    if set(bindings) != IDS:
        raise ValueError('BINDING_SCOPE')
    backup = ROOT / 'upgrades/spp-20261209'
    with (ROOT / 'worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = subprocess.run(['systemctl', '--user', 'is-active', 'msp-table-checks-worker.service'],
                               capture_output=True, text=True, timeout=15).stdout.strip()
        if state != 'inactive':
            raise ValueError('WORKER_NOT_IDLE')
        paths = {name: ROOT / 'release' / name for name in ('checks.py', 'runtime.py', 'registry.json')}
        before = {name: path.read_bytes() for name, path in paths.items()}
        config = json.loads(before['registry.json'])
        anchors = [s for s in config['sources'] if s['id'] == 'product_price']
        if len(anchors) != 1:
            raise ValueError('SOURCE_ANCHOR')
        for source in additions:
            binding = bindings[source['id']]
            if (binding['book'] != anchors[0]['book'] or binding['tab'] != source['tab'] or
                    type(binding['gid']) is not int or binding['gid'] < 0):
                raise ValueError('BINDING_IDENTITY')
            source.update(book=binding['book'], gid=binding['gid'])
        existing = [s for s in config['sources'] if s['id'] in IDS]
        if existing:
            if (existing == additions and all(before[n] == (APP / n).read_bytes() for n in expected)):
                print('{"status":"ALREADY_INSTALLED"}')
                return
            raise ValueError('PRIOR_SOURCE_REQUIRES_INSPECTION')
        if backup.exists():
            raise ValueError('PRIOR_UPGRADE_REQUIRES_INSPECTION')
        for name, sha in expected.items():
            if digest(before[name]) != sha:
                raise ValueError('BEFORE_CODE_DRIFT: ' + name)
        config['sources'].extend(additions)
        checks.validate(config)
        after = {n: (APP / n).read_bytes() for n in expected}
        after['registry.json'] = (json.dumps(config, ensure_ascii=False, indent=2) + '\n').encode()
        backup.mkdir(parents=True, mode=0o700)
        for name, value in before.items():
            atomic_bytes(backup / name, value)
        try:
            for name, value in after.items():
                atomic_bytes(paths[name], value)
            if not all(paths[n].read_bytes() == value for n, value in after.items()):
                raise ValueError('AFTER_READBACK')
            result = {'status': 'INSTALLED', 'before_sha256': {n: digest(v) for n, v in before.items()},
                      'after_sha256': {n: digest(v) for n, v in after.items()},
                      'source_ids_added': sorted(IDS), 'daily_history_modified': False,
                      'network_calls': 0, 'model_calls': 0, 'telegram_calls': 0, 'services_started': False}
            atomic_bytes(backup / 'installation.json', (json.dumps(result, indent=2) + '\n').encode())
        except Exception:
            for name, value in before.items():
                atomic_bytes(paths[name], value)
            raise
    print(json.dumps(result))


if __name__ == '__main__':
    main()

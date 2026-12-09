"""Scoped, locked upgrade: add the owner-approved header date check only.

Does not start services, call Google/Telegram/model, or alter daily history.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

APP = Path(__file__).resolve().parent
ROOT = Path('/home/hermes/.local/share/msp/table-checks')


def sha(value):
    return hashlib.sha256(value).hexdigest()


def atomic_bytes(path, value):
    fd, name = tempfile.mkstemp(prefix='.upgrade-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def main():
    os.umask(0o077)
    release = json.loads((APP.parents[1] / 'deploy/table-checks/release.json').read_text())
    expected_before = release['freshness_upgrade']['before_code_sha256']
    if set(expected_before) != {'checks.py', 'runtime.py'}:
        raise ValueError('UPGRADE_SCOPE')
    example = json.loads((APP / 'registry.example.json').read_text())
    requested = example['sources'][0]['freshness']
    backup = ROOT / 'upgrades/freshness-20261209'
    with (ROOT / 'worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        active = subprocess.run(['systemctl', '--user', 'is-active', 'msp-table-checks-worker.service'],
                                capture_output=True, text=True, timeout=15).stdout.strip()
        if active != 'inactive':
            raise ValueError('WORKER_NOT_IDLE')
        paths = {name: ROOT / 'release' / name for name in ('checks.py', 'runtime.py', 'registry.json')}
        before = {name: path.read_bytes() for name, path in paths.items()}
        config = json.loads(before['registry.json'])
        sources = [s for s in config['sources'] if s['id'] == 'product_price']
        if len(sources) != 1:
            raise ValueError('SOURCE_IDENTITY')
        if (sources[0].get('freshness') == requested and
                all(before[name] == (APP / name).read_bytes() for name in expected_before)):
            print('{"status":"ALREADY_INSTALLED"}')
            return
        if 'freshness' in sources[0] or backup.exists():
            raise ValueError('PRIOR_UPGRADE_REQUIRES_INSPECTION')
        for name, digest in expected_before.items():
            if sha(before[name]) != digest:
                raise ValueError('BEFORE_CODE_DRIFT: ' + name)
        sources[0]['freshness'] = requested
        after = {name: (APP / name).read_bytes() for name in expected_before}
        after['registry.json'] = (json.dumps(config, ensure_ascii=False, indent=2) + '\n').encode()
        backup.mkdir(parents=True, mode=0o700)
        for name, value in before.items():
            atomic_bytes(backup / name, value)
        try:
            for name, value in after.items():
                atomic_bytes(paths[name], value)
            if not all(paths[name].read_bytes() == value for name, value in after.items()):
                raise ValueError('AFTER_READBACK')
            receipt = {'status': 'INSTALLED', 'before_sha256': {n: sha(v) for n, v in before.items()},
                       'after_sha256': {n: sha(v) for n, v in after.items()},
                       'daily_history_modified': False, 'services_started': False,
                       'network_calls': 0, 'model_calls': 0, 'telegram_calls': 0}
            atomic_bytes(backup / 'installation.json', (json.dumps(receipt, indent=2) + '\n').encode())
        except Exception:
            for name, value in before.items():
                atomic_bytes(paths[name], value)
            raise
    print(json.dumps(receipt))


if __name__ == '__main__':
    main()

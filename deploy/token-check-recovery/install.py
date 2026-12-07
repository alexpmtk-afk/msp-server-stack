"""Hash-pinned, transactional two-file upgrade; never starts a service."""
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

RULE = 'MSP_TOKEN_TECHNICAL_RECOVERY_V1_20261204'
# The extended decoder remains compatible with the old runtime. Installing it
# first and rolling the caller back first avoids an incompatible import window.
FILES = ('token_checks.py', 'runtime.py')
UNCHANGED = ('etc/systemd/system/msp-cabinet-token-checks.service',
             'etc/systemd/system/msp-cabinet-token-checks.timer',
             'usr/local/lib/msp-cabinet-token-checks/identity_probe.py',
             'usr/local/lib/msp-cabinet-token-checks/transport.json')


def digest(data): return hashlib.sha256(data).hexdigest()


def trusted(path, root, uid):
    path.relative_to(root)
    while True:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022:
            raise ValueError('Unsafe ownership, permissions or symlink: ' + path.name)
        if path == root: break
        path = path.parent


def read_regular(path, max_size=1048576):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > max_size:
            raise ValueError('Unsafe file shape: ' + path.name)
        data = stream.read(max_size + 1)
    if len(data) > max_size: raise ValueError('Oversize file')
    return data


def atomic(path, data, mode=0o644):
    fd, temp = tempfile.mkstemp(prefix='.token-upgrade-', dir=path.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(directory)
        finally: os.close(directory)
    finally:
        if os.path.exists(temp): os.unlink(temp)


def history(root):
    result = {}
    for rel in ('var/lib/msp-cabinet-token-checks/private',
                'var/lib/msp-cabinet-token-checks/public'):
        directory = root / rel
        if directory.is_symlink(): raise ValueError('History directory symlink')
        if directory.exists():
            for path in directory.iterdir():
                if re.fullmatch(r'\d{4}-\d{2}-\d{2}\.json', path.name):
                    result[str(path.relative_to(root))] = digest(read_regular(path))
    return result


def apply(root, source, *, uid=0):
    root = Path(root).absolute(); source = Path(source).absolute()
    trusted(source, root, uid)
    manifest_path = source / 'manifest.json'
    trusted(manifest_path, root, uid)
    manifest = json.loads(read_regular(manifest_path))
    if manifest.get('rule') != RULE or set(manifest.get('files', {})) != set(FILES):
        raise ValueError('Payload identity')
    if set(manifest.get('unchanged', {})) != set(UNCHANGED): raise ValueError('Unexpected protected paths')
    live = root / 'usr/local/lib/msp-cabinet-token-checks'
    state = root / 'var/lib/msp-cabinet-token-checks'
    trusted(live, root, uid); trusted(state, root, uid)
    installation = state / 'installation.json'
    trusted(installation, root, uid)
    lock_path = state / 'collector.lock'
    trusted(lock_path, root, uid)
    fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        receipt_path = state / 'recovery-20261204.json'
        if receipt_path.exists() or receipt_path.is_symlink():
            trusted(receipt_path, root, uid)
            receipt = json.loads(read_regular(receipt_path))
            if receipt.get('rule') != RULE or receipt.get('status') != 'INSTALLED_AWAITING_CALENDAR_CHECK':
                raise ValueError('Unknown prior upgrade')
            for name in FILES:
                trusted(live / name, root, uid)
                if digest(read_regular(live / name)) != manifest['files'][name]['after']:
                    raise ValueError('Previously installed code drift')
            for name in UNCHANGED:
                trusted(root / name, root, uid)
                if digest(read_regular(root / name)) != manifest['unchanged'][name]: raise ValueError('Protected dependency drift')
            return receipt
        before = {}; after = {}
        for name in FILES:
            trusted(live / name, root, uid); trusted(source / name, root, uid)
            before[name] = read_regular(live / name)
            after[name] = read_regular(source / name)
            if digest(before[name]) != manifest['files'][name]['before'] or digest(after[name]) != manifest['files'][name]['after']:
                raise ValueError('Code checksum mismatch: ' + name)
            compile(after[name], name, 'exec')
        for name in UNCHANGED:
            trusted(root / name, root, uid)
            if digest(read_regular(root / name)) != manifest['unchanged'][name]: raise ValueError('Protected dependency drift')
        old_installation = read_regular(installation)
        if digest(old_installation) != manifest['installation_before']: raise ValueError('Installation receipt drift')
        old = json.loads(old_installation)
        if old.get('rule') != 'MSP_CABINET_TOKEN_CHECKS_V1_20261130': raise ValueError('Wrong installation')
        original_history = history(root)
        upgrades = state / 'upgrades'
        if not upgrades.exists(): upgrades.mkdir(mode=0o700)
        trusted(upgrades, root, uid)
        backup = upgrades / 'technical-recovery-20261204'
        if backup.exists(): raise ValueError('Prior incomplete upgrade requires review')
        backup.mkdir(mode=0o700)
        for name, data in before.items(): atomic(backup / name, data, 0o600)
        atomic(backup / 'installation.json', old_installation, 0o600)
        receipt = {'rule': RULE, 'status': 'INSTALLED_AWAITING_CALENDAR_CHECK',
                   'installed_at': datetime.now(timezone.utc).isoformat(),
                   'files': {name: digest(after[name]) for name in FILES},
                   'provider_calls': 0, 'telegram_sends': 0, 'credentials_modified': False,
                   'history_preserved': True, 'protected_dependencies_preserved': True}
        try:
            for name, data in after.items(): atomic(live / name, data)
            for name in FILES:
                if digest(read_regular(live / name)) != digest(after[name]): raise ValueError('Installed readback mismatch')
            if history(root) != original_history: raise ValueError('Concurrent history change')
            old['manifest'].update(receipt['files'])
            old['technical_recovery'] = receipt
            atomic(installation, (json.dumps(old, ensure_ascii=False, indent=2)+'\n').encode())
            atomic(receipt_path, (json.dumps(receipt, ensure_ascii=False, indent=2)+'\n').encode())
        except BaseException:
            if receipt_path.exists():os.replace(receipt_path,backup/'failed-receipt.json')
            for name, data in reversed(list(before.items())): atomic(live / name, data)
            atomic(installation, old_installation)
            raise
        return receipt
    finally: os.close(fd)


if __name__ == '__main__':
    if os.geteuid() != 0: raise SystemExit('Administrator installation required')
    result = apply(Path('/'), Path(__file__).absolute().parent)
    print(json.dumps(result, ensure_ascii=False))

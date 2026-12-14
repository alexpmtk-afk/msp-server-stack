"""Locked, scoped migration to current economy rows; no network or replay."""
import fcntl
import hashlib
import json
from pathlib import Path
import subprocess
import sys

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))
import checks
from upgrade_freshness import atomic_bytes

ROOT = Path('/home/hermes/.local/share/msp/table-checks')
IDS = {'economy_' + m + '_' + s for m in ('wb', 'oz') for s in ('ultra', 'laser', 'novok')}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def history(root):
    return {str(p.relative_to(root)): digest(p.read_bytes())
            for name in ('runs', 'deliveries', 'activations')
            for p in (root / name).rglob('*.json')}


def upgrade(root=ROOT, before_sha=None, worker_state=None):
    root = Path(root)
    if before_sha is None:
        manifest = json.loads((APP.parents[1] / 'deploy/table-checks/release.json').read_text())
        before_sha = manifest['dynamic_articles_upgrade']['before_module_sha256']
    if worker_state is None:
        worker_state = lambda: subprocess.run(
            ['systemctl', '--user', 'is-active', 'msp-table-checks-worker.service'],
            capture_output=True, text=True, timeout=15).stdout.strip()
    backup = root / 'upgrades/dynamic-articles-20261214'
    with (root / 'worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if worker_state() != 'inactive':
            raise ValueError('WORKER_NOT_IDLE')
        paths = {n: root / 'release' / n for n in ('economy_reports.py', 'registry.json')}
        before = {n: p.read_bytes() for n, p in paths.items()}
        cfg = json.loads(before['registry.json'])
        selected = [s for s in cfg['sources'] if s['id'] in IDS]
        if {s['id'] for s in selected} != IDS or len(selected) != len(IDS):
            raise ValueError('SOURCE_SCOPE')
        for source in selected:
            source['article_policy'] = 'current_rows_v1'
            for report in source['reports']:
                report.pop('articles', None)
        checks.validate(cfg)
        after = {'economy_reports.py': (APP / 'economy_reports.py').read_bytes(),
                 'registry.json': (json.dumps(cfg, ensure_ascii=False, indent=2) + '\n').encode()}
        if all(before[n] == after[n] for n in paths):
            return {'status': 'ALREADY_INSTALLED'}
        if backup.exists() or digest(before['economy_reports.py']) != before_sha:
            raise ValueError('BEFORE_CODE_OR_BACKUP_DRIFT')
        saved_history = history(root)
        backup.mkdir(parents=True, mode=0o700)
        for n, raw in before.items():
            atomic_bytes(backup / n, raw)
        try:
            for n, raw in after.items():
                atomic_bytes(paths[n], raw)
            if any(paths[n].read_bytes() != raw for n, raw in after.items()):
                raise ValueError('AFTER_READBACK')
            if history(root) != saved_history:
                raise ValueError('HISTORY_CHANGED')
            result = {'status': 'INSTALLED', 'policy': 'current_rows_v1',
                      'before_sha256': {n: digest(raw) for n, raw in before.items()},
                      'after_sha256': {n: digest(raw) for n, raw in after.items()},
                      'history_sha256': saved_history, 'history_preserved': True,
                      'network_calls': 0, 'telegram_calls': 0, 'model_calls': 0}
            atomic_bytes(backup / 'installation.json', (json.dumps(result, indent=2) + '\n').encode())
        except Exception:
            for n, raw in before.items():
                atomic_bytes(paths[n], raw)
            raise
    return result


if __name__ == '__main__':
    result = upgrade()
    print(json.dumps({k: v for k, v in result.items() if k != 'history_sha256'}))

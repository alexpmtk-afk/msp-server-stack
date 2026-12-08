"""Explicit release gate. Default check is read-only; install never activates."""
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

SOURCE = Path(__file__).resolve().parent
ROOT = Path('/home/hermes/.local/share/msp/advertising')
DB = Path('/opt/mcp/data/msp/msp_signal_registry.sqlite3')
ARCHIVE = Path('/home/hermes/.hermes/channel-archive/messages.sqlite3')
PLUGIN = Path('/home/hermes/.hermes/plugins/msp-advertising')
CORE = ('engine.py','integrations.py','mcp.py','gateway_plugin.py','release.py')


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def files():
    return list(CORE) + sorted(p.name for p in SOURCE.glob('test*.py')) + [n for n in ('projection.py',) if (SOURCE/n).is_file()]


def prerequisites(settings, db=DB, archive=ARCHIVE):
    for name in files():
        if not (SOURCE/name).is_file():
            raise FileNotFoundError('Missing release component: ' + name)
    cutoff = datetime.fromisoformat(settings['cutoff_at'].replace('Z','+00:00'))
    if cutoff.tzinfo is None or type(settings['cutoff_message_id']) is not int or settings['cutoff_message_id'] < 0:
        raise ValueError('Explicit aware cutoff and exact message ID required')
    if settings.get('mode') != 'live':
        raise ValueError("Explicit mode='live' required, including disabled installation stage")
    if settings.get('enabled') is not False:
        raise ValueError('Install disabled first; explicit activation is a separate owner phase')
    blocks = settings['cabinet_blocks']
    if not blocks or any(not isinstance(k,str) or type(v) is not int or v not in (1,2,3) for k,v in blocks.items()):
        raise ValueError('Explicit source cabinet aliases -> verified block IDs required')
    with closing(sqlite3.connect('file:' + str(db) + '?mode=ro', uri=True)) as c:
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'signals','actions','events','subjects','links'} <= names:
            raise ValueError('Existing shared registry schema required')
        if c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('Registry integrity failed')
    with closing(sqlite3.connect('file:' + str(archive) + '?mode=ro', uri=True)) as c:
        latest = c.execute('SELECT COALESCE(MAX(message_id),0) FROM messages WHERE chat_id=?', ('-1003375632914',)).fetchone()[0]
    if settings['cutoff_message_id'] < latest:
        raise ValueError('Cutoff would replay archived history; refresh cutoff before install')
    return {'ready': True, 'files': {n:sha(SOURCE/n) for n in files()}, 'settings': settings, 'latest_source_message_id': latest, 'network_used': False, 'projection_installation': 'parent phase; candidate included but existing journal untouched'}


def tests():
    script = """import sys,unittest,urllib.request,socket
sys.path.insert(0,sys.argv[1])
def denied(*a,**kw): raise AssertionError('Release tests must not access external network')
urllib.request.OpenerDirector.open=denied
socket.create_connection=denied
suite=unittest.defaultTestLoader.discover(sys.argv[1],pattern='test*.py')
result=unittest.TextTestRunner(verbosity=2).run(suite)
print('HERMETIC_ADVERTISING_TESTS',result.testsRun,'PASS' if result.wasSuccessful() else 'FAIL')
raise SystemExit(not result.wasSuccessful())
"""
    result = subprocess.run([sys.executable,'-c',script,str(SOURCE)], text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=dict(os.environ, TMPDIR='/home/hermes/.hermes/cache/scratch'))
    if result.returncode:
        raise RuntimeError(result.stdout)
    return result.stdout


def install(settings, root=ROOT, plugin=PLUGIN, db=DB, archive=ARCHIVE, *, run_tests=True):
    root, plugin, db = Path(root), Path(plugin), Path(db)
    if (root/'settings.json').exists() or (root/'installation.json').exists() or plugin.exists():
        raise FileExistsError('Existing installation; inspect, do not reset/replay')
    gate = prerequisites(settings, db, archive)
    evidence = tests() if run_tests else 'TEST_FIXTURE_ONLY'
    if gate['files'] != {n:sha(SOURCE/n) for n in files()}:
        raise ValueError('Source changed during release gate')
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    with open(str(db) + '.advertising.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Fail if a cutoff went stale while the hermetic acceptance suite ran.
        prerequisites(settings, db, archive)
        backup = root/'registry-before-install.sqlite3'
        if backup.exists():
            raise FileExistsError('Backup exists; inspect previous partial install')
        with closing(sqlite3.connect('file:' + str(db) + '?mode=ro', uri=True)) as source, closing(sqlite3.connect(backup)) as target:
            source.backup(target)
        backup.chmod(0o600)
        for name, digest in gate['files'].items():
            shutil.copy2(SOURCE/name, root/name)
            (root/name).chmod(0o600)
            if sha(root/name) != digest:
                raise ValueError('Installed hash mismatch: ' + name)
        spec = importlib.util.spec_from_file_location('msp_advertising_install_engine', root/'engine.py')
        engine = importlib.util.module_from_spec(spec); spec.loader.exec_module(engine)
        engine.Store.initialize(db)
        with closing(sqlite3.connect(db)) as c:
            if c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('Post-migration integrity failed')
        plugin.mkdir(parents=True, mode=0o700)
        shutil.copy2(root/'gateway_plugin.py', plugin/'__init__.py')
        (plugin/'plugin.yaml').write_text('name: msp-advertising\nversion: 1.0.0\ndescription: Durable approved WB advertising signals.\nauthor: Local\nkind: standalone\n')
        settings = dict(settings, enabled=False, model_calls_enabled=False)
        (root/'settings.json').write_text(json.dumps(settings,ensure_ascii=False,indent=2)); (root/'settings.json').chmod(0o600)
        receipt = dict(gate, installed_at=datetime.now(timezone.utc).isoformat(), backup=str(backup), backup_sha256=sha(backup), activated=False, tests=evidence, plugin_sha256=sha(plugin/'__init__.py'))
        (root/'manifest.json').write_text(json.dumps(gate['files'],indent=2))
        (root/'installation.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2))
        (root/'installation.json').chmod(0o600)
        return receipt


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['check','test','install'])
    parser.add_argument('--settings', type=Path)
    args = parser.parse_args()
    if args.action == 'test':
        print(tests())
    else:
        if not args.settings:
            parser.error('--settings required; cutoff must be deliberate')
        settings = json.loads(args.settings.read_text())
        print(json.dumps(prerequisites(settings) if args.action == 'check' else install(settings), ensure_ascii=False, indent=2))

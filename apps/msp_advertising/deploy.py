"""Hash-pinned, nonprivileged staging and additive installation coordinator.

No activation, Telegram messages, Google writes or campaign pauses occur here.
Activation and readback of the existing Gateway are separate owner-approved work.
"""
import argparse
import ast
from contextlib import closing
from datetime import datetime, timezone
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
JOURNAL = Path('/home/hermes/.local/share/msp/signal-registry/journal.py')
NOTIFIER = Path('/home/hermes/.local/share/msp/sig002-production-live/notifier_candidate.py')
REGISTRY = Path('/home/hermes/.local/share/msp/signal-registry/registry.py')
DB = Path('/opt/mcp/data/msp/msp_signal_registry.sqlite3')


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def notifier_candidate(text):
    if 'def advertising_live_owns(' in text:
        raise ValueError('Notifier already patched; verify existing installation')
    source = (SOURCE.parents[1] / 'apps/msp_signal_notify/notify.py').read_text()
    node = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == 'advertising_live_owns')
    function = ast.get_source_segment(source, node)
    if function is None or text.count('def normalized(text: str) -> str:') != 1:
        raise ValueError('Notifier source drift')
    anchor = '            stats["recognized"] += 1\n'
    if text.count(anchor) != 1:
        raise ValueError('Notifier scan source drift')
    text = text.replace('def normalized(text: str) -> str:', function + '\n\ndef normalized(text: str) -> str:')
    text = text.replace(anchor, anchor + "            if advertising_live_owns(sig[0]):\n                stats['advertising_deferred'] = stats.get('advertising_deferred', 0) + 1\n                continue\n")
    compile(text, '<advertising-notifier-candidate>', 'exec')
    return text


def stage(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    app, deps = directory/'app', directory/'deps'
    app.mkdir(); deps.mkdir()
    for path in SOURCE.glob('*.py'):
        shutil.copy2(path, app/path.name)
    for name, path in [('registry.py', REGISTRY), ('journal-before.py', JOURNAL), ('notifier-before.py', NOTIFIER)]:
        shutil.copy2(path, deps/name)
    projection = load('advertising_stage_projection', app/'projection.py')
    (deps/'journal.py').write_text(projection.patch_source((deps/'journal-before.py').read_text()))
    (deps/'notifier.py').write_text(notifier_candidate((deps/'notifier-before.py').read_text()))
    with closing(sqlite3.connect('file:'+str(DB)+'?mode=ro', uri=True)) as source, closing(sqlite3.connect(directory/'projection-test.sqlite3')) as target:
        source.backup(target)
    old = load('advertising_stage_old_journal', deps/'journal-before.py')
    new = load('advertising_stage_new_journal', deps/'journal.py')
    with closing(sqlite3.connect(directory/'projection-test.sqlite3')) as c:
        c.row_factory = sqlite3.Row
        old.refresh(c, catalog_path=None, receipt_root=None)
        result = new.refresh(c, catalog_path=None, receipt_root=None)
        if result['changes'] != 0 or c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('Advertising projection modifies existing unrelated results')
    manifest = {'created_at': datetime.now(timezone.utc).isoformat(), 'files': {str(p.relative_to(directory)):sha(p) for base in (app,deps) for p in base.glob('*.py')}, 'preimages': {str(JOURNAL):sha(JOURNAL), str(NOTIFIER):sha(NOTIFIER), str(REGISTRY):sha(REGISTRY)}, 'existing_projection_changes':result['changes']}
    (directory/'manifest.json').write_text(json.dumps(manifest,indent=2))
    return manifest


def gate(directory):
    manifest = json.loads((directory/'manifest.json').read_text())
    for name, expected in manifest['files'].items():
        if sha(directory/name) != expected:
            raise ValueError('Staged source changed: '+name)
    script = """
import pathlib,sys,unittest,urllib.request,socket
root=pathlib.Path(sys.argv[1]).resolve();sys.path.insert(0,str(root/'app'))
def denied(*a,**kw):raise AssertionError('External network prohibited in release acceptance')
urllib.request.OpenerDirector.open=denied;socket.create_connection=denied
suite=unittest.defaultTestLoader.discover(str(root/'app'),pattern='test*.py')
result=unittest.TextTestRunner(verbosity=2).run(suite)
assert result.wasSuccessful() and not result.skipped,(result.testsRun,result.skipped)
checked=[]
for name,module in tuple(sys.modules.items()):
    if name.startswith(('advertising_', 'msp_advertising_')) and getattr(module,'__file__',None):
        path=pathlib.Path(module.__file__).resolve();assert path.is_relative_to(root),(name,str(path));checked.append(name)
assert checked
print('PINNED_STAGE_TESTS',result.testsRun,'PASS',sorted(checked))
"""
    env = dict(os.environ, ADVERTISING_REGISTRY_SOURCE=str(directory/'deps/registry.py'), ADVERTISING_JOURNAL_SOURCE=str(directory/'deps/journal-before.py'))
    result = subprocess.run([sys.executable,'-c',script,str(directory)],env=env,text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    (directory/'tests.txt').write_text(result.stdout)
    if result.returncode:
        raise RuntimeError(result.stdout)
    receipt = {'accepted_at': datetime.now(timezone.utc).isoformat(), 'manifest_sha256':sha(directory/'manifest.json'), 'tests_sha256':sha(directory/'tests.txt'), 'output':result.stdout}
    (directory/'tests-accepted.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2))
    return receipt


def install(directory, settings):
    receipt = json.loads((directory/'tests-accepted.json').read_text())
    manifest = json.loads((directory/'manifest.json').read_text())
    if receipt['manifest_sha256'] != sha(directory/'manifest.json') or receipt['tests_sha256'] != sha(directory/'tests.txt'):
        raise ValueError('Release test evidence changed')
    for name, expected in manifest['files'].items():
        if sha(directory/name) != expected:
            raise ValueError('Release candidate drift')
    for name, expected in manifest['preimages'].items():
        if sha(name) != expected:
            raise ValueError('Live preimage drift: '+name)
    release = load('advertising_staged_release',directory/'app/release.py')
    before = dict(os.environ)
    try:
        os.environ['ADVERTISING_REGISTRY_SOURCE'] = str(directory/'deps/registry.py')
        os.environ['ADVERTISING_JOURNAL_SOURCE'] = str(directory/'deps/journal-before.py')
        result = release.install(settings)
    finally:
        os.environ.clear();os.environ.update(before)
    root = release.ROOT
    for target, staged, backup in [(JOURNAL,'journal.py','journal-before.py'),(NOTIFIER,'notifier.py','notifier-before.py')]:
        if sha(target) != manifest['preimages'][str(target)]:
            raise ValueError('Live preimage drift after runtime install')
        shutil.copy2(target, root/backup)
        temp = target.with_suffix('.advertising-new')
        shutil.copy2(directory/'deps'/staged, temp)
        os.replace(temp,target)
        if sha(target) != manifest['files']['deps/'+staged]:
            raise ValueError('Installed auxiliary hash mismatch')
    result.update(auxiliary_hashes={str(JOURNAL):sha(JOURNAL),str(NOTIFIER):sha(NOTIFIER)}, stage=str(directory), activated=False)
    (root/'installation.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
    return result


if __name__ == '__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['stage','test','install']);p.add_argument('directory',type=Path);p.add_argument('--settings',type=Path);args=p.parse_args()
    if args.action=='stage': value=stage(args.directory)
    elif args.action=='test': value=gate(args.directory)
    else:
        if not args.settings:p.error('--settings required')
        value=install(args.directory,json.loads(args.settings.read_text()))
    print(json.dumps(value,ensure_ascii=False,indent=2))

"""Local, nonprivileged release gate; no Google writes or Telegram sends."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone

SOURCE = Path(__file__).resolve().parent
PROJECT = SOURCE.parents[1]
ROOT = Path('/home/hermes/.local/share/msp/new-articles')
STAGE = ROOT/'release-20261201-current-v3'
DB = Path('/opt/mcp/data/msp/msp_signal_registry.sqlite3')
LIVE_JOURNAL = Path('/home/hermes/.local/share/msp/signal-registry/journal.py')
PLUGIN = Path('/home/hermes/.hermes/plugins/msp-new-articles')
FILES = ['engine.py', 'integrations.py', 'nomenclature.py', 'gateway_plugin.py', 'test_engine.py', 'test_plugin.py', 'test_nomenclature.py', 'release.py']


def make_settings(cutoff,enabled_at):
    return {'enabled':True,'enabled_at':enabled_at,'cutoff_message_id':cutoff,'writes_require_owner_click':True,'model_calls_enabled':False,'source_type':'NEW-ARTICLES','nomenclature_enabled':True}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError('Cannot load release component')
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def stage():
    if STAGE.exists():
        raise SystemExit('Stage already exists; inspect rather than overwrite')
    STAGE.mkdir(parents=True, mode=0o700)
    (STAGE/'deps').mkdir()
    for name in FILES:
        shutil.copy2(SOURCE/name, STAGE/name)
    shutil.copy2('/home/hermes/.local/share/msp/signal-registry/registry.py', STAGE/'deps/registry.py')
    shutil.copy2(LIVE_JOURNAL, STAGE/'deps/journal-before.py')
    shutil.copy2(PROJECT/'apps/msp_signal_registry/journal.py', STAGE/'deps/journal.py')
    shutil.copy2(PROJECT/'apps/msp_signal_registry/test_journal.py', STAGE/'deps/test_journal.py')
    manifest = {'created_at': datetime.now(timezone.utc).isoformat(), 'files': {name: sha(STAGE/name) for name in FILES}, 'journal_before_sha256': sha(LIVE_JOURNAL), 'journal_candidate_sha256': sha(STAGE/'deps/journal.py'), 'registry_dependency_sha256': sha(STAGE/'deps/registry.py')}
    (STAGE/'manifest.json').write_text(json.dumps(manifest, indent=2))
    print(json.dumps({'stage': str(STAGE), 'manifest': manifest}, ensure_ascii=False))


def tests():
    env = dict(os.environ, TMPDIR='/home/hermes/.hermes/cache/scratch', NEW_ARTICLES_TEST_DEPS=str(STAGE/'deps'), NEW_ARTICLES_TEST_JOURNAL=str(STAGE/'deps/journal.py'))
    script = """
import pathlib,sys,unittest,urllib.request
root=pathlib.Path(sys.argv[1]);sys.path.insert(0,str(root))
def denied(*args,**kwargs):raise AssertionError('No external network allowed in release tests')
urllib.request.OpenerDirector.open=denied
suite=unittest.defaultTestLoader.discover(str(root),pattern='test*.py')
suite.addTests(unittest.TestLoader().discover(str(root/'deps'),pattern='test_journal.py'))
result=unittest.TextTestRunner(verbosity=2).run(suite)
for name in ['engine','integrations','nomenclature','release','msp_new_articles_engine','msp_new_articles_nomenclature','msp_new_articles_registry','new_articles_journal_candidate']:
 module=sys.modules[name];assert pathlib.Path(module.__file__).resolve().is_relative_to(root.resolve()),(name,module.__file__)
assert result.testsRun==44 and result.wasSuccessful()
print('HERMETIC_RELEASE_ACCEPTED',result.testsRun)
"""
    result = subprocess.run([sys.executable, '-c', script, str(STAGE)], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    (STAGE/'tests.txt').write_text(result.stdout)
    print(result.stdout)
    if result.returncode:
        raise SystemExit(result.returncode)
    (STAGE/'tests-accepted.json').write_text(json.dumps({'tests': 44, 'accepted': True, 'manifest_sha256': sha(STAGE/'manifest.json')}))


def install():
    manifest = json.loads((STAGE/'manifest.json').read_text())
    accepted = json.loads((STAGE/'tests-accepted.json').read_text())
    assert accepted['manifest_sha256'] == sha(STAGE/'manifest.json')
    for name, digest in manifest['files'].items():
        assert sha(STAGE/name) == digest and sha(SOURCE/name) == digest, name
    assert sha(LIVE_JOURNAL) == manifest['journal_before_sha256'], 'Live registry drift'
    assert sha(STAGE/'deps/journal.py') == manifest['journal_candidate_sha256']
    assert not PLUGIN.exists(), 'Plugin already installed; do not reinstall blindly'
    assert not (ROOT/'settings.json').exists(), 'Runtime already exists'
    backup = ROOT/'backup-before-activation'
    backup.mkdir(mode=0o700)
    shutil.copy2(LIVE_JOURNAL, backup/'journal.py')
    with sqlite3.connect('file:'+str(DB)+'?mode=ro', uri=True) as source, sqlite3.connect(backup/'registry.sqlite3') as target:
        source.backup(target)
    copy = backup/'projection-check.sqlite3'
    shutil.copy2(backup/'registry.sqlite3', copy)
    old = load('new_articles_old_journal_gate', backup/'journal.py')
    new = load('new_articles_new_journal_gate', STAGE/'deps/journal.py')
    c = sqlite3.connect(copy);c.row_factory=sqlite3.Row
    old.refresh(c)
    result = new.refresh(c)
    assert result['changes'] == 0, result
    assert c.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    c.close()
    for name in ('engine.py','integrations.py','nomenclature.py'):
        shutil.copy2(STAGE/name, ROOT/name)
    PLUGIN.mkdir(mode=0o700)
    shutil.copy2(STAGE/'gateway_plugin.py', PLUGIN/'__init__.py')
    (PLUGIN/'plugin.yaml').write_text('name: msp-new-articles\nversion: 1.1.0\ndescription: New article notices and independent owner-approved nomenclature and duplicate imports.\nauthor: Local\nkind: standalone\n')
    with sqlite3.connect('file:/home/hermes/.hermes/channel-archive/messages.sqlite3?mode=ro', uri=True) as c:
        cutoff = c.execute('SELECT COALESCE(MAX(message_id),0) FROM messages WHERE chat_id=?', ('-1003375632914',)).fetchone()[0]
    settings = make_settings(cutoff,datetime.now(timezone.utc).isoformat())
    (ROOT/'settings.json').write_text(json.dumps(settings, ensure_ascii=False, indent=2));(ROOT/'settings.json').chmod(0o600)
    temporary = LIVE_JOURNAL.with_suffix('.new-articles-stage')
    shutil.copy2(STAGE/'deps/journal.py', temporary)
    assert sha(LIVE_JOURNAL) == manifest['journal_before_sha256']
    os.replace(temporary, LIVE_JOURNAL)
    engine = load('new_articles_install_schema', ROOT/'engine.py')
    engine.Store(DB)
    with sqlite3.connect(DB) as c:
        c.execute('INSERT OR IGNORE INTO signal_types VALUES(?,?)', ('NEW-ARTICLES','Новые артикулы — внести в таблицу'))
        assert c.execute('SELECT COUNT(*) FROM new_article_cases').fetchone()[0] == 0
        assert c.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    receipt = {'installed_at': datetime.now(timezone.utc).isoformat(), 'settings': settings, 'projection_old_types_changes': result['changes'], 'backup': str(backup), 'manifest_sha256': sha(STAGE/'manifest.json'), 'plugin_sha256': sha(PLUGIN/'__init__.py'), 'journal_sha256': sha(LIVE_JOURNAL), 'runtime_hashes': {name:sha(ROOT/name) for name in ('engine.py','integrations.py','nomenclature.py')}, 'activated': False}
    (ROOT/'installation.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2))
    print(json.dumps(receipt, ensure_ascii=False))


if __name__ == '__main__':
    {'stage':stage,'test':tests,'install':install}[sys.argv[1]]()

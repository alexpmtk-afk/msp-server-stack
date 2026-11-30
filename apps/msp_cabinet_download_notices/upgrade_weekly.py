"""Owner-approved weekly extension; preserve daily receipts and source loaders."""
from datetime import datetime, timedelta
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parents[2]
APP = BASE / 'apps/msp_cabinet_download_notices'
sys.path.insert(0, str(APP))
from notifier import atomic, latest_source, completed_week_end, ready, render, signature, WEEKLY_RULE
from install import snapshot, digest

ROOT = Path('/home/hermes/.local/share/msp/cabinet-download-notices')
UNIT = Path('/home/hermes/.config/systemd/user/msp-cabinet-download-notices.service')


def main():
    if pwd.getpwuid(os.getuid()).pw_name != 'hermes':
        raise SystemExit('Run as hermes, not root')
    backup = ROOT / 'backup-before-weekly-20261130'
    if backup.exists():
        raise SystemExit('Weekly upgrade already claimed; inspect receipts, never replay')
    old = json.loads((ROOT / 'installation.json').read_text())
    for path, expected in old['sha256'].items():
        if digest(Path(path)) != expected:
            raise SystemExit('Installed hash drift; stop before changes')
    subprocess.run(['git', 'diff', '--exit-code', 'HEAD', '--', 'apps/msp_cabinet_download_notices',
                    'config/msp-data/semantics', 'systemd/user/msp-cabinet-download-notices.service'], cwd=BASE, check=True)
    tests = subprocess.run(['/usr/bin/python3', '-I', '-B', '-m', 'unittest', 'discover', '-s', str(APP),
                            '-p', 'test_*.py'], capture_output=True, text=True)
    if tests.returncode:
        print(tests.stderr, file=sys.stderr)
        raise SystemExit('Offline tests failed before stopping service')
    count = re.search(r'Ran (\d+) tests?', tests.stderr)
    if count is None:
        raise SystemExit('Test count unconfirmed')
    today = datetime.now(ZoneInfo('Europe/Moscow')).date()
    first_end = today + timedelta(days=(-today.weekday()) % 7 - 1)
    candidate = latest_source(Path('/var/lib/msp-finance-notices/outbox'), first_end.isoformat(), kind='weekly')
    initial_ready = first_end <= completed_week_end(datetime.now(ZoneInfo('Europe/Moscow'))) and candidate is not None and ready(candidate[0])
    related_before = snapshot()
    old_pid = int(subprocess.check_output(['systemctl', '--user', 'show', UNIT.name, '-p', 'MainPID', '--value'], text=True))
    with (ROOT / 'worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        policy = json.loads((ROOT / 'policy.json').read_text())
        if digest(Path(policy['transport_path'])) != policy['transport_sha256']:
            raise SystemExit('Telegram helper drift; stop before changes')
        if policy.get('first_weekly_end') is not None:
            raise SystemExit('Weekly monitoring already enabled; inspect instead of replay')
        old_history = {str(p.relative_to(ROOT)): digest(p) for p in (ROOT / 'deliveries').glob('*.json')}
        for path in old_history:
            value = json.loads((ROOT / path).read_text())
            if any(e['status'] != 'SENT' for e in value['entries']):
                raise SystemExit('Unfinished delivery; reconcile before upgrade')
        # Prove old daily signatures are preserved before replacing any code.
        for path in old_history:
            value = json.loads((ROOT / path).read_text())
            item = latest_source(Path(policy['source']), value['day'])
            if item is not None and ready(item[0]):
                if value['entries'][-1]['signature'] != signature(item[0]):
                    raise SystemExit('Daily source changed; settle it with existing code first')
        backup.mkdir(mode=0o700)
        for p in (ROOT / 'installation.json', ROOT / 'policy.json', ROOT / 'observer.json', UNIT,
                  ROOT / 'release/notifier.py', ROOT / 'release/notice_model.py'):
            shutil.copy2(p, backup / p.name)
        for name in old_history:
            target = backup / name
            target.parent.mkdir(mode=0o700, exist_ok=True)
            shutil.copy2(ROOT / name, target)
            assert digest(target) == old_history[name]
        with sqlite3.connect('file:' + str(ROOT / 'queue.sqlite3') + '?mode=ro', uri=True) as source:
            with sqlite3.connect(backup / 'queue.sqlite3') as target:
                source.backup(target)
                assert target.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        (backup / 'queue.sqlite3').chmod(0o600)
        subprocess.run(['systemctl', '--user', 'stop', UNIT.name], check=True)
        assert int(subprocess.check_output(['systemctl', '--user', 'show', UNIT.name, '-p', 'MainPID', '--value'], text=True)) == 0
        manifest = dict(old['sha256'])
        replacements = [(APP / name, ROOT / 'release' / name) for name in ('notice_model.py', 'notifier.py')]
        replacements += [(APP / 'service-observer.json', ROOT / 'observer.json'),
                         (BASE / 'systemd/user' / UNIT.name, UNIT)]
        for source, target in replacements:
            temporary = target.with_suffix(target.suffix + '.new')
            shutil.copy2(source, temporary)
            temporary.chmod(0o644 if target == UNIT else 0o600)
            temporary.replace(target)
            assert digest(source) == digest(target)
            manifest[str(target)] = digest(target)
        dynamic = {key: policy[key] for key in ('first_business_day', 'transport_path', 'transport_sha256')}
        policy = json.loads((BASE / 'config/msp-data/semantics/cabinet_daily_download_notices.json').read_text())
        policy.update(dynamic, first_weekly_end=first_end.isoformat())
        atomic(ROOT / 'policy.json', policy)
        manifest[str(ROOT / 'policy.json')] = digest(ROOT / 'policy.json')
        receipt = {**old, 'status': 'WEEKLY_INSTALLED_NOT_STARTED', 'sha256': manifest,
                   'source_git_sha': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=BASE, text=True).strip(),
                   'weekly_rule': WEEKLY_RULE, 'first_weekly_end': first_end.isoformat(),
                   'tests_passed': int(count.group(1)), 'backup': str(backup), 'old_pid': old_pid,
                   'old_daily_receipts_sha256': old_history, 'marketplace_requests_during_upgrade': 0,
                   'first_future_weekly_cycle_observed': False}
        atomic(ROOT / 'installation.json', receipt)
        subprocess.run(['systemd-analyze', '--user', 'verify', str(UNIT)], check=True)
        subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
    # Release the same lock before starting/verifying the independently locking worker.
    subprocess.run(['systemctl', '--user', 'start', UNIT.name], check=True)
    new_pid, connected = 0, {}
    for _ in range(20):
        new_pid = int(subprocess.check_output(['systemctl', '--user', 'show', UNIT.name, '-p', 'MainPID', '--value'], text=True))
        connected = json.loads((ROOT / 'ready.json').read_text())
        if new_pid > 0 and connected.get('pid') == new_pid and connected.get('weekly_enabled') is True:
            break
        time.sleep(1)
    assert new_pid > 0 and connected.get('pid') == new_pid and connected.get('weekly_enabled') is True
    assert connected['runtime_sha256'] == digest(ROOT / 'release/notifier.py')
    if initial_ready:
        assert candidate is not None
        path = ROOT / 'deliveries' / ('weekly-' + first_end.isoformat() + '.json')
        for _ in range(80):
            if path.exists():
                entry = json.loads(path.read_text())['entries'][-1]
                if entry['status'] in ('SENT', 'UNCERTAIN'):
                    break
            time.sleep(1)
        subprocess.run(['/usr/bin/python3', '-I', '-B', str(ROOT / 'release/notifier.py'), 'verify', '--kind', 'weekly'], check=True)
        entry = json.loads(path.read_text())['entries'][-1]
        assert entry['text'] == render(candidate[0]) and entry['status'] == 'SENT'
        weekly_before = path.read_bytes()
        subprocess.run(['/usr/bin/python3', '-I', '-B', str(ROOT / 'release/notifier.py'), 'once'], check=True)
        assert path.read_bytes() == weekly_before
        receipt.update(first_weekly_message_id=entry['message_id'], weekly_readback=True, weekly_repeat_suppressed=True)
    for path, expected in old_history.items():
        assert digest(ROOT / path) == expected, 'Daily receipt changed'
    assert snapshot() == related_before, 'Existing source notifier/timer changed'
    for path, expected in receipt['sha256'].items():
        assert digest(Path(path)) == expected
    receipt.update(status='WEEKLY_INSTALLED_DELIVERY_VERIFIED' if initial_ready else 'WEEKLY_ENABLED_WAITING_FOR_SOURCE',
                   daily_history_unchanged=True, existing_source_services_unchanged=True,
                   new_pid=int(subprocess.check_output(['systemctl', '--user', 'show', UNIT.name, '-p', 'MainPID', '--value'], text=True)),
                   upgraded_at_msk=datetime.now(ZoneInfo('Europe/Moscow')).isoformat())
    atomic(ROOT / 'installation.json', receipt)
    atomic(ROOT / 'weekly-upgrade-20261130.json', receipt)
    print(json.dumps({k:v for k,v in receipt.items() if k in ('status','tests_passed','weekly_rule','first_weekly_end',
                     'first_weekly_message_id','weekly_readback','daily_history_unchanged','existing_source_services_unchanged',
                     'marketplace_requests_during_upgrade','old_pid','new_pid')}, ensure_ascii=False))


if __name__ == '__main__':
    main()

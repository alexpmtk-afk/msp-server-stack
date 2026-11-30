"""New rootless subscriber installation only; never starts or changes loaders."""
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parents[2]
APP = BASE / 'apps/msp_cabinet_download_notices'
sys.path.insert(0, str(APP))
from notifier import atomic, latest_source, ready
ROOT = Path('/home/hermes/.local/share/msp/cabinet-download-notices')
UNIT = Path('/home/hermes/.config/systemd/user/msp-cabinet-download-notices.service')
RELATED = ('msp-ozon-daily.timer', 'msp-wb-daily-weekly.timer', 'msp-finance-notices.service')


def snapshot():
    return {unit: subprocess.check_output(['systemctl', 'show', unit, '-p', 'NextElapseUSecRealtime',
                                          '-p', 'ActiveState', '-p', 'InvocationID', '-p', 'ExecStart'], text=True).strip()
            for unit in RELATED}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    if pwd.getpwuid(os.getuid()).pw_name != 'hermes':
        raise SystemExit('Run as hermes, not root')
    if ROOT.exists() or UNIT.exists():
        raise SystemExit('Existing subscriber: read receipts, do not reinstall/replay')
    subprocess.run(['git', 'diff', '--exit-code', 'HEAD', '--', 'apps/msp_cabinet_download_notices',
                    'systemd/user/msp-cabinet-download-notices.service',
                    'config/msp-data/semantics/cabinet_daily_download_notices.json'], cwd=BASE, check=True)
    checks = subprocess.run(['/usr/bin/python3', '-I', '-B', '-m', 'unittest', 'discover',
                             '-s', str(APP), '-p', 'test_*.py'], capture_output=True, text=True, check=False)
    if checks.returncode:
        print(checks.stderr, file=sys.stderr)
        raise SystemExit('Offline tests failed before installation; no service or delivery created')
    match = re.search(r'Ran (\d+) tests?', checks.stderr)
    if match is None:
        raise SystemExit('Test count unavailable')
    count = int(match.group(1))
    before = snapshot()
    helper = Path('/home/hermes/.local/share/msp/sig032-approval/flow.py')
    if not helper.is_file():
        raise SystemExit('Existing Telegram helper unavailable')
    policy = json.loads((BASE / 'config/msp-data/semantics/cabinet_daily_download_notices.json').read_text())
    today = datetime.now(ZoneInfo('Europe/Moscow')).date()
    day = (today - timedelta(days=1)).isoformat()
    first_weekly_end = (today + timedelta(days=(-today.weekday()) % 7 - 1)).isoformat()
    item = latest_source(Path(policy['source']), day)
    initial_ready = item is not None and ready(item[0])
    policy.update(first_business_day=day, first_weekly_end=first_weekly_end,
                  transport_path=str(helper), transport_sha256=digest(helper))
    ROOT.mkdir(mode=0o700, parents=True)
    release = ROOT / 'release'
    release.mkdir(mode=0o700)
    hashes = {}
    for name in ('notice_model.py', 'notifier.py'):
        target = release / name
        shutil.copy2(APP / name, target)
        target.chmod(0o600)
        hashes[str(target)] = digest(target)
    atomic(ROOT / 'policy.json', policy)
    hashes[str(ROOT / 'policy.json')] = digest(ROOT / 'policy.json')
    shutil.copy2(APP / 'service-observer.json', ROOT / 'observer.json')
    (ROOT / 'observer.json').chmod(0o600)
    hashes[str(ROOT / 'observer.json')] = digest(ROOT / 'observer.json')
    UNIT.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(BASE / 'systemd/user' / UNIT.name, UNIT)
    UNIT.chmod(0o644)
    hashes[str(UNIT)] = digest(UNIT)
    subprocess.run(['systemd-analyze', '--user', 'verify', str(UNIT)], check=True)
    receipt = {'status': 'INSTALLED_NOT_ACTIVATED', 'rule_id': policy['rule_id'], 'sha256': hashes,
               'source_git_sha': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=BASE, text=True).strip(),
               'tests_passed': count, 'first_business_day': day, 'related_before': before,
               'marketplace_requests': 0, 'root_services_changed': False, 'first_future_cycle_observed': False,
               'installed_at_msk': datetime.now(ZoneInfo('Europe/Moscow')).isoformat()}
    atomic(ROOT / 'installation.json', receipt)
    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
    subprocess.run(['systemctl', '--user', 'enable', '--now', UNIT.name], check=True)
    active = subprocess.check_output(['systemctl', '--user', 'is-active', UNIT.name], text=True).strip()
    if active != 'active':
        raise SystemExit('Subscriber did not become active; inspect without replay')
    if initial_ready:
        path = ROOT / 'deliveries' / (day + '.json')
        for _ in range(80):
            if path.exists():
                entries = json.loads(path.read_text())['entries']
                if entries and entries[-1]['status'] in ('SENT', 'UNCERTAIN'):
                    break
            time.sleep(1)
        subprocess.run(['/usr/bin/python3', '-I', '-B', str(release / 'notifier.py'), 'verify'], check=True)
        original = path.read_bytes()
        # Exercise a second tick, not a second send: saved signature must suppress it.
        subprocess.run(['/usr/bin/python3', '-I', '-B', str(release / 'notifier.py'), 'once'], check=True)
        if path.read_bytes() != original:
            raise SystemExit('Unexpected delivery-ledger change on repeat')
        entry = json.loads(original)['entries'][-1]
        receipt.update(first_message_id=entry['message_id'], first_message_readback=entry['content_readback'],
                       repeat_tick_sent_nothing=True)
    after = snapshot()
    if before != after:
        raise SystemExit('Related service/timer changed; inspect before claiming success')
    for name, expected in hashes.items():
        if digest(Path(name)) != expected:
            raise SystemExit('Installed hash mismatch')
    receipt.update(status='INSTALLED_DELIVERY_VERIFIED' if initial_ready else 'INSTALLED_WAITING_FOR_SOURCE',
                   service_active=True, related_after=after, existing_loaders_and_758_unchanged=True)
    atomic(ROOT / 'installation.json', receipt)
    print(json.dumps({k:v for k,v in receipt.items() if k not in ('sha256','related_before','related_after')}, ensure_ascii=False))


if __name__ == '__main__':
    main()

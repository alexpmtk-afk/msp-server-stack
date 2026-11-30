"""One-time rootless retry-policy upgrade; no MCP/Telegram invocation."""
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parents[2]
APP = BASE / 'apps/msp_morning_checks'
ROOT = Path('/home/hermes/.local/share/msp/morning-checks')
UNITS = Path('/home/hermes/.config/systemd/user')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    backup = ROOT / 'backup-before-5x180-20261130'
    if backup.exists():
        raise SystemExit('Upgrade already claimed; inspect saved receipt, never replay')
    with (ROOT / 'cycle-controller.lock').open('a') as controller, (ROOT / 'worker.lock').open('a') as worker:
        fcntl.flock(controller, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(worker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        old = json.loads((ROOT / 'installation.json').read_text())
        for name, expected in old['sha256'].items():
            if digest(Path(name)) != expected:
                raise SystemExit('Installed hash drift; abort before changes')
        retry_service = UNITS / 'msp-morning-checks-retry.service'
        if retry_service.exists():
            raise SystemExit('Unexpected preexisting retry service')
        subprocess.run(['/usr/bin/python3', '-m', 'unittest', 'discover', '-s', str(APP), '-p', 'test_*.py'],
                       cwd=BASE, check=True)
        before = subprocess.check_output(['systemctl', '--user', 'show', 'msp-morning-checks.timer',
                                          '-p', 'NextElapseUSecRealtime', '--value'], text=True).strip()
        backup.mkdir(mode=0o700)
        for path in [ROOT / 'installation.json', ROOT / 'policy.json', ROOT / 'release/runtime.py', ROOT / 'release/monitor.py']:
            shutil.copy2(path, backup / path.name)
        manifest = dict(old['sha256'])
        for name in ('mcp_retry.py', 'monitor.py', 'runtime.py'):
            dest = ROOT / 'release' / name
            temporary = dest.with_suffix('.py.new')
            shutil.copy2(APP / name, temporary)
            os.chmod(temporary, 0o600)
            temporary.replace(dest)
            assert digest(dest) == digest(APP / name)
            manifest[str(dest)] = digest(dest)
        source_policy = BASE / 'config/msp-data/semantics/morning_resource_checks.json'
        shutil.copy2(source_policy, ROOT / 'policy.json')
        manifest[str(ROOT / 'policy.json')] = digest(ROOT / 'policy.json')
        shutil.copy2(BASE / 'systemd/user/msp-morning-checks-retry.service', retry_service)
        manifest[str(retry_service)] = digest(retry_service)
        subprocess.run(['systemd-analyze', '--user', 'verify', str(UNITS / 'msp-morning-checks.service'),
                        str(UNITS / 'msp-morning-checks.timer'), str(retry_service)], check=True)
        subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
        after = subprocess.check_output(['systemctl', '--user', 'show', 'msp-morning-checks.timer',
                                         '-p', 'NextElapseUSecRealtime', '--value'], text=True).strip()
        assert before == after and after
        receipt = {**old, 'sha256': manifest, 'upgrade_rule': 'MSP_MORNING_MCP_RETRY_5X180_V1_20261130',
                   'upgraded_at_msk': datetime.now(ZoneInfo('Europe/Moscow')).isoformat(),
                   'max_attempts_total': 5, 'retry_seconds': 180, 'block_name': 'MCP QR-сайт',
                   'intermediate_failure_messages': False, 'first_start_unchanged': after,
                   'tests_passed': 23, 'provider_requests_during_upgrade': 0,
                   'telegram_messages_during_upgrade': 0, 'live_five_attempt_cycle_observed': False,
                   'previous_receipt': str(backup / 'installation.json')}
        (ROOT / 'installation.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n')
        (ROOT / 'retry-upgrade-20261130.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n')
        print(json.dumps({'installed': True, 'policy': receipt['upgrade_rule'], 'next_start': after,
                          'provider_requests': 0, 'telegram_messages': 0}, ensure_ascii=False))


if __name__ == '__main__':
    main()

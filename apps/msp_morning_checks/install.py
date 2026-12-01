"""Rootless, new-install-only deployment of the reviewed morning MCP checker."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
from datetime import datetime
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parents[2]
APP = BASE / 'apps/msp_morning_checks'
TARGET = Path('/home/hermes/.local/share/msp/morning-checks')
UNITS = Path('/home/hermes/.config/systemd/user')
ADAPTER = Path('/home/hermes/.local/share/msp/advertising/campaign_tools.py')


def main():
    if pwd.getpwuid(os.getuid()).pw_name != 'hermes':
        raise SystemExit('Run as hermes, not root')
    if (TARGET / 'release').exists():
        raise SystemExit('Existing installation; inspect receipt, do not reinstall blindly')
    for suffix in ('service', 'timer'):
        if (UNITS / ('msp-morning-checks.' + suffix)).exists():
            raise SystemExit('Existing unit: abort without overwriting')
    if not ADAPTER.is_file():
        raise SystemExit('Install the reviewed shared campaign adapter first')
    subprocess.run(['/usr/bin/python3', '-m', 'unittest', 'discover', '-s', str(APP), '-p', 'test_*.py'],
                   cwd=BASE, check=True)
    TARGET.mkdir(mode=0o700, parents=True, exist_ok=True)
    release = TARGET / 'release'
    release.mkdir(mode=0o700)
    manifest = {}
    for name in ('monitor.py', 'runtime.py', 'mcp_retry.py', 'campaign_probe.py'):
        dest = release / name
        shutil.copy2(APP / name, dest)
        os.chmod(dest, 0o600)
        manifest[str(dest)] = hashlib.sha256(dest.read_bytes()).hexdigest()
    policy = BASE / 'config/msp-data/semantics/morning_resource_checks.json'
    shutil.copy2(policy, TARGET / 'policy.json')
    os.chmod(TARGET / 'policy.json', 0o600)
    UNITS.mkdir(parents=True, exist_ok=True)
    for suffix in ('service', 'timer'):
        name = 'msp-morning-checks.' + suffix
        dest = UNITS / name
        shutil.copy2(BASE / 'systemd/user' / name, dest)
        manifest[str(dest)] = hashlib.sha256(dest.read_bytes()).hexdigest()
    retry_service = UNITS / 'msp-morning-checks-retry.service'
    if retry_service.exists():
        raise SystemExit('Existing retry service; inspect instead of overwriting')
    shutil.copy2(BASE / 'systemd/user/msp-morning-checks-retry.service', retry_service)
    manifest[str(retry_service)] = hashlib.sha256(retry_service.read_bytes()).hexdigest()
    subprocess.run(['systemd-analyze', '--user', 'verify', str(UNITS / 'msp-morning-checks.service'),
                    str(UNITS / 'msp-morning-checks.timer')], check=True)
    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
    subprocess.run(['systemctl', '--user', 'enable', '--now', 'msp-morning-checks.timer'], check=True)
    active = subprocess.check_output(['systemctl', '--user', 'is-active', 'msp-morning-checks.timer'], text=True).strip()
    enabled = subprocess.check_output(['systemctl', '--user', 'is-enabled', 'msp-morning-checks.timer'], text=True).strip()
    next_time = subprocess.check_output(['systemctl', '--user', 'show', 'msp-morning-checks.timer',
                                        '-p', 'NextElapseUSecRealtime', '--value'], text=True).strip()
    service_started = subprocess.check_output(['systemctl', '--user', 'show', 'msp-morning-checks.service',
                                              '-p', 'ExecMainStartTimestamp', '--value'], text=True).strip()
    assert active == 'active' and enabled == 'enabled' and next_time and not service_started
    receipt = {'installed_at_msk': datetime.now(ZoneInfo('Europe/Moscow')).isoformat(),
               'rule_id': 'MSP_MORNING_MCP_CHECKS_V1_20261130', 'sha256': manifest,
               'timer_active': active, 'timer_enabled': enabled, 'next_execution': next_time,
               'activation_did_not_start_checks': True, 'other_units_modified': False,
               'llm_calls': False, 'first_calendar_execution_observed': False}
    (TARGET / 'installation.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n')
    os.chmod(TARGET / 'installation.json', 0o600)
    print(json.dumps(receipt, ensure_ascii=False))


if __name__ == '__main__':
    main()

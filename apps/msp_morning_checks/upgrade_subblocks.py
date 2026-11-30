"""One-time owner-approved subblock-report upgrade, no provider calls or messages."""
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parents[2]
APP = BASE / 'apps/msp_morning_checks'
ROOT = Path('/home/hermes/.local/share/msp/morning-checks')
RULE = 'MSP_MORNING_SUBBLOCK_REPORT_V2_20261130'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def atomic(path, value):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.upgrade-')
    try:
        with os.fdopen(fd, 'w') as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def history_hashes():
    return {str(path.relative_to(ROOT)): digest(path)
            for folder in ('runs', 'cycles') for path in sorted((ROOT / folder).glob('*.json'))}


def timer_state():
    return subprocess.check_output(['systemctl', '--user', 'show', 'msp-morning-checks.timer',
                                    '-p', 'ActiveState', '-p', 'NextElapseUSecRealtime'], text=True).strip()


def main():
    backup = ROOT / 'backup-before-subblocks-v2-20261130'
    if backup.exists():
        raise SystemExit('Upgrade already claimed; inspect receipts, do not replay')
    with (ROOT / 'cycle-controller.lock').open('a') as controller, (ROOT / 'worker.lock').open('a') as worker:
        fcntl.flock(controller, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(worker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        old = json.loads((ROOT / 'installation.json').read_text())
        for name, expected in old['sha256'].items():
            if digest(Path(name)) != expected:
                raise SystemExit('Installed hash drift; abort before changes')
        for path in (ROOT / 'cycles').glob('*.json'):
            if json.loads(path.read_text())['phase'] not in ('DONE_SUCCESS', 'DONE_FAILED'):
                raise SystemExit('Pending/unknown cycle; stop before upgrade')
        test = subprocess.run(['/usr/bin/python3', '-m', 'unittest', 'discover', '-s', str(APP), '-p', 'test_*.py'],
                              cwd=BASE, capture_output=True, text=True, check=True)
        match = re.search(r'Ran (\d+) tests?', test.stderr)
        if match is None:
            raise SystemExit('Test count unavailable')
        count = int(match.group(1))
        source_sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=BASE, text=True).strip()
        subprocess.run(['git', 'diff', '--exit-code', 'HEAD', '--', 'apps/msp_morning_checks',
                        'config/msp-data/semantics/morning_resource_checks.json'], cwd=BASE, check=True)
        before_timer, before_history = timer_state(), history_hashes()
        backup.mkdir(mode=0o700)
        for path in (ROOT / 'installation.json', ROOT / 'verification.json', ROOT / 'policy.json'):
            shutil.copy2(path, backup / path.name)
        for name in ('monitor.py', 'runtime.py', 'mcp_retry.py'):
            shutil.copy2(ROOT / 'release' / name, backup / name)
        manifest = dict(old['sha256'])
        replacements = [(APP / name, ROOT / 'release' / name)
                        for name in ('monitor.py', 'runtime.py', 'mcp_retry.py')]
        replacements.append((BASE / 'config/msp-data/semantics/morning_resource_checks.json', ROOT / 'policy.json'))
        for source, target in replacements:
            temporary = target.with_suffix(target.suffix + '.new')
            shutil.copy2(source, temporary)
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
            assert digest(target) == digest(source)
            manifest[str(target)] = digest(target)
        sample = '/home/hermes/workspace/msp-morning-subblocks-preview-20261130/result.json'
        verify = ('import sys,json;sys.path.insert(0,' + repr(str(ROOT / 'release')) + ');'
                  'import runtime, mcp_retry;'
                  'r=json.load(open(' + repr(sample) + '));'
                  'assert r["delivery"]["status"]=="SENT";'
                  'assert r["delivery"]["message_id"]==1226;'
                  'assert runtime.report_text(r)==r["delivery"]["text"];'
                  'assert "\\n".join(runtime.report_pages(runtime.report_text(r)))==r["delivery"]["text"];'
                  'assert mcp_retry.MAX_ATTEMPTS==5 and mcp_retry.RETRY_SECONDS==180')
        subprocess.run(['/usr/bin/python3', '-c', verify], check=True)
        assert before_timer == timer_state() and before_history == history_hashes()
        receipt = {**old, 'sha256': manifest, 'report_rule': RULE, 'source_git_sha': source_sha,
                   'report_upgraded_at_msk': datetime.now(ZoneInfo('Europe/Moscow')).isoformat(),
                   'tests_passed': count, 'accepted_sample_message_id': 1226,
                   'installed_render_equals_accepted_sample': True,
                   'provider_requests_during_upgrade': 0, 'telegram_messages_during_upgrade': 0,
                   'timer_unchanged': True, 'history_unchanged': True,
                   'history_sha256': before_history, 'backup': str(backup)}
        atomic(ROOT / 'installation.json', receipt)
        atomic(ROOT / 'subblocks-upgrade-20261130.json', receipt)
        verification = json.loads((ROOT / 'verification.json').read_text())
        verification.pop('failure_report_lines', None)
        verification.update(tests_passed=count, report_rule=RULE, list_every_current_section=True,
                            installed_render_equals_accepted_sample=True, accepted_sample_message_id=1226,
                            runtime_source_hashes_match=True, source_git_sha=source_sha)
        atomic(ROOT / 'verification.json', verification)
        print(json.dumps({'installed': True, 'rule': RULE, 'tests_passed': count,
                          'accepted_sample_equal': True, 'next_timer': before_timer,
                          'history_unchanged': True, 'new_messages': 0, 'provider_calls': 0}, ensure_ascii=False))


if __name__ == '__main__':
    main()

"""Install the new user-owned table checker only. Never starts the worker or Telegram."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from zoneinfo import ZoneInfo

SOURCE = Path(__file__).resolve().parent
ROOT = Path('/home/hermes/.local/share/msp/table-checks')
UNITS = Path('/home/hermes/.config/systemd/user')
FILES = ('checks.py', 'runtime.py', 'monthly_report.py', 'period_value.py',
         'column_presence.py', 'economy_reports.py', 'dispatch.py', 'registry.json', 'integrations.json')
UNIT_NAMES = ('msp-table-checks.timer', 'msp-table-checks.service', 'msp-table-checks-worker.service')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    os.umask(0o077)
    if os.getuid() != 1001 or ROOT.exists() or any((UNITS / name).exists() for name in UNIT_NAMES):
        raise RuntimeError('Expected fresh Hermes-owned installation; inspect existing state first')
    pins = json.loads((SOURCE / 'integrations.json').read_text())
    for entry in pins.values():
        assert sha(Path(entry['path'])) == entry['sha256']
    before = {str(path): sha(path) for directory in (UNITS, Path('/etc/systemd/system'))
              for path in directory.glob('*.timer') if path.is_file() and
              path.name != 'msp-reviews-complaints.timer'}
    stage = Path(tempfile.mkdtemp(prefix='.table-checks-', dir=ROOT.parent))
    (stage / 'release').mkdir(mode=0o700)
    (stage / 'tmp').mkdir(mode=0o700)
    expected = {}
    for name in FILES:
        src = SOURCE / name
        dst = stage / 'release' / name
        shutil.copyfile(src, dst)
        os.chmod(dst, 0o600)
        assert sha(src) == sha(dst)
        expected[str(ROOT / 'release' / name)] = sha(src)
    os.rename(stage, ROOT)
    for name in UNIT_NAMES:
        src, dst = SOURCE / 'systemd' / name, UNITS / name
        shutil.copyfile(src, dst)
        os.chmod(dst, 0o644)
        assert sha(src) == sha(dst)
        expected[str(dst)] = sha(src)
    subprocess.run(['systemd-analyze', '--user', 'verify', *[str(UNITS / n) for n in UNIT_NAMES]], check=True)
    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
    subprocess.run(['systemctl', '--user', 'enable', '--now', 'msp-table-checks.timer'], check=True)
    assert subprocess.check_output(['systemctl', '--user', 'is-active', 'msp-table-checks.timer'], text=True).strip() == 'active'
    assert subprocess.check_output(['systemctl', '--user', 'is-enabled', 'msp-table-checks.timer'], text=True).strip() == 'enabled'
    for path, digest in before.items():
        assert sha(Path(path)) == digest, path
    receipt = {'status': 'INSTALLED_AWAITING_LIVE_CHECK', 'observed_at': datetime.now(ZoneInfo('Europe/Moscow')).isoformat(),
               'sha256': expected, 'other_timers_unchanged': True, 'worker_started': False,
               'telegram_sends': 0, 'next': subprocess.check_output(['systemctl', '--user', 'show',
               'msp-table-checks.timer', '--value', '-p', 'NextElapseUSecRealtime'], text=True).strip()}
    # Use the installed module's durable atomic writer; no network at import.
    import importlib.util
    spec = importlib.util.spec_from_file_location('_installed_table_checks', ROOT / 'release' / 'runtime.py')
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)
    runtime.atomic(ROOT / 'installation.json', receipt)
    print(json.dumps(receipt, ensure_ascii=False))


if __name__ == '__main__':
    main()

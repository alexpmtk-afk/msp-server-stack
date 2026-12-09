"""Admit one table-check job per Moscow day via the existing task supervisor."""
from datetime import datetime
import json
from pathlib import Path
import subprocess
from zoneinfo import ZoneInfo

RELEASE = '/home/hermes/.local/share/msp/table-checks/release'


def main():
    now = datetime.now(ZoneInfo('Europe/Moscow'))
    if now.strftime('%H:%M') < '08:30':
        print('{"status":"BEFORE_WINDOW"}')
        return 0
    day = now.date().isoformat()
    root = Path(RELEASE).parent
    if (root / 'deliveries' / (day + '.json')).exists():
        return subprocess.run(['/usr/bin/python3', '-I', '-B', RELEASE + '/runtime.py', 'verify'],
                              check=False).returncode
    return subprocess.run([
        '/usr/bin/python3', '/home/hermes/workspace/task-visibility/run.py',
        'msp-table-checks-' + day, '--title', 'Кабинет МП: Проверка таблиц',
        '--origin-name', 'Кабинет МП', '--summary', 'Наличие цен и минимальных цен по кабинетам',
        '--stage', 'Чтение таблиц, сохранение метрик, уведомление только о проблемах',
        '--cwd', RELEASE, '--verify-command',
        json.dumps(['/usr/bin/python3', '-I', '-B', RELEASE + '/runtime.py', 'verify']),
        '--', '/usr/bin/systemctl', '--user', 'start', '--wait', 'msp-table-checks-worker.service',
    ], check=False).returncode


if __name__ == '__main__':
    raise SystemExit(main())

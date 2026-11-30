"""Five durable read-only attempts, >=180s after completion; no intermediate notices."""
from datetime import datetime, date
import fcntl
import json
import math
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

MAX_ATTEMPTS = 5
RETRY_SECONDS = 180
MSK = ZoneInfo('Europe/Moscow')
RETRY_UNIT = 'msp-morning-checks-retry'


def problem_reason(result):
    meanings = {'AUTH_401': 'HTTP 401 — авторизация отклонена.',
                'ACCESS_403': 'HTTP 403 — доступ запрещён.',
                'RATE_LIMIT_429': 'HTTP 429 — ограничение частоты запросов.',
                'SERVER_5XX': 'HTTP 5xx — ошибка MCP-сервера.',
                'TIMEOUT': 'Таймаут — сервер не ответил вовремя.',
                'TRANSPORT_UNAVAILABLE': 'Сбой соединения с MCP-сервером.',
                'LOCAL_CREDENTIAL_SETUP': 'Локальная ошибка настройки доступа MCP.',
                'LOCAL_OR_PROTOCOL_ERROR': 'Сбой MCP-протокола или локального клиента.',
                'TOOL_NOT_VISIBLE': 'Метод недоступен текущему MCP-доступу.',
                'METHOD_ERROR': 'MCP-метод вернул ошибку.',
                'INVALID_RESPONSE': 'Некорректный ответ MCP-метода.',
                'NOT_CHECKED': 'Проверка MCP-метода не выполнена.'}
    status = result['connection']['status']
    if status != 'OK':
        if re.fullmatch(r'HTTP_\d{3}', status):
            return 'HTTP ' + status[5:] + ' — ошибка ответа MCP-сервера.'
        return meanings.get(status, 'Подключение к MCP не подтверждено.')
    if result.get('catalog_status') != 'FRESH_DOCUMENTATION':
        return 'Не удалось подтвердить актуальный каталог MCP.'
    if not result.get('sections'):
        return 'Не получен состав подразделов MCP.'
    for row in result['sections']:
        if row['status'] not in ('READ_OK', 'VISIBLE_ONLY'):
            return row['title'][:100] + ': ' + meanings.get(row['status'], 'Проверка метода завершилась ошибкой.')
    return None


def format_report(result):
    # Actual final check completion, never the intended schedule or send time.
    stamp = datetime.fromisoformat(result['finished_at_msk']).astimezone(MSK)
    reason = problem_reason(result) or 'Связь и контрольные чтения доступны.'
    return 'MCP QR-сайт\n' + stamp.strftime('%d.%m.%Y, %H:%M:%S МСК') + '\n' + reason


def timer_text(due):
    stamp = datetime.fromtimestamp(due, MSK)
    return ('[Unit]\nDescription=Retry pending MCP QRsite morning check\n\n[Timer]\n'
            'OnCalendar=' + stamp.strftime('%Y-%m-%d %H:%M:%S') + ' Europe/Moscow\n'
            'AccuracySec=1s\nRandomizedDelaySec=0\nPersistent=true\n'
            'Unit=' + RETRY_UNIT + '.service\n\n[Install]\nWantedBy=timers.target\n')


def arm_retry(rt, due):
    unit_path = Path('/home/hermes/.config/systemd/user') / (RETRY_UNIT + '.timer')
    text = timer_text(due)
    # Write only our one retry timer, never alter the daily 06:30 timer.
    temporary = unit_path.with_suffix('.timer.new')
    with temporary.open('w') as f:
        import os
        os.fchmod(f.fileno(), 0o600)
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    temporary.replace(unit_path)
    for args in (['daemon-reload'], ['enable', RETRY_UNIT + '.timer'], ['restart', RETRY_UNIT + '.timer']):
        rt.subprocess.run(['systemctl', '--user', *args], check=True, capture_output=True, timeout=15)
    readback = rt.subprocess.check_output(['systemctl', '--user', 'show', RETRY_UNIT + '.timer',
                                          '-p', 'NextElapseUSecRealtime', '--value'], text=True, timeout=15).strip()
    expected = datetime.fromtimestamp(due, MSK).strftime('%Y-%m-%d %H:%M:%S')
    if expected not in readback:
        raise RuntimeError('Retry timer readback does not match due time')
    return readback


def stop_retry(rt):
    rt.subprocess.run(['systemctl', '--user', 'disable', '--now', RETRY_UNIT + '.timer'],
                      capture_output=True, check=False, timeout=15)


def dispatch(rt, *, retry_only=False):
    stamp = rt.now()
    if not retry_only and (stamp.hour, stamp.minute) < (6, 30):
        raise RuntimeError('Not yet 06:30 Moscow')
    rt.ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (rt.ROOT / 'cycle-controller.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        if retry_only:
            candidates = []
            for path in sorted((rt.ROOT / 'cycles').glob('*.json')):
                state = json.loads(path.read_text())
                if state['phase'] == 'WAITING' and state['attempt'] < MAX_ATTEMPTS and state['next_at'] <= stamp.timestamp():
                    candidates.append((path, state))
            if not candidates:
                return 0
            path, state = candidates[0]
        else:
            day = stamp.date().isoformat()
            path = rt.ROOT / 'cycles' / (day + '.json')
            if path.exists():
                state = json.loads(path.read_text())
                if state['phase'] != 'WAITING' or state['next_at'] > stamp.timestamp():
                    return 0
            else:
                # Preserve completed/unknown legacy one-attempt days; never replay them.
                if (rt.ROOT / 'runs' / ('daily-' + day + '.json')).exists():
                    return 0
                state = {'cycle_day': day, 'attempt': 0, 'phase': 'NEW', 'attempts': []}
        if state['attempt'] >= MAX_ATTEMPTS:
            return 0
        day = date.fromisoformat(state['cycle_day']).isoformat()
        attempt = state['attempt'] + 1
        key = 'daily-' + day + '-a' + str(attempt)
        state.update(attempt=attempt, phase='DISPATCHING', run_key=key)
        rt.atomic(path, state)  # Claim before launcher/network; no reset on restart.
        script = str(Path(rt.__file__).resolve())
        verifier = [sys.executable, script, 'verify', '--run-key', key]
        args = [sys.executable, '/home/hermes/workspace/task-visibility/run.py',
                'msp-morning-' + key, '--title', 'MCP QR-сайт',
                '--origin-name', 'Кабинет МП · утренние проверки',
                '--summary', 'Проверить MCP QR-сайт', '--stage', 'Попытка ' + str(attempt) + '/5',
                '--cwd', str(Path(script).parent), '--verify-command', json.dumps(verifier), '--',
                sys.executable, script, 'cycle', '--cycle-day', day, '--attempt', str(attempt)]
        try:
            rc = rt.subprocess.run(args, check=False, timeout=25).returncode
        except Exception:
            state['phase'] = 'DISPATCH_UNCERTAIN'
            rt.atomic(path, state)
            raise
        state['phase'] = 'QUEUED' if rc == 0 else 'DISPATCH_UNCERTAIN'
        rt.atomic(path, state)
        return rc


def execute_cycle(rt, cycle_day, attempt, *, arm=None, stop=None):
    day = date.fromisoformat(cycle_day).isoformat()
    path = rt.ROOT / 'cycles' / (day + '.json')
    with (rt.ROOT / 'cycle-controller.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.loads(path.read_text())
        if state['phase'] != 'QUEUED' or state['attempt'] != attempt:
            return state
        if not 1 <= attempt <= MAX_ATTEMPTS:
            raise ValueError('Attempt outside authorized limit')
        state['phase'] = 'RUNNING'
        rt.atomic(path, state)
        key = state['run_key']
        result = rt.run(key, notify=False)
        if result.get('status') != 'CHECKED':
            state['phase'] = 'INTERRUPTED'
            rt.atomic(path, state)
            raise RuntimeError('Prior check outcome not confirmed; no replay')
        reason = problem_reason(result)
        state['attempts'].append({'attempt': attempt, 'run_key': key,
                                  'finished_at_msk': result['finished_at_msk'], 'reason': reason})
        state['last_check_at_msk'] = result['finished_at_msk']
        if reason is not None and attempt < MAX_ATTEMPTS:
            due = math.ceil(datetime.fromisoformat(result['finished_at_msk']).timestamp() + RETRY_SECONDS)
            state.update(phase='WAITING', next_at=due)
            rt.atomic(path, state)
            (arm or (lambda value: arm_retry(rt, value)))(due)
        else:
            state.update(phase='REPORTING', next_at=None)
            rt.atomic(path, state)
            # Only success OR the fifth failure reaches Telegram. No intermediate sends.
            result = rt.send_once(rt.ROOT / 'runs' / (key + '.json'), result)
            state.update(phase='DONE_FAILED' if reason is not None else 'DONE_SUCCESS',
                         delivery=result.get('delivery', {}))
            rt.atomic(path, state)
            (stop or (lambda: stop_retry(rt)))()
        return state

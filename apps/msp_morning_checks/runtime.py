"""Daily deterministic MCP checker, durable receipts, one scoped Telegram report."""
import argparse
from datetime import datetime
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

from monitor import READ_TOOLS, RULE, check_block, documented_sections, error_status, section_catalog

MSK = ZoneInfo('Europe/Moscow')
ROOT = Path(os.environ.get('MSP_MORNING_ROOT', '/home/hermes/.local/share/msp/morning-checks'))
HOME = Path('/home/hermes/.hermes')
CHAT = '-1002485321031'
THREAD = 1214


def now():
    return datetime.now(MSK)


def atomic(path, value):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.write-')
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w') as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError('Local client unavailable')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ReadOnlyMCP:
    def initialize(self):
        module = load_module('_morning_qrsite', HOME / 'plugins/qrsite/client.py')
        self.client = module.Client()
        return self.client.initialize()

    def tools(self):
        return self.client.tools()

    def read(self, name, arguments):
        if name not in READ_TOOLS:
            raise ValueError('Mutation or unreviewed method forbidden')
        # A fixed reviewed read allowlist, never Client.call/update or vendor API.
        return self.client.rpc('tools/call', {'name': name, 'arguments': arguments})


def collect_catalog():
    try:
        r = subprocess.run(['/home/hermes/.local/bin/hermes-qrsite-web', 'mcp-docs'],
                           capture_output=True, text=True, timeout=100, check=False)
        d = json.loads(r.stdout)
        if r.returncode or not d.get('success') or not d.get('text_complete'):
            raise ValueError('Documentation incomplete')
        titles = documented_sections(d['text'])
        return titles, 'FRESH_DOCUMENTATION'
    except Exception:
        return section_catalog(), 'LAST_KNOWN_DOCUMENTATION; current completeness unconfirmed'


def probe_identity_valid():
    # Exact authoritative SKU/cabinet mapping; never infer an internal article.
    try:
        c = sqlite3.connect('file:/opt/mcp/data/msp/msp_data.sqlite3?mode=ro', uri=True)
        with c:
            rows = c.execute('SELECT DISTINCT internal_article FROM product_listing '
                             'WHERE marketplace=? AND store=? AND marketplace_sku=?',
                             ('wb', 'novok', '2003687287')).fetchall()
        c.close()
        return rows == [('DON.0270',)]
    except Exception:
        return False


def report_text(result):
    rows = result['sections']
    ok = sum(x['status'] == 'READ_OK' for x in rows)
    conn = result['connection']['status']
    lines = ['Утренняя проверка — ' + result['day'], 'Блок 1. MCP «Маркетплейсы»',
             'Проверка: ' + result['started_at_msk']]
    meanings = {'AUTH_401': 'HTTP 401: сервер ответил, но авторизация MCP отклонена.',
                'ACCESS_403': 'HTTP 403: доступ запрещён; это не доказательство неверного токена.',
                'TRANSPORT_UNAVAILABLE': 'Связь не установлена; причина DNS/TLS/сеть/таймаут не уточнена клиентом.',
                'RATE_LIMIT_429': 'HTTP 429: ограничение частоты запросов.',
                'SERVER_5XX': 'Ошибка сервера HTTP 5xx.'}
    if conn != 'OK':
        lines.append('⚠️ ' + str(meanings.get(conn, 'Подключение не проверено: ' + conn)))
        lines.append('Подразделов в каталоге: ' + str(len(rows)) + '. Не проверены из-за общего отказа подключения.')
        if conn == 'AUTH_401':
            lines.append('Нужно проверить действительность и включение MCP-доступа на QRsite; секреты в чат не присылать.')
    else:
        lines.append('Чтение подтверждено: ' + str(ok) + ' из ' + str(len(rows)) + ' подразделов.')
        labels = {'READ_OK': 'чтение работает', 'VISIBLE_ONLY': 'виден; выполнение без реальной записи не проверяется',
                  'TOOL_NOT_VISIBLE': 'метод не виден этому доступу', 'METHOD_ERROR': 'метод вернул ошибку',
                  'NOT_CHECKED': 'не проверено', 'INVALID_RESPONSE': 'ответ не подтверждает работу'}
        for row in rows:
            detail = labels.get(row['status'], meanings.get(row['status'], row['status']))
            if row['status'] == 'NOT_CHECKED':
                detail += ' (' + row.get('reason', 'unknown') + ')'
            lines.append(('✅ ' if row['status'] == 'READ_OK' else '⚠️ ') + row['title'] + ': ' + detail)
    if result['catalog_status'] != 'FRESH_DOCUMENTATION':
        lines.append('⚠️ Состав разделов — последний известный; актуальный каталог не подтверждён.')
    lines.append('Только MCP и сохранённые данные/предпросмотры. Прямое соединение с кабинетами WB/Ozon этим не проверено. Рабочие данные не изменялись.')
    return '\n'.join(lines)


def send_once(receipt_path, result, *, send=None, readback=None):
    state = result.get('delivery', {}).get('status')
    if state in ('SENT', 'SENDING', 'ACCEPTED', 'UNCERTAIN'):
        return result
    text = report_text(result)
    result['delivery'] = {'status': 'SENDING', 'chat_id': CHAT, 'thread_id': THREAD, 'text': text}
    atomic(receipt_path, result)  # Write-ahead; failure prevents network.
    try:
        if send is None:
            r = subprocess.run(['/home/hermes/.local/bin/hermes', 'send', '--to',
                                'telegram:' + CHAT + ':' + str(THREAD), '--json', text],
                               capture_output=True, text=True, timeout=80, check=False)
            response = json.loads(r.stdout)
            if r.returncode:
                raise RuntimeError('Delivery unconfirmed')
        else:
            response = send(text)
        if not response.get('success') or str(response.get('chat_id')) != CHAT:
            raise RuntimeError('Delivery identity mismatch')
        mid = int(response['message_id'])
        result['delivery'].update(status='ACCEPTED', message_id=mid)
        atomic(receipt_path, result)
        if readback is None:
            helper = load_module('_morning_telegram_helper', '/home/hermes/.local/share/msp/sig032-approval/flow.py')
            try:
                message = helper.api('editMessageText', {'chat_id': CHAT, 'message_id': mid, 'text': text})
                confirmed = (message.get('message_id') == mid and str(message.get('chat', {}).get('id')) == CHAT
                             and message.get('message_thread_id') == THREAD and message.get('text') == text)
            except RuntimeError as exc:
                confirmed = 'message is not modified' in str(exc).lower()
        else:
            confirmed = readback(mid, text)
        result['delivery']['status'] = 'SENT' if confirmed else 'UNCERTAIN'
        result['delivery']['content_readback'] = bool(confirmed)
    except Exception:
        result['delivery']['status'] = 'UNCERTAIN'
    atomic(receipt_path, result)
    return result


def run(run_key, *, notify=False, reader=None, catalog=None):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', run_key):
        raise ValueError('Invalid run key')
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = ROOT / 'runs' / (run_key + '.json')
    with (ROOT / 'worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if path.exists():
            previous = json.loads(path.read_text())
            # A restart is not permission to repeat provider reads or a Telegram send.
            return previous
        started = now()
        atomic(path, {'status': 'STARTED', 'run_key': run_key, 'day': started.date().isoformat()})
        titles, catalog_status = collect_catalog() if catalog is None else (catalog, 'FRESH_DOCUMENTATION')
        actual_reader = IdentityGatedReader() if reader is None else reader
        result = check_block(actual_reader, titles, started.date().isoformat())
        # IdentityGatedReader checks exact article-based probes before network.
        result.update(status='CHECKED', run_key=run_key, started_at_msk=started.strftime('%d.%m.%Y %H:%M:%S МСК'),
                      finished_at_msk=now().isoformat(), catalog_status=catalog_status,
                      total_sections=len(titles), delivery={'status': 'NOT_REQUESTED'},
                      preview_parameters='synthetic read-only audit inputs; not actual prices/dimensions or recommendations')
        atomic(path, result)
        if notify:
            result = send_once(path, result)
        return result


class IdentityGatedReader(ReadOnlyMCP):
    def read(self, name, arguments):
        if name in ('stock_1c_history', 'marketplaces_prices_preview', 'marketplaces_dimensions_preview'):
            if not probe_identity_valid():
                raise RuntimeError('Probe identity not confirmed')
        return super().read(name, arguments)


def verify(run_key):
    d = json.loads((ROOT / 'runs' / (run_key + '.json')).read_text())
    assert d['status'] == 'CHECKED' and d['rule_id'] == RULE
    assert len(d['sections']) == d['total_sections'] > 0
    assert len({r['title'] for r in d['sections']}) == len(d['sections'])
    if d['delivery']['status'] != 'NOT_REQUESTED':
        assert d['delivery']['status'] == 'SENT' and d['delivery']['content_readback']
        assert d['delivery']['chat_id'] == CHAT and d['delivery']['thread_id'] == THREAD
    return True


def schedule():
    stamp = now()
    if (stamp.hour, stamp.minute) < (6, 30):
        raise RuntimeError('Not yet 06:30 Moscow')
    key = 'daily-' + stamp.date().isoformat()
    # Existing per-day receipt is authoritative; no replay on timer/launcher restart.
    if (ROOT / 'runs' / (key + '.json')).exists():
        return 0
    script = str(Path(__file__).resolve())
    verifier = [sys.executable, script, 'verify', '--run-key', key]
    args = [sys.executable, '/home/hermes/workspace/task-visibility/run.py',
            'msp-morning-' + key, '--title', 'Утренние проверки MCP',
            '--origin-name', 'Кабинет МП · утренние проверки',
            '--summary', 'Проверить подразделы Маркетплейсы и доставить результат',
            '--stage', 'Чтение MCP без изменений данных', '--cwd', str(Path(script).parent),
            '--verify-command', json.dumps(verifier), '--', sys.executable, script,
            'run', '--run-key', key, '--notify']
    return subprocess.run(args, check=False).returncode


def timeout_handler(signum, frame):
    raise TimeoutError('Check time budget')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('run', 'verify', 'schedule'))
    parser.add_argument('--run-key')
    parser.add_argument('--notify', action='store_true')
    args = parser.parse_args()
    if args.action == 'schedule':
        return schedule()
    if not args.run_key:
        parser.error('--run-key required')
    if args.action == 'verify':
        verify(args.run_key)
        print('Result verified; health may be negative; inspect connection/sections separately.')
        return 0
    signal.signal(signal.SIGALRM, timeout_handler)
    signal.alarm(720)
    result = run(args.run_key, notify=args.notify, reader=IdentityGatedReader())
    print(json.dumps({'run_key': result['run_key'], 'status': result['status'],
                      'connection': result.get('connection'), 'delivery': result.get('delivery', {}).get('status')}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

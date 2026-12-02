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
from mcp_retry import dispatch, execute_cycle, format_report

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
    def campaign_probe_arguments(self, day):
        from campaign_probe import CampaignProbe
        adapter = load_module('_morning_campaign_tools', '/home/hermes/.local/share/msp/advertising/campaign_tools.py')
        self.campaign_day = day
        self.campaign_probe = CampaignProbe(ROOT / 'advertising-probes', call=adapter.status_campaign)
        return self.campaign_probe.arguments(day)

    def initialize(self):
        module = load_module('_morning_qrsite', HOME / 'plugins/qrsite/client.py')
        self.client = module.Client()
        return self.client.initialize()

    def tools(self):
        return self.client.tools()

    def read(self, name, arguments):
        if name not in READ_TOOLS:
            raise ValueError('Mutation or unreviewed method forbidden')
        if name == 'wb_campaign_status':
            return self.campaign_probe.read(self.campaign_day, arguments)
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
    return format_report(result)


def report_pages(text, limit=3900):
    pages, current = [], []
    for line in text.split('\n'):
        if len(line) > limit:
            raise ValueError('One report line exceeds safe Telegram size; do not truncate')
        if current and len('\n'.join(current + [line])) > limit:
            pages.append('\n'.join(current))
            current = []
        current.append(line)
    if current:
        pages.append('\n'.join(current))
    return pages


def send_once(receipt_path, result, *, send=None, readback=None):
    state = result.get('delivery', {}).get('status')
    if state in ('SENT', 'SENDING', 'ACCEPTED', 'UNCERTAIN'):
        return result
    text = report_text(result)
    parts = report_pages(text)
    result['delivery'] = {'status': 'SENDING', 'chat_id': CHAT, 'thread_id': THREAD,
                          'text': text, 'pages': []}
    atomic(receipt_path, result)  # Write-ahead; failure prevents network.
    try:
        for part in parts:
            page = {'status': 'SENDING', 'text': part}
            result['delivery']['pages'].append(page)
            result['delivery']['status'] = 'SENDING'
            atomic(receipt_path, result)
            if send is None:
                r = subprocess.run(['/home/hermes/.local/bin/hermes', 'send', '--to',
                                    'telegram:' + CHAT + ':' + str(THREAD), '--json', part],
                                   capture_output=True, text=True, timeout=80, check=False)
                response = json.loads(r.stdout)
                if r.returncode:
                    raise RuntimeError('Delivery unconfirmed')
            else:
                response = send(part)
            if not response.get('success') or str(response.get('chat_id')) != CHAT:
                raise RuntimeError('Delivery identity mismatch')
            mid = int(response['message_id'])
            page.update(status='ACCEPTED', message_id=mid)
            result['delivery'].setdefault('message_id', mid)
            result['delivery']['status'] = 'ACCEPTED'
            atomic(receipt_path, result)
            if readback is None:
                helper = load_module('_morning_telegram_helper', '/home/hermes/.local/share/msp/sig032-approval/flow.py')
                try:
                    message = helper.api('editMessageText', {'chat_id': CHAT, 'message_id': mid, 'text': part})
                    confirmed = (message.get('message_id') == mid and str(message.get('chat', {}).get('id')) == CHAT
                                 and message.get('message_thread_id') == THREAD and message.get('text') == part)
                except RuntimeError as exc:
                    confirmed = 'message is not modified' in str(exc).lower()
            else:
                confirmed = readback(mid, part)
            page.update(status='SENT' if confirmed else 'UNCERTAIN', content_readback=bool(confirmed))
            atomic(receipt_path, result)
            if not confirmed:
                raise RuntimeError('Page readback unconfirmed; stop without replay')
        result['delivery'].update(status='SENT', content_readback=True)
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


def schedule(*, retry_only=False):
    return dispatch(sys.modules[__name__], retry_only=retry_only)


def timeout_handler(signum, frame):
    raise TimeoutError('Check time budget')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('run', 'verify', 'schedule', 'cycle'))
    parser.add_argument('--run-key')
    parser.add_argument('--notify', action='store_true')
    parser.add_argument('--retry-only', action='store_true')
    parser.add_argument('--cycle-day')
    parser.add_argument('--attempt', type=int)
    args = parser.parse_args()
    if args.action == 'schedule':
        return schedule(retry_only=args.retry_only)
    if args.action == 'cycle':
        if not args.cycle_day or args.attempt is None:
            parser.error('--cycle-day and --attempt required')
        signal.signal(signal.SIGALRM, timeout_handler)
        signal.alarm(720)
        state = execute_cycle(sys.modules[__name__], args.cycle_day, args.attempt)
        print(json.dumps({'phase': state['phase'], 'attempt': state['attempt']}))
        return 0
    if args.notify:
        parser.error('Use the durable five-attempt cycle for reports, not a single probe')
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

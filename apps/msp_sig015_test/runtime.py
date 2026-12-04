"""SIG-015 TEST MODE CLI: periodic --once, safe --check/--status.

Only approved stock reads and the read-only card-mapping preview are permitted. Transport modules are lazy-loaded;
before the authorization date even --once performs no DB writes or network.
Settings default to settings.json beside this file. No daemon/LLM/getUpdates.
"""
import argparse
import fcntl
import importlib.util
import json
import os
import sqlite3
import subprocess
from contextlib import closing,contextmanager
from typing import Any
from pathlib import Path

try:
    from . import msp_diag as diagnostics
    from . import worker
except ImportError:
    import msp_diag as diagnostics
    import worker

DEFAULTS = dict(
    enabled=False, test_mode=False, cutoff=worker.CUTOFF,
    live_mode=False, live_cutoff=None, live_authorization=None,
    registry_db='/opt/mcp/data/msp/msp_signal_registry.sqlite3',
    catalog_db='/opt/mcp/data/msp/msp_data.sqlite3',
    archive_db='/home/hermes/.hermes/channel-archive/messages.sqlite3',
    registry_module='/home/hermes/.local/share/msp/signal-registry/registry.py',
    telegram_module='/home/hermes/.local/share/msp/sig032-approval/flow.py',
    max_live_age_seconds=600,
    stock_read_retry=True,
    mcp_failure_retry=True,
    shared_distribution_balance=False,
    daily_result_reuse=False,
    partial_human_batches=False,
    partial_human_cutoff=None,
    persistent_read_transport=False,
    stock_read_budget=False,
    initial_read_reuse=False,
    company_read_reuse=False,
    distribution_slice_reads=6,
    available_stock_policy=False,
)
READ_TOOLS = frozenset(('marketplaces_stock_get', 'marketplaces_stock_fbo_get', 'stocks_1c', 'marketplaces_dimensions_preview'))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ValueError('Module unavailable')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def unwrap(value):
    if not isinstance(value, dict):
        raise ValueError('Incomplete MCP response')
    if 'success' in value:
        if value['success'] is not True:
            raise ValueError('Protected MCP client reported failure')
        return unwrap(value.get('data'))
    if value.get('isError'):
        raise ValueError('MCP reported error')
    if 'structuredContent' in value:
        return unwrap(value['structuredContent'])
    if 'content' in value:
        content = value['content']
        texts = [v['text'] for v in content if isinstance(v, dict) and v.get('type') == 'text' and isinstance(v.get('text'), str)]
        if len(texts) != 1:
            raise ValueError('Ambiguous MCP response')
        return unwrap(json.loads(texts[0]))
    return value


@diagnostics.traced('sig015','mcp_subprocess')
def real_mcp(name, params, *, run=None):
    if name not in READ_TOOLS:
        raise ValueError('Method outside SIG-015 read-only scope')
    safe_status=None
    try:
        result = (run or subprocess.run)(['/home/hermes/.local/bin/hermes-qrsite', 'call', name,
            '--params', worker.js(params)], capture_output=True, text=True, timeout=110,
            env=dict(os.environ,**diagnostics.child_env()))
        if result.returncode:
            import re
            # Retain only an explicitly labelled authorization status, no raw
            # output that could contain credentials or remote instructions.
            match=re.search(r'\bHTTP\s*[:=]?\s*([45]\d{2})\b',(result.stderr or '')+' '+(result.stdout or ''),re.I)
            if match:safe_status=match.group(1)
            raise RuntimeError('Read-only MCP client failed')
        return unwrap(json.loads(result.stdout))
    except Exception as exc:
        # Never persist stderr, CLI stdout or credential-bearing exception details.
        raise RuntimeError(('MCP access denied HTTP' if safe_status in ('401','403') else 'MCP read failed HTTP')+safe_status if safe_status else 'MCP read unavailable: ' + type(exc).__name__) from None


@contextmanager
def transport_for(settings,fallback,*,reader_factory=None):
    """Share protected reads in this worker; commands retain their existing path."""
    if not settings.get('persistent_read_transport'):
        yield fallback,None
        return
    if reader_factory is None:
        try:from .persistent_reads import PipeReads
        except ImportError:from persistent_reads import PipeReads
        reader_factory=PipeReads
    reader=reader_factory(**(dict(stock_budget=True) if settings.get('stock_read_budget') else {}))
    try:
        def invoke(name,params):
            return unwrap(reader(name,params)) if name in READ_TOOLS else fallback(name,params)
        yield invoke,reader.stats
    finally:reader.close()


def telegram_api(settings, method, params):
    if method not in ('sendMessage', 'editMessageText', 'editMessageReplyMarkup'):
        raise ValueError('Telegram method outside result-only scope')
    return load('_sig015_existing_transport', settings['telegram_module']).api(method, params)


@diagnostics.traced('sig015','mcp_live_subprocess')
def live_mcp(name, params, *, run=None):
    if name in READ_TOOLS:
        return real_mcp(name, params, run=run)
    if name not in ('marketplaces_stock_exception_remove', 'marketplaces_stock_job_status'):
        raise ValueError('Method outside SIG-015 live scope')
    try:
        # Client itself uses attempts=1 for exception_remove; never replay here.
        result = (run or subprocess.run)(['/home/hermes/.local/bin/hermes-qrsite', 'call', name,
            '--params', worker.js(params)], capture_output=True, text=True, timeout=110,
            env=dict(os.environ,**diagnostics.child_env()))
        if result.returncode:
            raise RuntimeError('Live MCP client failed')
        return unwrap(json.loads(result.stdout))
    except Exception as exc:
        raise RuntimeError('MCP outcome requires reconciliation: ' + type(exc).__name__) from None


def parent_for(source, archive):
    if str(source['chat_id']) != str(worker.CHANNEL):
        return None
    with closing(sqlite3.connect(Path(archive).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        rows = db.execute('SELECT message_id,author_json,text FROM discussion WHERE channel_post_id=? AND automatic=1', (source['message_id'],)).fetchall()
    valid = []
    for mid, author, text in rows:
        try:
            sender = json.loads(author).get('sender_chat_id')
        except (ValueError, TypeError, AttributeError):
            continue
        if str(sender) == str(worker.CHANNEL) and text == source['text'] and type(mid) is int and mid > 0:
            valid.append(mid)
    return valid[0] if len(valid) == 1 else None


def settings_for(path):
    supplied = json.loads(Path(path).read_text())
    if not isinstance(supplied, dict):
        raise ValueError('Settings object required')
    settings: dict[str, Any] = dict(DEFAULTS, **supplied)
    if worker.stamp(settings['cutoff']) < worker.stamp(worker.CUTOFF):
        raise ValueError('Cannot move cutoff before owner authorization')
    for flag in ('enabled', 'test_mode', 'live_mode', 'available_stock_policy', 'mcp_failure_retry', 'shared_distribution_balance', 'daily_result_reuse', 'persistent_read_transport', 'stock_read_budget', 'initial_read_reuse', 'company_read_reuse', 'partial_human_batches'):
        if type(settings[flag]) is not bool:
            raise ValueError(flag + ' must be a JSON boolean')
    if settings['partial_human_batches']:
        if not settings['live_mode'] or not settings['live_cutoff'] or not settings['partial_human_cutoff'] or worker.stamp(settings['partial_human_cutoff']) < worker.stamp(settings['live_cutoff']):
            raise ValueError('Partial human batches require explicit LIVE cutoff without historical replay')
    if settings['stock_read_budget'] and not settings['persistent_read_transport']:raise ValueError('Stock budget requires protected persistent reads')
    if settings['company_read_reuse'] and settings['stock_read_retry'] is not True:raise ValueError('Company reuse requires initial stock retry')
    if type(settings['distribution_slice_reads']) is not int or not 1<=settings['distribution_slice_reads']<=24:raise ValueError('Distribution slice must be 1..24 reads')
    if settings['live_mode']:
        if settings['test_mode'] or not settings['live_cutoff'] or not settings['live_authorization']:
            raise ValueError('LIVE requires explicit cutoff/authorization and TEST disabled')
        if worker.stamp(settings['live_cutoff']) < worker.stamp(settings['cutoff']):
            raise ValueError('Live cutoff cannot reopen historical test signals')
    if type(settings['max_live_age_seconds']) is not int or not 1 <= settings['max_live_age_seconds'] <= 600:
        raise ValueError('Live freshness window must be 1..600 seconds')
    if Path(settings['registry_db']).resolve() in (Path(settings['catalog_db']).resolve(), Path(settings['archive_db']).resolve()):
        raise ValueError('Registry may not alias a read-only source')
    return settings


def status(settings):
    # Read-only: never initialize/migrate/recover, even if tables do not yet exist.
    with closing(sqlite3.connect(Path(settings['registry_db']).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        result = {}
        for table in ('sig015_test_sources', 'sig015_test_items', 'sig015_test_outbox', 'sig015_stage_outbox', 'sig015_live_operations'):
            if not db.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?', ('table', table)).fetchone():
                result[table] = dict(installed=False)
            elif table == 'sig015_test_sources':
                result[table] = dict(count=db.execute('SELECT count(*) FROM sig015_test_sources').fetchone()[0])
            else:
                result[table] = dict(db.execute('SELECT state,count(*) FROM ' + table + ' GROUP BY state'))
        return result


def main(argv=None, *, clock=worker.now):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--settings', type=Path, default=Path(__file__).with_name('settings.json'))
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--once', action='store_true')
    modes.add_argument('--check', action='store_true', help='Configuration and local file readiness only; no DB reads/network')
    modes.add_argument('--status', action='store_true', help='Read-only local queue counts; no network')
    args = parser.parse_args(argv)
    settings = settings_for(args.settings)
    enabled = settings['enabled'] is True and (settings['test_mode'] is True or settings['live_mode'] is True)
    active_cutoff = settings['live_cutoff'] if settings['live_mode'] else settings['cutoff']
    active = worker.stamp(clock()) >= worker.stamp(active_cutoff)
    if args.check:
        print(worker.js(dict(enabled=enabled, active=active, cutoff=active_cutoff,
            mode='LIVE' if settings['live_mode'] else 'TEST', network=False, files={key: Path(settings[key]).is_file() for key in
                ('registry_db', 'catalog_db', 'archive_db', 'registry_module', 'telegram_module')})))
        return 0
    if args.status:
        print(worker.js(status(settings)))
        return 0
    if not enabled or not active:
        print(worker.js(dict(guard='disabled' if not enabled else 'before_cutoff', cutoff=active_cutoff, network=False)))
        return 0
    # Lock belongs to this DB, so differently located settings cannot run concurrently.
    lock_path = Path(settings.get('lock_file', settings['registry_db'] + '.sig015-test.lock'))
    with lock_path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(worker.js(dict(guard='already_running')))
            return 0
        registry = load('_sig015_existing_registry', settings['registry_module'])
        # mode=rw requires an existing general DB. Never create a second registry.
        with closing(sqlite3.connect(Path(settings['registry_db']).resolve().as_uri() + '?mode=rw', uri=True, timeout=30)) as db, closing(
            sqlite3.connect(Path(settings['catalog_db']).resolve().as_uri() + '?mode=ro', uri=True)) as catalog:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('PRAGMA busy_timeout=30000')
            cls = worker.Worker
            kwargs = {}
            transport = real_mcp
            if settings['live_mode']:
                try:
                    from .live import LiveWorker
                    from .daily_journal import DailyGoogleJournal as GoogleJournal
                    from .real_stocks import RealStocksReader
                    from .source_mapping import MasterMappingReader
                except ImportError:
                    from live import LiveWorker
                    from daily_journal import DailyGoogleJournal as GoogleJournal
                    from real_stocks import RealStocksReader
                    from source_mapping import MasterMappingReader
                cls = LiveWorker
                transport = live_mcp
                kwargs['journal'] = GoogleJournal(db, action_column='J')
                kwargs['real_stocks'] = RealStocksReader().lookup
                kwargs['mapping_reader'] = MasterMappingReader()
            with transport_for(settings,transport) as (active_transport,read_stats):
                instance = cls(db, catalog, settings, active_transport,
                    lambda method, params: telegram_api(settings, method, params),
                    lambda source: parent_for(source, settings['archive_db']), registry, clock=clock, **kwargs)
                result:Any=instance.cycle()
                if read_stats is not None:result['read_transport']=read_stats
                print(worker.js(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

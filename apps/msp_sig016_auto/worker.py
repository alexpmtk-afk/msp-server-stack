"""Deterministic SIG-016 execution; all external effects injected."""
import re
import json
import hashlib
import math
import os
import sqlite3
import uuid
from pathlib import Path
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from typing import Any, Callable

import importlib.util
try:
    from . import msp_diag as diagnostics
except ImportError:
    import msp_diag as diagnostics

# Also works when executed as a standalone installed file or via spec_from_file_location.
_retry_spec = importlib.util.spec_from_file_location('_sig016_retry', Path(__file__).with_name('retry.py'))
assert _retry_spec is not None and _retry_spec.loader is not None
_retry = importlib.util.module_from_spec(_retry_spec)
_retry_spec.loader.exec_module(_retry)
BLOCKS, TERMINAL, timestamp = _retry.BLOCKS, _retry.TERMINAL, _retry.timestamp
MCPTechnicalError, unwrap = _retry.MCPTechnicalError, _retry.unwrap



# Offline candidate: shared idle helper is installed separately, fail-open if absent.
class _MspFastGate:
    reason = 'helper_unavailable'
    def due(self): return True
    def completed(self): pass
    def failed(self): pass

def _msp_idle_gate(component, **paths):
    try:
        import importlib.util as _idle_import
        _spec = _idle_import.spec_from_file_location('_msp_idle_polling_v1', '/home/hermes/.local/share/msp/polling/msp_idle_polling.py')
        _module = _idle_import.module_from_spec(_spec)
        _spec.loader.exec_module(_module)
        return _module.make_gate(component, **paths)
    except Exception:
        return _MspFastGate()

class Worker(_retry.RetryMixin):
    def __init__(self, db, catalog, settings, mcp, send, readback, record_action, receipts, *, comments=None, clock=None):
        self.db, self.catalog, self.settings = db, catalog, settings
        self.mcp: Callable[..., dict] = mcp
        self.send, self.readback, self.record_action = send, readback, record_action
        self.receipts = Path(receipts)
        self.comments = comments
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.retry_policy = settings.get('retry_policy') or {}
        self.recovery_enabled = self.retry_policy.get('recovery_rule') == 'SIG016_RECOVERY_10X60_V1_20261210'
        self.authorization_probe = real_authorization_probe
        if self.retry_policy.get('enabled') is True:
            if (self.retry_policy.get('max_attempts') != 10 or
                    type(self.retry_policy.get('pause_seconds')) is not int or
                    self.retry_policy['pause_seconds'] < (60 if self.recovery_enabled else 300)):
                raise ValueError('Retry policy requires 10 attempts and the approved minimum pause')
            if self.recovery_enabled and self.retry_policy.get('quiet') is not True:
                raise ValueError('Recovery requires quiet intermediate rounds')
            timestamp(self.retry_policy['activation_at'])
        self.audit_receipts: Path | None = None
        self.db.row_factory = self.catalog.row_factory = sqlite3.Row
        self.db.execute('PRAGMA busy_timeout=5000')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS sig016_auto_jobs(
          key TEXT PRIMARY KEY,signal_id INTEGER NOT NULL,market TEXT NOT NULL,store TEXT NOT NULL,
          article TEXT NOT NULL,scope TEXT NOT NULL,state TEXT NOT NULL,payload TEXT NOT NULL,
          UNIQUE(signal_id,market,store,article));
        CREATE INDEX IF NOT EXISTS sig016_auto_scope ON sig016_auto_jobs(scope,state);
        CREATE TABLE IF NOT EXISTS sig016_auto_outbox(
          signal_id INTEGER PRIMARY KEY,state TEXT NOT NULL,text TEXT NOT NULL,message_id INTEGER);
        ''')

    @diagnostics.traced('sig016','receipt_save')
    def receipt(self, key, phase, payload):
        self.receipts.mkdir(parents=True, exist_ok=True)
        path = self.receipts / (key + '-' + phase + '-' + uuid.uuid4().hex + '.json')
        with path.open('x', encoding='utf-8') as handle:
            json.dump(payload, handle, ensure_ascii=False, default=str)
            handle.flush()
            os.fsync(handle.fileno())
        fd = os.open(self.receipts, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return str(path)

    @diagnostics.traced('sig016','registry_save')
    def save(self, job, state, detail=''):
        job['state'] = state
        job['detail'] = detail
        evidence = self.receipt(job['key'], state, job)
        status = {'confirmed': 'updated', 'already_equal': 'already_equal',
                  'failed': 'failed', 'unsupported': 'failed', 'held': 'unknown',
                  'uncertain': 'unknown','retry_exhausted':'unknown'}.get(state, 'pending')
        fields = {k: job.get(v) for k,v in [('sku','sku'),('product_name','name'),
                  ('stock_before','before'),('stock_after','after'),('external_job_id','job_id'),
                  ('warehouse_id','warehouse_id'),('verification_at','verified_at')] if job.get(v) is not None}
        self.db.execute('UPDATE sig016_auto_jobs SET state=?,payload=? WHERE key=?',
                        (state,json.dumps(job,ensure_ascii=False),job['key']))
        self.record_action(self.db,job['signal_id'],job['key'],job['article'],job['market'],
                           job['store'],status,detail or state,evidence,structured=fields)
        self.db.commit()

    def export_audit(self, job):
        if self.audit_receipts is None:
            return
        root = Path(self.audit_receipts)
        root.mkdir(parents=True,exist_ok=True)
        proof = {'local_operation_key':job['key'], 'arguments':{
            'marketplace':'ozon','blockid':BLOCKS[job['store']],
            'offer_id':job.get('offer',job['article']),'warehouse_id':job['warehouse_id'],
            'request_key':'sig016-'+job['key']},
            'verification':{'marketplaces_stock_job_status':job['job_status'],
                            'marketplaces_stock_get':job['after_read']},
            'before_read':job['before_read']}
        path = root / ('auto-'+job['key']+'.json')
        data = json.dumps(proof,ensure_ascii=False,sort_keys=True)
        if path.exists():
            if path.read_text() != data:
                raise ValueError('Audit receipt conflict')
            return
        with path.open('x') as handle:
            handle.write(data); handle.flush(); os.fsync(handle.fileno())
        fd=os.open(root,os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)

    def rpc(self, tool, params):
        return unwrap(self.mcp('marketplaces_stock_' + tool, params))

    @diagnostics.traced('sig016','card_identity')
    def target(self, value, job, warehouse=False):
        if (value.get('marketplace') != 'ozon' or value.get('blockid') != BLOCKS[job['store']]
            or str(value.get('offer_id','')).casefold() != job['article'].casefold()):
            raise ValueError('Live target mismatch')
        if warehouse and value.get('warehouse_id') != job['warehouse_id']:
            raise ValueError('Job warehouse mismatch')

    @diagnostics.traced('sig016','stock_and_exclusion_check')
    def live(self, value, job):
        self.target(value['target'],job)
        stock = value['live_stock']
        if value.get('live_error') is not None or 'live_error' not in value:
            raise ValueError('Live stock error')
        ZoneInfo(value['timezone'])  # Explicit API timezone is part of the evidence.
        verified = timestamp(value['live_checked_at'],value['timezone']).isoformat()
        if (type(stock.get('stock')) is not int or stock['stock'] < 0
            or str(stock.get('sku')) != job['sku']
            or stock.get('warehouse_id') != job['warehouse_id']):
            raise ValueError('Live stock identity mismatch')
        cards = value['cards']
        if len(cards) != 1 or str(cards[0].get('offer_id','')).casefold() != job['article'].casefold():
            raise ValueError('Ambiguous live card')
        card = cards[0]
        if card.get('blockid_id') != BLOCKS[job['store']] or card.get('id') not in value['target'].get('card_ids',[value['target'].get('product_id')]):
            raise ValueError('Card identity mismatch')
        flags = all(card.get(k) == v for k,v in [('exept_stock',1),('exept_const',1),('exept_temp',0),('auto_del',0)])
        return stock['stock'],flags,verified

    def process(self, job):
        try:
            if job['state'] == 'submitting':
                self.save(job,'uncertain','Restart during mutation; never replay')
                return
            params = dict(marketplace='ozon',blockid=BLOCKS[job['store']],offer_id=job.get('offer',job['article']),refresh=True)
            if job['state'] in ('new','read_before'):
                rows = [dict(r) for r in self.catalog.execute("SELECT * FROM product_listing WHERE marketplace IN ('oz','ozon') AND store=?",(job['store'],))
                        if str(r['internal_article']).casefold() == job['article'].casefold()]
                if len(rows) != 1 or not rows[0]['marketplace_sku'] or not rows[0]['product_name']:
                    raise ValueError('Exact unique catalog mapping required')
                job.update(sku=str(rows[0]['marketplace_sku']),name=rows[0]['product_name'],offer=rows[0]['internal_article'])
                params['offer_id'] = job['offer']
                first = self.rpc('get',params)
                self.target(first['target'],job)
                warehouses = [w for w in first['warehouses'] if w.get('general') == 1 and w.get('warehouse_type') == 'fbs']
                if len(warehouses) != 1 or type(warehouses[0]['warehouse_id']) is not int:
                    raise ValueError('Unique general FBS warehouse required')
                job['warehouse_id'] = warehouses[0]['warehouse_id']
                params['warehouse_id'] = job['warehouse_id']
                before = self.rpc('get',params)
                quantity,flags,verified = self.live(before,job)
                job.update(before=quantity,before_read=before)
                self.save(job,'read_before')
                if quantity == 0 and flags:
                    job.update(after=0,after_read=before,verified_at=verified)
                    self.save(job,'already_equal','Live zero and permanent exclusion independently verified')
                    return
                # Claim scope under an immediate transaction, then durable receipt, then network.
                self.db.execute('BEGIN IMMEDIATE')
                held = self.db.execute("SELECT key FROM sig016_auto_jobs WHERE scope=? AND key<>? AND state IN ('submitting','uncertain','accepted','verifying','retry_wait','retry_exhausted')",(job['scope'],job['key'])).fetchone()
                if held:
                    self.db.rollback()
                    self.save(job,'held','Previous same scope mutation not resolved')
                    return
                self.db.execute("UPDATE sig016_auto_jobs SET state='submitting',payload=? WHERE key=? AND state='read_before'",(json.dumps(job),job['key']))
                self.db.commit()
                job['state'] = 'submitting'
                self.save(job,'submitting','Atomic mutation claim; no retries')
                mutation = {k:v for k,v in params.items() if k != 'refresh'}
                mutation.update(comment='SIG-016 FBO sale; permanent FBS zero; source '+str(job['signal_id']),request_key='sig016-'+job['key'])
                try:
                    result = self.rpc('fbs_zero',mutation)
                    self.receipt(job['key'],'mutation_response',result)
                    uuid.UUID(result['job_id'])
                    job['job_id'] = result['job_id']
                    self.save(job,'accepted','Accepted; waiting for independent confirmation')
                except Exception:
                    self.save(job,'uncertain','Mutation outcome unknown; never retry')
                    return
            if job['state'] in ('accepted','verifying'):
                status = self.rpc('job_status',dict(job_id=job['job_id'],refresh=True))
                self.receipt(job['key'],'status',status)
                if status.get('job_id') != job['job_id']:
                    raise ValueError('Job identity mismatch')
                if status.get('status') in ('failed','error','cancelled'):
                    self.save(job,'failed','External job failed')
                    return
                if status.get('status') not in ('accepted','pending','running','processing','queued','confirmed'):
                    self.save(job,'uncertain','External job outcome unknown; no mutation retry')
                    return
                if status.get('status') != 'confirmed':
                    self.save(job,'accepted','External job pending; no premature final notification')
                    return
                self.target(status['target'],job,True)
                details = status.get('result',{})
                if details.get('stock_confirmed') is not True or details.get('currently_matches') is not True:
                    raise ValueError('Job confirmation flags false')
                self.save(job,'verifying','Job confirmed; independent read pending')
                params['warehouse_id'] = job['warehouse_id']
                after = self.rpc('get',params)
                quantity,flags,verified = self.live(after,job)
                prior = job['before_read']
                if timestamp(verified) < timestamp(prior['live_checked_at'],prior['timezone']):
                    raise ValueError('After read predates before read')
                if quantity != 0 or not flags:
                    raise ValueError('Independent after read or exclusion not confirmed')
                job.update(after=0,after_read=after,job_status=status,verified_at=verified)
                self.export_audit(job)
                self.save(job,'confirmed','Independent live zero and permanent exclusion confirmed')
        except Exception as exc:
            job['read_errors'] = job.get('read_errors',0) + 1
            # Read-only failures may retry, bounded durably across process restarts.
            if job['state'] == 'submitting':
                state = 'uncertain'
            elif job['read_errors'] < int(self.settings.get('max_read_attempts',3)):
                state = 'accepted' if job.get('job_id') else 'new'
            else:
                state = 'uncertain' if job.get('job_id') else 'failed'
            self.save(job,state,'Read/validation failed: '+type(exc).__name__)

    def cycle(self):
        # Single executor for this shared database, also across processes.
        # An OS lock has no expiring lease and is released automatically on crash.
        import fcntl
        self.receipts.mkdir(parents=True,exist_ok=True)
        with (self.receipts / '.poll.lock').open('a') as lock:
            try:
                fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            try:
                self._cycle()
            finally:
                fcntl.flock(lock,fcntl.LOCK_UN)

    def _cycle(self):
        if self.settings.get('enabled') is not True:
            return
        if not self.settings.get('owner_authorization') or self.settings.get('allowed_marketplaces') != ['ozon']:
            raise ValueError('Explicit owner authorization and ozon allowlist required')
        cutoff = timestamp(self.settings.get('cutoff','2026-11-16T21:00:00Z'))
        # No prior executor can still be sending while the OS cycle lock is held.
        self.db.execute("UPDATE sig016_auto_outbox SET state='uncertain' WHERE state='sending'")
        self.db.commit()
        if self.comments is not None:
            self.comments.recover()
        for signal in self.db.execute("SELECT * FROM signals WHERE type='SIG-016' ORDER BY received_at,id").fetchall():
            if timestamp(signal['received_at']) < cutoff:
                continue
            if self.retry_historical_locked(signal):
                continue  # Activation never reopens historical owner/comment cases.
            try:
                items = parse_items(signal['text'])
            except ValueError:
                items = [('unknown','unknown','unparsed-source')]
            if self.retry_eligible(signal):
                self.retry_cycle(signal,items)
                continue
            for market,store,article in items:
                scope = json.dumps([market,store,article.casefold()],ensure_ascii=False)
                key = hashlib.sha256((str(signal['id'])+scope).encode()).hexdigest()[:40]
                job = dict(key=key,signal_id=signal['id'],market=market,store=store,article=article,scope=scope,state='new')
                self.db.execute('INSERT OR IGNORE INTO sig016_auto_jobs VALUES(?,?,?,?,?,?,?,?)',(key,signal['id'],market,store,article,scope,'new',json.dumps(job)))
                self.db.commit()
                row = self.db.execute('SELECT * FROM sig016_auto_jobs WHERE key=?',(key,)).fetchone()
                job = json.loads(row['payload']); job['state'] = row['state']
                if job['state'] in TERMINAL:
                    if job['state'] == 'confirmed':
                        self.export_audit(job)
                    continue
                if market != 'ozon' or store not in BLOCKS:
                    self.save(job,'unsupported','Unsupported marketplace/store; no mutation')
                else:
                    self.process(job)
            rows = self.db.execute('SELECT * FROM sig016_auto_jobs WHERE signal_id=? ORDER BY market,store,article',(signal['id'],)).fetchall()
            if rows and all(r['state'] in TERMINAL for r in rows):
                self.deliver(signal,rows)
                if self.comments is not None:
                    self.comments.deliver(signal)

    def report_fbo_rows(self, rows):
        """Informational readonly enrichment, never reruns an FBS operation."""
        enriched=[]
        for row in rows:
            job=json.loads(row['payload'])
            if 'fbo_report' not in job:
                report: dict[str,Any]=dict(quantity=0,assumed_zero=True,read_at=self.now().isoformat(),live=False)
                try:
                    if job['market']!='ozon':raise ValueError('FBO report unsupported for this route')
                    anchor=job.get('after_read') or job.get('before_read')
                    if not anchor or str(anchor.get('live_stock',{}).get('sku'))!=job.get('sku'):
                        raise ValueError('Exact SKU anchor unavailable')
                    target=anchor['target'];self.target(target,job)
                    pid=target.get('product_id')
                    if type(pid) is not int or pid<=0:raise ValueError('Exact product_id unavailable')
                    params=dict(marketplace='ozon',blockid=BLOCKS[job['store']],offer_id=target['offer_id'],product_id=pid)
                    report['arguments']=params
                    raw=self.retry_rpc('fbo_get',params,job);report['raw']=raw
                    returned=raw['target']
                    if any(returned.get(k)!=target.get(k) for k in ('marketplace','blockid','offer_id','product_id')):
                        raise ValueError('FBO exact target mismatch')
                    q=raw.get('fbo_stock')
                    if type(q) not in (int,float) or not math.isfinite(q) or q<0:
                        raise ValueError('FBO quantity unavailable')
                    report.update(quantity=q,assumed_zero=False,source=raw.get('source'))
                except _retry.MCPAuthorizationError as exc:
                    job['authorization_denied']=exc.exhausted
                    report['error']='QRsite HTTP '+str(exc.code)
                except Exception as exc:
                    report['error']=str(exc)
                job['fbo_report']=report
                self.save(job,row['state'],job.get('detail',''))
            updated=dict(row);updated['payload']=json.dumps(job,ensure_ascii=False);enriched.append(updated)
        return enriched

    @staticmethod
    def fbo_report_text(job):
        report=job.get('fbo_report',{})
        if report.get('assumed_zero',True):
            return 'Остаток FBO: 0 шт. — принято по правилу, источник не подтвердил количество.'
        return f"Остаток FBO: {report['quantity']:g} шт."

    @diagnostics.traced('sig016','result_delivery')
    def deliver(self, signal, rows, *, text=None):
        if text is None and any(json.loads(row['payload']).get('authorization_denied') for row in rows):
            # Explicit owner exception: header + one reason, no SKU/FBO enrichment.
            text=_retry.AUTHORIZATION_MESSAGE
        if text is None and not self.db.execute('SELECT 1 FROM sig016_auto_outbox WHERE signal_id=?',(signal['id'],)).fetchone():
            rows=self.report_fbo_rows(rows)
            if any(json.loads(row['payload']).get('authorization_denied') for row in rows):text=_retry.AUTHORIZATION_MESSAGE
        lines = ['Сигнал: Нужно обнулить FBS для распродажи FBO.']
        complete = all(row['state'] in ('confirmed','already_equal') for row in rows)
        lines.append('Обнулены остатки FBS:' if complete else 'Результат обработки FBS — есть неподтверждённые позиции:')
        group = None
        for row in rows:
            j = json.loads(row['payload'])
            current = (str(j['market']),str(j['store']))
            if current != group:
                if group is None or current[0] != group[0]:
                    lines.extend(['',{'ozon':'Ozon','wb':'Wildberries'}.get(current[0],current[0])])
                lines.append({'laser':'Лазер-мастер','ultra':'ИП Дмитриева (ULTRA)','novok':'ИП Новокшенов'}.get(current[1],current[1]))
                group = current
            prefix = f"• {j.get('sku','SKU неизвестен')} ({j['article']}) — {j.get('name','название неизвестно')}: "
            if row['state'] in ('confirmed','already_equal'):
                lines.append(prefix+f"было {j['before']}, стало 0 шт."+(' Уже совпадает; постоянное исключение проверено.' if row['state']=='already_equal' else ''))
            else:
                lines.append(prefix+'обнуление не подтверждено. '+j.get('detail',row['state']))
            lines.append('  '+self.fbo_report_text(j))
        lines.append('Исходный сигнал: '+signal['source_url'])
        text = '\n'.join(lines) if text is None else text
        self.db.execute('INSERT OR IGNORE INTO sig016_auto_outbox VALUES(?,?,?,NULL)',(signal['id'],'pending',text))
        self.db.commit()
        # An existing outbox is immutable; recovery must use its exact bytes.
        text = self.db.execute('SELECT text FROM sig016_auto_outbox WHERE signal_id=?',(signal['id'],)).fetchone()['text']
        self.db.execute('BEGIN IMMEDIATE')
        changed = self.db.execute("UPDATE sig016_auto_outbox SET state='sending' WHERE signal_id=? AND state='pending'",(signal['id'],)).rowcount
        self.db.commit()
        if not changed:
            return
        try:
            if len(text)>3900:
                raise ValueError('Report too long; no truncation allowed')
            self.receipt('signal-'+str(signal['id']),'sending',dict(text=text))
            mid = self.send(text)
            if type(mid) is not int or mid <= 0:
                raise ValueError('Missing message id')
            self.receipt('signal-'+str(signal['id']),'sent_response',dict(message_id=mid,text=text))
            self.db.execute('UPDATE sig016_auto_outbox SET message_id=? WHERE signal_id=?',(mid,signal['id']))
            self.db.commit()
            if self.readback(mid,text) is not True:
                raise ValueError('Delivery not verified')
            self.db.execute("UPDATE sig016_auto_outbox SET state='sent' WHERE signal_id=?",(signal['id'],))
            self.db.commit()
        except Exception:
            self.db.execute("UPDATE sig016_auto_outbox SET state='uncertain' WHERE signal_id=?",(signal['id'],))
            self.db.commit()


def parse_items(text):
    items = []
    for line in text.splitlines():
        line = line.strip()
        if not re.search(r'(?<!\w)(?:oz|wb)_', line):
            continue
        for token in re.split(r',\s+|\s+',line):
            match = re.fullmatch(r'(oz|wb)_([a-z]+)_([^\s_,]+)', token)
            if not match:
                raise ValueError('Malformed source token')
            market, store, article = match.groups()
            item = ('ozon' if market == 'oz' else 'wb', store, article)
            if item not in items:
                items.append(item)
    if not items:
        raise ValueError('No strict source positions')
    return items


@diagnostics.traced('sig016','authorization_initialize')
def real_authorization_probe():
    import subprocess
    result=subprocess.run(['/home/hermes/.local/bin/hermes-qrsite','initialize'],capture_output=True,text=True,timeout=110,
        env=dict(os.environ,**diagnostics.child_env()))
    try:return json.loads(result.stdout)
    except (ValueError,TypeError):raise RuntimeError('Authorization check response unavailable') from None


@diagnostics.traced('sig016','mcp_subprocess')
def real_mcp(name, params, *, run=None, preserve_errors=False):
    import subprocess
    if name not in {'marketplaces_stock_get','marketplaces_stock_fbo_get','marketplaces_stock_fbs_zero','marketplaces_stock_job_status'}:
        raise ValueError('Tool outside SIG-016 scope')
    command = ['/usr/bin/python3',str(Path(__file__).with_name('qrsite_client.py'))] if preserve_errors else ['/home/hermes/.local/bin/hermes-qrsite']
    try:
        result = (run or subprocess.run)(command+['call',name,
                    '--params',json.dumps(params,ensure_ascii=False)],capture_output=True,text=True,timeout=110,
                    env=dict(os.environ,**diagnostics.child_env()))
    except subprocess.TimeoutExpired:
        raise MCPTechnicalError('Таймаут MCP QRsite; исход операции требует сверки') from None
    except TimeoutError:
        raise MCPTechnicalError('Таймаут MCP QRsite; исход операции требует сверки') from None
    try:
        value = json.loads(result.stdout)
    except (ValueError,TypeError):
        if result.returncode:
            raise RuntimeError('QRsite operation outcome unconfirmed; details suppressed') from None
        raise MCPTechnicalError('Некорректный технический ответ MCP QRsite') from None
    if result.returncode:
        # This is the exact CLI {success:false,error:SafeError} contract, not
        # arbitrary stderr matching. Unknown command failures remain unknown.
        if isinstance(value,dict) and value.get('success') is False:
            if preserve_errors:
                return value  # retry_rpc persists safe CLI evidence before decoding.
            unwrap(value)
        raise RuntimeError('QRsite operation outcome unconfirmed; details suppressed')
    # Preserve the tool's own UUID/status for durable recording by retry_rpc.
    return unwrap(value,classify=False)


def telegram_readback(message_id, text, *, api=None):
    if api is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location('_sig016_telegram_helper','/home/hermes/.local/share/msp/sig032-approval/flow.py')
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        api = module.api
    try:
        result = api('editMessageText',dict(chat_id=-1002485321031,message_id=message_id,
                     text=text,disable_web_page_preview='true'))
    except RuntimeError as exc:
        if 'message is not modified' in str(exc).lower():
            return True
        raise RuntimeError('Telegram readback unconfirmed; details suppressed') from None
    return (result.get('message_id') == message_id and result.get('chat',{}).get('id') == -1002485321031
            and result.get('message_thread_id') == 758 and result.get('text') == text)


def real_send(text):
    from apps.msp_data_sync.run_with_alerts import send_telegram
    # Fixed destination; inherited secret is used only by the existing sender.
    os.environ['MSP_ALERT_CHAT_ID'] = '-1002485321031'
    os.environ['MSP_ALERT_THREAD_ID'] = '758'
    return send_telegram(text)


def main(argv=None):
    import argparse
    import importlib.util
    import sys
    import time
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--settings',required=True,type=Path)
    p.add_argument('--once',action='store_true')
    args = p.parse_args(argv)
    settings = json.loads(args.settings.read_text())
    if settings.get('enabled') is not True:
        return 0
    root = Path(settings.get('source_root','/opt/mcp/projects/msp-server-stack'))
    sys.path.insert(0,str(root))
    spec = importlib.util.spec_from_file_location('_sig016_registry_adapter',
                '/home/hermes/.local/share/msp/signal-registry/registry.py')
    assert spec is not None and spec.loader is not None
    registry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(registry)
    # Do not initialize/migrate the general registry; only our two additive tables.
    db = sqlite3.connect('/opt/mcp/data/msp/msp_signal_registry.sqlite3')
    catalog = sqlite3.connect('file:/opt/mcp/data/msp/msp_data.sqlite3?mode=ro',uri=True)
    try:
        worker = Worker(db,catalog,settings,real_mcp,real_send,telegram_readback,
                        registry.record_action,'/home/hermes/.local/share/msp/sig016-auto/receipts')
        worker.audit_receipts=Path('/home/hermes/.hermes/qrsite/stock-operations')
        if worker.recovery_enabled:
            worker.mcp=lambda name,params:real_mcp(name,params,preserve_errors=True)
        comment_spec=importlib.util.spec_from_file_location('_sig016_comments',Path(__file__).with_name('comments.py'))
        assert comment_spec is not None and comment_spec.loader is not None
        comment_module=importlib.util.module_from_spec(comment_spec)
        comment_spec.loader.exec_module(comment_module)
        worker.comments=comment_module.CommentOutbox(db,comment_module.ARCHIVE,
            comment_module.telegram_api,worker.receipt,lambda **kw:registry.event(db,**kw))
        idle_gate = _msp_idle_gate('sig016-auto', settings=args.settings)
        while True:
            if args.once or worker.recovery_due() or idle_gate.due():
                worker.cycle()
                idle_gate.completed()
            if args.once:
                break
            time.sleep(15)
    finally:
        catalog.close()
        db.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

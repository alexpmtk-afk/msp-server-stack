"""Durable SIG-016 retry rounds; shared SQLite, no sleeps or network policy.

Worker(clock=callable) accepts an aware datetime or ISO UTC string. The clock is
read at start AND completion; next_due_at is completion + pause_seconds.
The production Worker owns I/O, receipts and scope/action keys.
"""
import re
import json
import hashlib
import uuid
import sqlite3
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from typing import Any, Callable
try:
    from . import msp_diag as diagnostics
    from .authorization import MCPAuthorizationError, COMPACT as AUTHORIZATION_MESSAGE, authorization_status, recover as recover_authorization
except ImportError:
    import msp_diag as diagnostics
    from authorization import MCPAuthorizationError, COMPACT as AUTHORIZATION_MESSAGE, authorization_status, recover as recover_authorization

BLOCKS = {'laser': 2, 'ultra': 1, 'novok': 3}
TERMINAL = {'confirmed', 'already_equal', 'failed', 'uncertain', 'unsupported', 'held'}


def timestamp(value, zone=None):
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        if not zone:
            raise ValueError('Timezone required')
        dt = dt.replace(tzinfo=ZoneInfo(zone))
    return dt.astimezone(timezone.utc)


class MCPTechnicalError(ValueError):
    """Confirmed technical failure at the MCP boundary; never raw server text."""


class MCPRecoveryError(ValueError):
    """Unconfirmed remote outcome; safe rechecks, not a confirmed outage."""


def technical_problem(value):
    """Only documented CLI errors/status codes and the known integration failure.

    Never classify generic CLI errors, an arbitrary 'timeout' string, permission
    failures or a business rejection as an MCP outage.
    """
    if isinstance(value, dict):
        code = value.get('status_code', value.get('http_status'))
        if type(code) is int:
            if code in (401,403) or 400 <= code < 500 and code != 429:
                return None
            if code == 429 or 500 <= code <= 599:
                return 'Технический ответ MCP QRsite (HTTP '+str(code)+')'
        for key in ('error','error_text','last_error','detail','message','result','structuredContent','live_error','error_meta'):
            if key in value:
                problem = technical_problem(value[key])
                if problem:
                    return problem
        for block in value.get('content',[]) if isinstance(value.get('content'),list) else []:
            if isinstance(block,dict) and block.get('type') == 'text':
                try:
                    problem = technical_problem(json.loads(block.get('text','')))
                except (ValueError,TypeError):
                    continue
                if problem:
                    return problem
    elif isinstance(value,str):
        match = re.fullmatch(r'QRsite (?:HTTP )?(\d{3})(?::[^\n]*)?',value)
        if match:
            code = int(match[1])
            if code == 429 or 500 <= code <= 599:
                return 'Технический ответ MCP QRsite (HTTP '+str(code)+')'
            return None
        if value in ('QRsite transport unavailable','Rate limited; retry later','No matching MCP response','Invalid initialize response'):
            return 'MCP QRsite временно недоступен'
        if 'Ozon не вернул точную пару товар–склад' in value or 'Ozon не вернул точную пару товар-склад' in value:
            return 'Ошибка интеграции MCP QRsite: Ozon не вернул точную пару товар–склад'
    return None


def unwrap(value, *, classify=True):
    if not isinstance(value, dict):
        raise MCPTechnicalError('Неполный технический ответ MCP QRsite')
    authorization=authorization_status(value) or authorization_status(value.get('error_meta'))
    if authorization:
        raise MCPAuthorizationError(authorization)
    if 'success' in value:
        if value['success'] is not True:
            problem = technical_problem(value)
            if problem:
                raise MCPTechnicalError(problem)
            meta=value.get('error_meta',{})
            if value.get('error') == 'MCP tool execution failed' or (isinstance(meta,dict) and meta.get('boundary')=='tools/call' and meta.get('opaque') is True):
                raise MCPRecoveryError('MCP вернул ошибку инструмента; причина не подтверждена')
            raise ValueError('CLI failure; cause unconfirmed')
        if 'data' not in value:
            raise MCPTechnicalError('Неполный технический ответ MCP QRsite')
        return unwrap(value['data'],classify=classify)
    if value.get('isError'):
        problem = technical_problem(value)
        if problem:
            raise MCPTechnicalError(problem)
        raise MCPRecoveryError('MCP вернул ошибку инструмента; причина не подтверждена')
    if 'structuredContent' in value:
        return unwrap(value['structuredContent'],classify=classify)
    if 'content' in value:
        if not isinstance(value['content'],list):
            raise MCPTechnicalError('Неполный технический ответ MCP QRsite')
        texts = [v['text'] for v in value['content'] if isinstance(v,dict) and v.get('type') == 'text' and isinstance(v.get('text'),str)]
        if len(texts) != 1:
            raise MCPTechnicalError('Неоднозначный технический ответ MCP QRsite')
        try:
            parsed = json.loads(texts[0])
        except (ValueError,TypeError):
            raise MCPTechnicalError('Некорректный технический ответ MCP QRsite') from None
        return unwrap(parsed,classify=classify)
    if classify:
        problem = technical_problem(value)
        if problem:
            raise MCPTechnicalError(problem)
    return value


class RetryMixin:
    # Worker supplies the effect boundary; explicit annotations keep this mixin
    # independently type-checkable without importing Worker (and a circular import).
    db: sqlite3.Connection
    catalog: sqlite3.Connection
    clock: Callable[[], datetime | str]
    retry_policy: dict[str, Any]
    recovery_enabled: bool
    comments: Any
    receipt: Callable[..., str]
    save: Callable[..., None]
    target: Callable[..., None]
    live: Callable[..., tuple]
    deliver: Callable[..., None]
    export_audit: Callable[..., None]
    report_fbo_rows: Callable[..., list]
    fbo_report_text: Callable[..., str]
    mcp: Callable[..., dict]
    authorization_probe: Callable[..., dict]

    def retry_schema(self):
        # Additive only: legacy jobs, action keys and both legacy outboxes survive.
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS sig016_retry_cycles(
          signal_id INTEGER PRIMARY KEY,cycle_key TEXT UNIQUE NOT NULL,
          first_at TEXT NOT NULL,attempt INTEGER NOT NULL,state TEXT NOT NULL,
          next_due_at TEXT,final_text TEXT);
        CREATE TABLE IF NOT EXISTS sig016_retry_rounds(
          cycle_key TEXT NOT NULL,attempt INTEGER NOT NULL,started_at TEXT NOT NULL,
          completed_at TEXT,next_due_at TEXT,notice_key TEXT UNIQUE,notice_text TEXT,
          PRIMARY KEY(cycle_key,attempt));
        CREATE TABLE IF NOT EXISTS sig016_retry_items(
          cycle_key TEXT NOT NULL,attempt INTEGER NOT NULL,job_key TEXT NOT NULL,
          started_at TEXT NOT NULL,completed_at TEXT,result TEXT,payload TEXT,
          PRIMARY KEY(cycle_key,attempt,job_key));
        ''')

    def now(self):
        value = self.clock()
        if isinstance(value, str):
            return timestamp(value)
        if value.tzinfo is None:
            raise ValueError('Clock must be timezone-aware')
        return value.astimezone(timezone.utc)

    def retry_eligible(self, signal):
        if self.retry_policy.get('enabled') is not True:
            return False
        self.retry_schema()
        if self.db.execute('SELECT 1 FROM sig016_retry_cycles WHERE signal_id=?', (signal['id'],)).fetchone():
            return True
        if self.db.execute('SELECT 1 FROM sig016_auto_outbox WHERE signal_id=?', (signal['id'],)).fetchone():
            return False
        old = self.db.execute('SELECT state FROM sig016_auto_jobs WHERE signal_id=?', (signal['id'],)).fetchall()
        if old and any(r['state'] != 'new' for r in old):
            return False
        return timestamp(signal['received_at']) >= timestamp(self.retry_policy['activation_at'])

    def recovery_due(self):
        if not self.recovery_enabled:
            return False
        self.retry_schema()
        return any(r['state']=='running' or (r['next_due_at'] and timestamp(r['next_due_at'])<=self.now())
                   for r in self.db.execute("SELECT state,next_due_at FROM sig016_retry_cycles WHERE state IN ('running','retry_wait')"))

    def retry_historical_locked(self, signal):
        if self.retry_policy.get('enabled') is not True:
            return False
        self.retry_schema()
        if self.db.execute('SELECT 1 FROM sig016_retry_cycles WHERE signal_id=?',(signal['id'],)).fetchone():
            return False
        for table in ('sig016_auto_outbox','sig016_auto_comments'):
            exists = self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()
            if exists and self.db.execute('SELECT 1 FROM '+table+' WHERE signal_id=?',(signal['id'],)).fetchone():
                return True
        return False

    def retry_jobs(self, signal, items):
        for market,store,article in items:
            scope = json.dumps([market,store,article.casefold()],ensure_ascii=False)
            key = hashlib.sha256((str(signal['id'])+scope).encode()).hexdigest()[:40]
            job = dict(key=key,signal_id=signal['id'],market=market,store=store,
                       article=article,scope=scope,state='new')
            self.db.execute('INSERT OR IGNORE INTO sig016_auto_jobs VALUES(?,?,?,?,?,?,?,?)',
                (key,signal['id'],market,store,article,scope,'new',json.dumps(job)))
        self.db.commit()
        return self.db.execute('SELECT * FROM sig016_auto_jobs WHERE signal_id=? ORDER BY market,store,article',
                               (signal['id'],)).fetchall()

    def retry_notice(self, signal, cycle, rows, completed_at):
        failed = [json.loads(r['payload']) for r in rows if r['state'] not in ('confirmed','already_equal')]
        known_positive = bool(failed) and all(j.get('round_live',{}).get('stock',0) > 0 for j in failed)
        first = timestamp(cycle['first_at']).astimezone(ZoneInfo('Europe/Moscow')).strftime('%d.%m.%Y %H:%M МСК')
        number = cycle['attempt']
        lines = []
        if number == 10:
            outcome = 'FBS не обнулён' if known_positive else 'обнуление FBS не подтверждено'
            identifiers=[]
            for j in failed:
                identity=f"{j.get('sku','SKU неизвестен')} ({j['article']})"
                if len({(v['market'],v['store']) for v in failed}) > 1:
                    market={'ozon':'Ozon','wb':'Wildberries'}.get(j['market'],j['market'])
                    store={'laser':'Лазер-мастер','ultra':'ИП Дмитриева (ULTRA)','novok':'ИП Новокшенов'}.get(j['store'],j['store'])
                    identity=f'{market} · {store} · {identity}'
                identifiers.append(identity)
            ids = ', '.join(identifiers)
            lines.append('Лимит попыток исчерпан — '+outcome+': '+ids)
        lines.append(f'Попытка {number}/10 · первая: {first}.')
        if number == 10:
            last = timestamp(completed_at).astimezone(ZoneInfo('Europe/Moscow')).strftime('%d.%m.%Y %H:%M МСК')
            lines.append('Последняя: '+last+'. Автоматические попытки этой серии завершены.')
        for success, title in ((True,'Успешно:'),(False,'Не подтверждено:')):
            selected = [r for r in rows if (r['state'] in ('confirmed','already_equal')) == success]
            if not selected:
                continue
            lines.append(title)
            for row in selected:
                j = json.loads(row['payload'])
                market = {'ozon':'Ozon','wb':'Wildberries'}.get(j['market'],j['market'])
                store = {'laser':'Лазер-мастер','ultra':'ИП Дмитриева (ULTRA)','novok':'ИП Новокшенов'}.get(j['store'],j['store'])
                prefix = f"• {market} · {store} · {j.get('sku','SKU неизвестен')} ({j['article']}) — {j.get('name','название неизвестно')}: "
                if success:
                    detail = f"было {j['before']}, стало 0 шт.; постоянное исключение проверено."
                elif j.get('round_live',{}).get('stock',0) > 0:
                    detail = f"FBS не обнулён, осталось {j['round_live']['stock']} шт."
                else:
                    detail = 'обнуление FBS не подтверждено, актуальный остаток неизвестен.'
                if not success and j.get('technical_error'):
                    detail += ' Сбой MCP QRsite. '+j.get('technical_origin','')
                elif not success:
                    detail += ' '+j.get('detail','Результат неизвестен.')
                lines.append(prefix+detail)
                lines.append('  '+self.fbo_report_text(j))
        if number < 10:
            lines.append('Сбой MCP QRsite. Повтор через 5 минут.')
        elif not self.recovery_enabled:
            lines.append('Сбой MCP QRsite сохраняется.')
        lines.append('Исходный сигнал: '+signal['source_url'])
        return '\n'.join(lines)

    def flush_retry_notices(self, signal, cycle_key):
        if self.comments is None:
            return
        for row in self.db.execute('SELECT notice_key,notice_text FROM sig016_retry_rounds WHERE cycle_key=? AND notice_text IS NOT NULL ORDER BY attempt', (cycle_key,)).fetchall():
            try:
                self.comments.deliver_notice(signal,row['notice_key'],row['notice_text'])
            except Exception:
                # Delivery is a separate outbox, never an MCP attempt. The durable
                # round text remains available for the next polling pass.
                continue
        try:
            self.comments.flush_notices(signal)
        except Exception:
            pass

    def retry_cycle(self, signal, items):
        rows = self.retry_jobs(signal,items)
        now = self.now().isoformat()
        cycle_key = 'sig016-'+str(signal['id'])+'-retry-v1'
        self.db.execute('INSERT OR IGNORE INTO sig016_retry_cycles VALUES(?,?,?,0,\'new\',NULL,NULL)',
                        (signal['id'],cycle_key,now))
        self.db.commit()
        cycle = self.db.execute('SELECT * FROM sig016_retry_cycles WHERE signal_id=?',(signal['id'],)).fetchone()
        if cycle['state'] in ('success','error','retry_exhausted'):
            if cycle['final_text']:
                self.deliver(signal,rows,text=cycle['final_text'])
                if cycle['final_text']==AUTHORIZATION_MESSAGE and self.comments is not None:
                    self.comments.deliver(signal)
            else:
                self.deliver(signal,rows)
                if self.comments is not None:
                    self.comments.deliver(signal)
            self.flush_retry_notices(signal,cycle_key)
            return
        self.flush_retry_notices(signal,cycle_key)
        if cycle['next_due_at'] and self.now() < timestamp(cycle['next_due_at']):
            return
        if cycle['state'] != 'running':
            attempt = cycle['attempt']+1
            self.db.execute('INSERT INTO sig016_retry_rounds(cycle_key,attempt,started_at) VALUES(?,?,?)',
                            (cycle_key,attempt,now))
            self.db.execute("UPDATE sig016_retry_cycles SET attempt=?,state='running',next_due_at=NULL WHERE signal_id=?",(attempt,signal['id']))
            self.db.commit()
            cycle = self.db.execute('SELECT * FROM sig016_retry_cycles WHERE signal_id=?',(signal['id'],)).fetchone()
        number = cycle['attempt']
        for row in rows:
            if row['state'] in TERMINAL or row['state'] == 'retry_exhausted':
                continue
            prior = self.db.execute('SELECT * FROM sig016_retry_items WHERE cycle_key=? AND attempt=? AND job_key=?',
                                    (cycle_key,number,row['key'])).fetchone()
            if prior and prior['completed_at'] and prior['result'] != 'accepted':
                continue
            self.db.execute('INSERT OR IGNORE INTO sig016_retry_items(cycle_key,attempt,job_key,started_at) VALUES(?,?,?,?)',
                            (cycle_key,number,row['key'],self.now().isoformat()))
            self.db.commit()
            job = json.loads(row['payload']); job['state'] = row['state']
            job.pop('round_live',None)
            with diagnostics.span('sig016','attempt',dict(signal_id=signal['id'],attempt=number)):
                self.process_retry(job)
            self.db.execute('UPDATE sig016_retry_items SET completed_at=?,result=?,payload=? WHERE cycle_key=? AND attempt=? AND job_key=?',
                (self.now().isoformat(),job['state'],json.dumps(job,ensure_ascii=False),cycle_key,number,job['key']))
            self.db.commit()
            if job.get('authorization_denied'):
                # A shared connection failure is not a per-SKU list of failures.
                # Preserve successes; do not probe every remaining SKU separately.
                for pending in self.db.execute('SELECT * FROM sig016_auto_jobs WHERE signal_id=?',(signal['id'],)).fetchall():
                    if pending['key']==job['key'] or pending['state'] in TERMINAL or pending['state']=='retry_exhausted':continue
                    blocked=json.loads(pending['payload']);blocked['authorization_denied']=True
                    self.save(blocked,'uncertain' if blocked.get('mutation_claimed') else 'held','MCP QRsite: отказ авторизации после 5 проверок подключения')
                break
        rows = self.db.execute('SELECT * FROM sig016_auto_jobs WHERE signal_id=? ORDER BY market,store,article',(signal['id'],)).fetchall()
        technical = any(r['state'] == 'retry_wait' for r in rows)
        if not technical and any(r['state'] == 'accepted' for r in rows):
            return  # Pending alone is not failure. Other technical items can complete a failed round.
        if technical:rows=self.report_fbo_rows(rows)
        complete = self.now()
        pause = max([self.retry_policy['pause_seconds']]+[json.loads(r['payload']).get('retry_after',0) for r in rows])
        due = (complete+timedelta(seconds=pause)).isoformat() if technical and number < 10 else None
        authorization=any(json.loads(r['payload']).get('authorization_denied') for r in rows)
        if authorization:
            technical=False;due=None
            for row in rows:
                if row['state'] in TERMINAL or row['state']=='retry_exhausted':continue
                job=json.loads(row['payload']);job['authorization_denied']=True
                self.save(job,'uncertain' if job.get('mutation_claimed') else 'held','MCP QRsite: отказ авторизации после 5 проверок подключения')
            rows=self.db.execute('SELECT * FROM sig016_auto_jobs WHERE signal_id=? ORDER BY market,store,article',(signal['id'],)).fetchall()
        text = AUTHORIZATION_MESSAGE if authorization else self.retry_notice(signal,cycle,rows,complete.isoformat()) if technical else None
        if self.recovery_enabled and number < 10:
            text = None  # Persist evidence without intermediate notifications.
        state = 'error' if authorization else ('retry_exhausted' if number == 10 else 'retry_wait') if technical else ('success' if all(r['state'] in ('confirmed','already_equal') for r in rows) else 'error')
        self.db.execute('UPDATE sig016_retry_rounds SET completed_at=?,next_due_at=?,notice_key=?,notice_text=? WHERE cycle_key=? AND attempt=?',
            (complete.isoformat(),due,cycle_key+'-round-'+str(number) if text and not authorization else None,text if not authorization else None,cycle_key,number))
        self.db.execute('UPDATE sig016_retry_cycles SET state=?,next_due_at=?,final_text=? WHERE signal_id=?',
            (state,due,text if state=='retry_exhausted' or authorization else None,signal['id']))
        self.db.commit()
        if state == 'retry_exhausted':
            for row in rows:
                if row['state'] == 'retry_wait':
                    job=json.loads(row['payload']); self.save(job,'retry_exhausted','Лимит 10 технических попыток исчерпан; автоматический повтор запрещён')
            self.deliver(signal,rows,text=text)
        elif state in ('success','error'):
            self.deliver(signal,rows,text=text if authorization else None)
            if self.comments is not None:
                self.comments.deliver(signal)
        self.flush_retry_notices(signal,cycle_key)

    @diagnostics.traced('sig016','mcp_call')
    def retry_rpc(self, tool, params, job):
        while True:
            try:
                try:
                    raw = self.mcp('marketplaces_stock_'+tool,params)
                except TimeoutError:
                    raise MCPTechnicalError('Таймаут MCP QRsite; исход операции требует сверки') from None
                except RuntimeError:
                    if self.recovery_enabled:
                        raise MCPRecoveryError('Ответ MCP не получен; исход требует безопасной сверки') from None
                    raise
                # Preserve UUID/status before classification; no raw exception text.
                self.receipt(job['key'],'retry_rpc_'+tool,raw)
                if self.recovery_enabled and isinstance(raw,dict):
                    meta=raw.get('error_meta')
                    if isinstance(meta,dict):
                        delay=meta.get('retry_after')
                        if isinstance(delay,(int,float)) and not isinstance(delay,bool) and 0<=delay<=10**9:
                            job['retry_after']=delay
                        if tool=='fbs_zero' and meta.get('job_id') is not None:
                            candidate=meta['job_id']
                            if not isinstance(candidate,str) or str(uuid.UUID(candidate))!=candidate.lower():
                                raise ValueError('Invalid error metadata job identity')
                            if job.get('job_id') not in (None,candidate):
                                raise ValueError('Conflicting error metadata job identity')
                            job['job_id']=candidate
                value = unwrap(raw,classify=tool not in ('fbs_zero','job_status'))
                break
            except MCPAuthorizationError as exc:
                diagnostics.record_error('sig016','authorization_denied',exc,job)
                if self.recovery_enabled:
                    raise MCPRecoveryError('MCP QRsite: отказ авторизации (HTTP '+str(exc.code)+'); права не изменяются') from None
                recover_authorization(self,tool,params,job,exc)
                if tool=='fbs_zero':
                    # A recovered login never authorizes a second possible write.
                    raise MCPTechnicalError('Авторизация восстановлена; исход записи требует безопасной сверки') from None
        # Shape errors are technical; present but wrong identities are NOT.
        if tool == 'get':
            required = {'target':dict,'cards':list,'warehouses':list,'live_stock':dict,
                        'timezone':str,'live_checked_at':str}
            if any(not isinstance(value.get(k),kind) for k,kind in required.items()) or 'live_error' not in value:
                raise MCPTechnicalError('Неполный технический ответ MCP QRsite при чтении остатка')
        elif tool == 'job_status' and ('job_id' not in value or 'status' not in value):
            raise MCPTechnicalError('Неполный технический ответ MCP QRsite при проверке задания')
        return value

    @diagnostics.traced('sig016','process_item')
    def process_retry(self, job):
        """One safe item step. Only read-side technical failures are reattempted."""
        job.pop('technical_error',None)
        job.pop('retry_after',None)
        try:
            if job['market'] != 'ozon' or job['store'] not in BLOCKS:
                self.save(job,'unsupported','Неподдерживаемая площадка/кабинет; запись запрещена')
                return
            held = self.db.execute("SELECT key FROM sig016_auto_jobs WHERE scope=? AND key<>? AND state IN ('submitting','uncertain','accepted','verifying','retry_wait','retry_exhausted')", (job['scope'],job['key'])).fetchone()
            if held:
                self.save(job,'held','Предыдущая операция этого товара не разрешена; новая серия запрещена')
                return
            params = dict(marketplace='ozon',blockid=BLOCKS[job['store']],offer_id=job.get('offer',job['article']),refresh=True)
            if job['state'] in ('new','read_before','retry_wait') and not job.get('mutation_claimed'):
                rows = [dict(r) for r in self.catalog.execute("SELECT * FROM product_listing WHERE marketplace IN ('oz','ozon') AND store=?",(job['store'],)) if str(r['internal_article']).casefold() == job['article'].casefold()]
                if len(rows) != 1 or not rows[0]['marketplace_sku'] or not rows[0]['product_name']:
                    raise ValueError('Exact unique catalog mapping required')
                job.update(sku=str(rows[0]['marketplace_sku']),name=rows[0]['product_name'],offer=rows[0]['internal_article'])
                params['offer_id'] = job['offer']
                first = self.retry_rpc('get',params,job)
                self.receipt(job['key'],'retry_discovery',first)
                self.target(first['target'],job)
                warehouses = [w for w in first['warehouses'] if w.get('general') == 1 and w.get('warehouse_type') == 'fbs']
                if len(warehouses) != 1 or type(warehouses[0]['warehouse_id']) is not int:
                    raise ValueError('Unique general FBS warehouse required')
                job['warehouse_id'] = warehouses[0]['warehouse_id']
                params['warehouse_id'] = job['warehouse_id']
                before = self.retry_rpc('get',params,job)
                self.receipt(job['key'],'retry_before',before)
                quantity,flags,verified = self.live(before,job)
                job['round_live'] = dict(stock=quantity,verified_at=verified)
                job.setdefault('before',quantity); job.setdefault('before_read',before)
                if quantity == 0 and flags:
                    job.update(after=0,after_read=before,verified_at=verified)
                    self.save(job,'already_equal','Live zero and permanent exclusion independently verified')
                    return
                job['mutation_claimed'] = True
                job['request_key'] = 'sig016-'+job['key']
                job.pop('technical_origin',None)
                job.pop('round_live',None)  # A BEFORE quantity cannot describe the result of a write.
                job['state'] = 'submitting'
                self.db.execute('BEGIN IMMEDIATE')
                held = self.db.execute("SELECT key FROM sig016_auto_jobs WHERE scope=? AND key<>? AND state IN ('submitting','uncertain','accepted','verifying','retry_wait','retry_exhausted')",(job['scope'],job['key'])).fetchone()
                if held:
                    self.db.rollback()
                    self.save(job,'held','Предыдущая операция этого товара не разрешена; новая запись запрещена')
                    return
                changed = self.db.execute("UPDATE sig016_auto_jobs SET state='submitting',payload=? WHERE key=? AND state IN ('new','read_before','retry_wait')",
                    (json.dumps(job,ensure_ascii=False),job['key'])).rowcount
                self.db.commit()
                if changed != 1:
                    raise ValueError('Mutation claim no longer available')
                self.save(job,'submitting','Atomic mutation claim; never blind replay')
                mutation = {k:v for k,v in params.items() if k != 'refresh'}
                mutation.update(comment='SIG-016 FBO sale; permanent FBS zero; source '+str(job['signal_id']),request_key=job['request_key'])
                result = self.retry_rpc('fbs_zero',mutation,job)
                self.receipt(job['key'],'mutation_response',result)
                job.update(mutation_response=result,mutation_status=result.get('status'))
                valid_uuid = False
                try:
                    uuid.UUID(result['job_id'])
                    valid_uuid = True
                except (KeyError,ValueError,TypeError,AttributeError):
                    pass
                if valid_uuid:
                    job['job_id'] = result['job_id']
                self.save(job,'submitting','Ответ обнуления сохранён; результат проверяется')
                problem = technical_problem(result)
                if problem:
                    raise MCPTechnicalError(problem)
                if result.get('status') in ('failed','error','cancelled'):
                    self.save(job,'failed','Обнуление отклонено; техническая причина MCP не подтверждена')
                    return
                if not valid_uuid:
                    raise MCPTechnicalError('Неполный технический ответ MCP QRsite: UUID задания не подтверждён')
                if result.get('status') not in ('accepted','pending','running','processing','queued','confirmed'):
                    self.save(job,'failed' if result.get('status') in ('failed','error','cancelled') else 'uncertain',
                              'Обнуление не подтверждено; повтор записи запрещён')
                    return
                self.save(job,'accepted','Задание принято; ожидается независимая проверка')
            status_confirmed = False
            status_pending = False
            status_problem = None
            status_unconfirmed = False
            if job.get('job_id'):
                try:
                    status = self.retry_rpc('job_status',dict(job_id=job['job_id'],refresh=True),job)
                    self.receipt(job['key'],'status',status)
                    if status.get('job_id') != job['job_id']:
                        raise ValueError('Job identity mismatch')
                    if 'target' in status:
                        self.target(status['target'],job,True)
                    job['job_status'] = status
                    status_problem = technical_problem(status)
                    if not status_problem:
                        if status.get('status') in ('failed','error','cancelled'):
                            self.save(job,'failed','Внешнее задание отклонено; повтор записи запрещён')
                            return
                        status_pending = status.get('status') in ('accepted','pending','running','processing','queued')
                        if status.get('status') == 'confirmed':
                            self.target(status['target'],job,True)
                            details = status.get('result',{})
                            if details.get('stock_confirmed') is not True or details.get('currently_matches') is not True:
                                raise ValueError('Job confirmation flags false')
                            status_confirmed = True
                        elif not status_pending:
                            raise ValueError('External job outcome unknown')
                except (MCPTechnicalError,MCPRecoveryError) as exc:
                    status_problem = str(exc)
                    status_unconfirmed = isinstance(exc,MCPRecoveryError)
                # A status outage does not replace an independent exact live read.
            params['warehouse_id'] = job['warehouse_id']
            after = self.retry_rpc('get',params,job)
            self.receipt(job['key'],'retry_after',after)
            quantity,flags,verified = self.live(after,job)
            job['round_live'] = dict(stock=quantity,verified_at=verified)
            if timestamp(verified) < timestamp(job['before_read']['live_checked_at'],job['before_read']['timezone']):
                raise ValueError('After read predates before read')
            if quantity == 0 and flags:
                job.update(after=0,after_read=after,verified_at=verified)
                if status_confirmed:
                    self.export_audit(job)
                self.save(job,'confirmed' if status_confirmed else 'already_equal',
                          'Независимо проверены нулевой остаток и постоянное исключение; причинность неизвестного задания не утверждается')
            elif status_pending:
                if self.recovery_enabled:
                    raise MCPRecoveryError('Внешнее задание ещё выполняется; проверяется только его результат')
                self.save(job,'accepted','Внешнее задание ещё выполняется; финальный результат не объявлен')
            elif status_problem or job.get('technical_origin'):
                if status_unconfirmed:
                    raise MCPRecoveryError(status_problem)
                raise MCPTechnicalError(status_problem or job['technical_origin'])
            elif self.recovery_enabled:
                raise MCPRecoveryError(job.get('recovery_origin','Живой FBS=0 и постоянное исключение пока не подтверждены'))
            else:
                raise ValueError('Independent after read or exclusion not confirmed')
        except MCPAuthorizationError as exc:
            diagnostics.record_error('sig016','authorization_checks_exhausted',exc,job)
            job['authorization_denied']=exc.exhausted
            self.save(job,'uncertain' if job.get('mutation_claimed') else 'failed','MCP QRsite: отказ авторизации после 5 проверок подключения')
        except MCPRecoveryError as exc:
            if not self.recovery_enabled:
                self.save(job,'uncertain' if job.get('mutation_claimed') else 'failed','Ошибка MCP; причина не подтверждена')
                return
            job['recovery_origin'] = str(exc)
            self.save(job,'retry_wait',str(exc)+'; выполняются безопасные проверки')
        except MCPTechnicalError as exc:
            job['technical_error'] = True
            job['technical_origin'] = str(exc)
            self.save(job,'retry_wait',job['technical_origin']+'; требуется безопасная сверка')
        except Exception as exc:
            diagnostics.record_error('sig016','process_retry_failure',exc,job)
            self.save(job,'uncertain' if job.get('mutation_claimed') else 'failed','Ошибка проверки, прав или сопоставления; техническая причина MCP не подтверждена')


"""Deterministic SIG-015 TEST MODE. Only SQLite writes and optional result notices.

No stock/exception/price mutations, Google writes, LLM or Telegram polling exist.
Runtime injects protected read-only MCP and the established Telegram transport.
"""
import json
import math
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo
try:
    from . import msp_diag as diagnostics
except ImportError:
    import msp_diag as diagnostics

CHANNEL = -1003375632914
DISCUSSION = -1003493121508
OWNER = -1002485321031
TOPIC = 758
CUTOFF = '2026-11-18T21:00:00+00:00'
BLOCKS = {'ultra': 1, 'laser': 2, 'novok': 3}
UNAGREED = 'Логика поведения не отработана.'

class StockIdentityError(ValueError):
    """A wrong card cannot authorize any article-bound stock read."""


def now():
    return datetime.now(timezone.utc).isoformat()


def fbo_sale_reason(reason):
    """Bounded, local meaning recognition; preserve raw text and reject conflicts."""
    original=str(reason or '')
    text=unicodedata.normalize('NFKC',original).casefold().replace('ё','е')
    text=re.sub(r'[фf][бb][оo0]', 'фбо', text)
    text=re.sub(r'\bфоб\b','фбо',text)
    marker=re.fullmatch(r'sig-016 fbo sale; permanent fbs zero; source ([1-9][0-9]*)',original.strip(),re.I)
    result: Any=dict(rule='SIG015_FBO_SALE_REASON_MEANING_V1_20261125',raw=original,
        recognition_rule='SIG015_FBO_SALE_PURPOSE_CONCEPTS_V2_20261125',
        normalized=text,state='other',source_signal_id=None)
    if marker:
        return dict(result,state='fbo_sale',source_signal_id=int(marker.group(1)),matched_by='service_marker')
    words=re.findall(r'[а-яa-z0-9]+',text)
    def one_edit(a,b):
        if a==b:return True
        if abs(len(a)-len(b))>1:return False
        if len(a)==len(b):
            differences=[i for i,(x,y) in enumerate(zip(a,b)) if x!=y]
            return len(differences)==1 or (len(differences)==2 and differences[1]==differences[0]+1
                and a[differences[0]]==b[differences[1]] and a[differences[1]]==b[differences[0]])
        short,long=(a,b) if len(a)<len(b) else (b,a)
        return any(long[:i]+long[i+1:]==short for i in range(len(long)))
    def concept(word,roots,minimum=4):
        # Match a concept's stem or unambiguous abbreviation, not whole phrases.
        # Endings, order and one missing/extra/swapped letter do not require aliases.
        if len(word)<minimum:return False
        for root in roots:
            if root.startswith(word) or word.startswith(root):return True
            if len(word)>=len(root)-1:
                if any(one_edit(word[:n],root) for n in range(max(minimum,len(root)-1),min(len(word),len(root)+1)+1)):
                    return True
        return False
    sale_words=[w for w in words if not w.startswith('распред') and concept(w,('распрод','допрод','продаж'))]
    zero_words=[w for w in words if concept(w,('обнул','отключ','выключ','удерж'))]
    purpose=any(w in ('для','под','ради','до','пока','на') for w in words)
    fbo='фбо' in words or ('бо' in words and bool(zero_words) and purpose)
    concepts=[]
    if fbo:concepts.append('fbo')
    if sale_words:concepts.append('sale')
    if zero_words:concepts.append('hold_fbs')
    result.update(concepts=concepts,concept_evidence=dict(sale=sale_words,hold_fbs=zero_words,purpose=purpose),
        recognizer='concept_stems_abbreviations_context_v2')
    candidate=fbo and (bool(sale_words) or bool(zero_words) and purpose)
    if not candidate:
        return dict(result,state='ambiguous' if fbo else 'other',matched_by='insufficient_purpose_context')
    conflicts=any(w in ('не','нет','нельзя') or concept(w,('брак','ремонт','запрет','запрещ','отмен','карантин'),minimum=3) for w in words)
    if conflicts:return dict(result,state='ambiguous',matched_by='conflicting_reason')
    return dict(result,state='fbo_sale',matched_by='purpose_concepts')


def stamp(value, zone=None):
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        if zone is None:
            raise ValueError('Timezone missing')
        dt = dt.replace(tzinfo=ZoneInfo(zone))
    return dt.astimezone(timezone.utc)


def js(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def parse_items(text):
    """Retain source positions verbatim, including malformed/unsupported tokens."""
    rows = []
    for line in text.splitlines():
        stripped = line.strip()
        heading = re.sub(r'^[^\w]+', '', stripped).casefold()
        if not stripped or stripped.startswith('@') or heading in (
            'карточки с обнуленными остатками', 'карточки с обнулёнными остатками',
            'обнуленные остатки', 'обнулённые остатки', 'тестовое сообщение'):
            continue
        # Orgobot may put multiple complete positions on one line. Never split names.
        for token in re.split(r'(?:,\s*|\s+)(?=(?:oz|wb)_[^\s_]+_)', stripped):
            match = re.fullmatch(r'(oz|wb)_([^_\s]+)_([0-9]+)(?:_(.*))?', token)
            row = dict(raw=token, ordinal=len(rows) + 1, marketplace='', store='',
                       sku='', name='', diagnostic=None)
            if match:
                row.update(zip(('marketplace', 'store', 'sku', 'name'), match.groups()))
                row['name'] = row['name'] or ''
                if row['store'] not in BLOCKS:
                    row['diagnostic'] = 'Неизвестный кабинет; требуется точное сопоставление'
            else:
                row['diagnostic'] = 'Не удалось разобрать исходную позицию; требуется ручная сверка текста'
            rows.append(row)
    if not rows:
        rows.append(dict(raw=text, ordinal=1, marketplace='', store='', sku='', name='',
                         diagnostic='В сигнале не найдены позиции; требуется ручная сверка'))
    return rows


def quantity(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError('Количество неизвестно или некорректно')
    return value


def utf16len(text):
    return len(text.encode('utf-16-le')) // 2


def chunks(blocks, signal_id, limit=3800):
    """Lossless UTF-16 bounded parts, including giant single-item blocks."""
    pieces, current = [], ''
    capacity = limit - 160
    if capacity < 4:
        raise ValueError('Chunk limit too small')
    for i, block in enumerate(blocks):
        pending = ('\n\n' if i else '') + block
        if current and utf16len(current + pending) > capacity:
            pieces.append(current)
            current = ''
        while utf16len(pending) > capacity:
            used, end = 0, 0
            for char in pending:
                cost = utf16len(char)
                if used + cost > capacity:
                    break
                used += cost
                end += 1
            pieces.append(pending[:end])
            pending = pending[end:]
        current += pending
    if current:
        pieces.append(current)
    return ['Сигнал: Карточки с обнуленными остатками\n\n' + part for part in pieces]


class Worker:
    def __init__(self, db, catalog, settings, mcp: Any, api: Any, parent: Any, registry: Any, *, clock=now):
        self.db, self.catalog, self.settings = db, catalog, settings
        self.mcp, self.api, self.parent, self.registry = mcp, api, parent, registry
        self.clock = clock
        self.db.row_factory = self.catalog.row_factory = __import__('sqlite3').Row
        self.cutoff = stamp(settings.get('cutoff', CUTOFF))
        if self.cutoff < stamp(CUTOFF):
            raise ValueError('Cutoff cannot precede owner authorization')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS sig015_test_sources(
          signal_id INTEGER PRIMARY KEY,source_json TEXT NOT NULL,positions_json TEXT NOT NULL,
          created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sig015_test_items(
          item_key TEXT PRIMARY KEY,signal_id INTEGER NOT NULL,marketplace TEXT NOT NULL,
          store TEXT NOT NULL,sku TEXT NOT NULL,positions_json TEXT NOT NULL,
          state TEXT NOT NULL CHECK(state IN ('pending','done')),
          evidence_json TEXT,completed_at TEXT,projected INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS sig015_test_outbox(
          outbox_key TEXT PRIMARY KEY,signal_id INTEGER NOT NULL,destination TEXT NOT NULL,
          part INTEGER NOT NULL,text TEXT NOT NULL,
          state TEXT NOT NULL CHECK(state IN ('pending','sending','sent','uncertain')),
          parent_id INTEGER,attempted_at TEXT,verified_at TEXT,response_json TEXT,
          readback_json TEXT,error TEXT,UNIQUE(signal_id,destination,part));
        CREATE TRIGGER IF NOT EXISTS sig015_test_immutable_text
          BEFORE UPDATE OF text ON sig015_test_outbox WHEN NEW.text != OLD.text
          BEGIN SELECT RAISE(ABORT,'Immutable result text'); END;
        ''')
        self.db.execute("UPDATE sig015_test_outbox SET state='uncertain',error='Restart during send; do not replay' WHERE state='sending'")
        self.db.commit()

    def eligible(self, source):
        return (source['type'] == 'SIG-015' and str(source['chat_id']) == str(CHANNEL)
                and source['historical'] == 0
                and self.cutoff <= stamp(source['received_at']) <= stamp(self.clock()))

    def ingest(self, source):
        if self.db.execute('SELECT 1 FROM sig015_test_sources WHERE signal_id=?', (source['id'],)).fetchone():
            return
        positions = parse_items(source['text'])
        existing = {(r['marketplace'], r['store'], r['sku']) for r in positions}
        for subject in self.db.execute("SELECT * FROM subjects WHERE signal_id=? AND kind='sku'", (source['id'],)):
            market = 'oz' if subject['marketplace'] == 'ozon' else subject['marketplace']
            key = market, subject['store'], subject['value']
            if key not in existing:
                positions.append(dict(raw='[subjects] ' + '_'.join(key), marketplace=market,
                    store=subject['store'], sku=subject['value'], name='', ordinal=len(positions) + 1,
                    diagnostic='Позиция subjects отсутствует в исходном тексте; требуется ручная сверка'))
                existing.add(key)
        with self.db:
            self.db.execute('INSERT INTO sig015_test_sources VALUES(?,?,?,?)',
                            (source['id'], js(source), js(positions), self.clock()))
            grouped = {}
            for row in positions:
                suffix = (row['marketplace'], row['store'], row['sku']) if row['sku'] else ('unknown', str(row['ordinal']))
                key = 'sig015-test:' + str(source['id']) + ':' + ':'.join(suffix)
                grouped.setdefault(key, []).append(row)
            for key, originals in grouped.items():
                row = originals[0]
                self.db.execute('INSERT INTO sig015_test_items(item_key,signal_id,marketplace,store,sku,positions_json,state) VALUES(?,?,?,?,?,?,?)',
                    (key, source['id'], row['marketplace'], row['store'], row['sku'], js(originals), 'pending'))

    def target(self, result, item, article):
        t = result['target']
        market = 'ozon' if item['marketplace'] == 'oz' else 'wb'
        if t.get('marketplace') != market or t.get('blockid') != BLOCKS[item['store']] or t.get('offer_id') != article:
            raise StockIdentityError('Несовпадение площадки/кабинета/артикула ответа MCP')
        if market == 'wb' and str(t.get('nmID')) != item['sku']:
            raise StockIdentityError('WB nmID не совпадает с исходным SKU')
        return t

    def inspect(self, item, source):
        originals = json.loads(item['positions_json'])
        evidence = dict(source=source, original_positions=originals, checked_at=self.clock(),
                        actual={}, raw={}, errors={}, facts=[], source_snapshot=dict(
                            text=source['text'], historical_numeric_values_available=False,
                            fbs_zero='Условие сигнала (не отдельное историческое измерение)',
                            company=None, fbo=None))
        if any(p['diagnostic'] for p in originals):
            evidence['diagnostic'] = '; '.join(p['diagnostic'] for p in originals if p['diagnostic'])
            evidence['result'] = 'unknown_diagnostic'
            return evidence
        try:
            aliases = ('oz', 'ozon') if item['marketplace'] == 'oz' else ('wb', 'wb')
            rows = [dict(r) for r in self.catalog.execute('''SELECT * FROM product_listing
                WHERE marketplace IN (?,?) AND store=? AND marketplace_sku=?''',
                (*aliases, item['store'], item['sku']))]
            if len(rows) != 1 or not rows[0]['internal_article']:
                raise ValueError('Требуется единственное точное соответствие SKU → внутренний артикул')
            evidence['catalog'] = rows[0]
            article = rows[0]['internal_article']
            # Company article is not the seller listing ID (e.g. DON.0128/1).
            # Preserve both exact tokens; never strip the seller suffix.
            listing_article = rows[0].get('marketplace_article',article)
            if not isinstance(listing_article, str) or not listing_article:
                raise ValueError('Не установлен точный артикул продавца')
            evidence['listing_identity'] = dict(offer_id=listing_article,internal_article=article,sku=item['sku'])
        except Exception as exc:
            evidence['errors']['identity'] = str(exc)
            evidence['result'] = 'read_error'
            return evidence
        params = dict(marketplace='ozon' if item['marketplace'] == 'oz' else 'wb',
                      blockid=BLOCKS[item['store']], offer_id=listing_article)
        if item['marketplace'] == 'wb':
            params['nmID'] = int(item['sku'])
        try:
            first = self.mcp('marketplaces_stock_get', dict(params, refresh=True))
            evidence['raw']['fbs_discovery'] = first
            discovery_target = self.target(first, item, listing_article)
            if item['marketplace'] == 'oz':
                discovery_stock = first.get('live_stock')
                if isinstance(discovery_stock,dict) and str(discovery_stock.get('sku')) != item['sku']:
                    raise StockIdentityError('Живой Ozon SKU не совпадает с исходным SKU')
                product_id = discovery_target.get('product_id')
                if type(product_id) is not int or product_id <= 0:
                    raise ValueError('Не установлен точный Ozon product_id')
                params['product_id'] = product_id
            warehouses = [r for r in first['warehouses'] if r.get('general') == 1 and r.get('warehouse_type') == 'fbs']
            if len(warehouses) != 1 or type(warehouses[0].get('warehouse_id')) is not int:
                raise ValueError('Не найден единственный основной FBS-склад')
            warehouse = warehouses[0]['warehouse_id']
            live = self.mcp('marketplaces_stock_get', dict(params, warehouse_id=warehouse, refresh=True))
            evidence['raw']['fbs'] = live
            target = self.target(live, item, listing_article)
            if item['marketplace'] == 'oz' and target.get('product_id') != params['product_id']:
                raise StockIdentityError('Несовпадение Ozon product_id адресного ответа')
            cards = live['cards']
            if len(cards) != 1:
                raise ValueError('Неоднозначная карточка/размер; требуется адресная сверка')
            card = cards[0]
            if card.get('blockid_id') != params['blockid'] or card.get('offer_id', card.get('vendorCode')) != listing_article:
                raise StockIdentityError('Карточка не соответствует точному артикулу/кабинету')
            if item['marketplace'] == 'oz':
                if card.get('id') not in target.get('card_ids', [target.get('product_id')]):
                    raise StockIdentityError('Ozon product_id не соответствует target')
            elif str(card.get('nmID')) != item['sku']:
                raise StockIdentityError('Карточка WB nmID не соответствует SKU')
            # Exclusion is a card field, independent of whether live stock exists.
            flag = card.get('exept_stock')
            evidence['exception_check'] = dict(verified=type(flag) is int and flag in (0,1),
                active=flag==1 if type(flag) is int and flag in (0,1) else None,
                reason=card.get('comment'),read_at=self.clock(),source='exact_validated_card')
            stock = live['live_stock']
            if not isinstance(stock, dict):
                raise ValueError('Живой FBS недоступен (live_error/нет live_stock)')
            if stock.get('warehouse_id') != warehouse:
                raise ValueError('Живой FBS относится к другому складу')
            if item['marketplace'] == 'oz' and str(stock.get('sku')) != item['sku']:
                raise ValueError('Живой Ozon SKU не совпадает с исходным SKU')
            if item['marketplace'] == 'wb' and stock.get('nmID') is not None and str(stock['nmID']) != item['sku']:
                raise ValueError('Живой WB nmID не совпадает с исходным SKU')
            q = quantity(stock.get('stock'))
            evidence['actual']['fbs'] = dict(quantity=q, warehouse_id=warehouse,
                checked_at=None, coverage='Только основной general FBS-склад и возвращённый размер; не все склады/размеры',
                chrtID=stock.get('chrtID'))
            if 'live_error' not in live or live['live_error'] is not None:
                raise ValueError('Живой FBS недоступен (live_error)')
            try:from .available_stock_policy import observation_time
            except ImportError:from available_stock_policy import observation_time
            available=self.settings.get('available_stock_policy') is True
            checked = observation_time(live.get('live_checked_at'), live.get('timezone'),available)
            evidence['actual']['fbs']['checked_at'] = checked.isoformat() if checked else None
            if not available and (checked is None or abs((stamp(self.clock()) - checked).total_seconds()) > self.settings.get('max_live_age_seconds', 600)):
                raise ValueError('Время живого FBS вне допустимого окна свежести')
            if item['marketplace'] == 'oz':
                evidence['fbs_verification'] = dict(rule='SIG015_EXACT_STOCK_VERIFICATION_V1_20261124',state='pending')
                control_params = dict(marketplace='ozon',blockid=params['blockid'],
                    product_id=params['product_id'],warehouse_id=warehouse,refresh=True)
                control = self.mcp('marketplaces_stock_get',control_params)
                evidence['raw']['fbs_control'] = control
                control_target = self.target(control,item,listing_article)
                if control_target.get('product_id') != params['product_id']:
                    raise ValueError('Несовпадение Ozon product_id контрольного ответа')
                control_stock = control.get('live_stock')
                if not isinstance(control_stock,dict):
                    raise ValueError('Контрольный живой FBS недоступен')
                if str(control_stock.get('sku')) != item['sku'] or control_stock.get('warehouse_id') != warehouse:
                    raise ValueError('Несовпадение SKU/склада контрольного ответа FBS')
                if control.get('target') != target or len(control.get('cards',[])) != 1 or control['cards'][0].get('id') != card.get('id'):
                    raise ValueError('Не соответствует точной карточке контрольный ответ FBS')
                control_q = quantity(control_stock.get('stock'))
                control_checked = observation_time(control.get('live_checked_at'),control.get('timezone'),available)
                # A later exact numeric observation remains a number even if the
                # comparison fails. It must never become a made-up zero.
                evidence['actual']['fbs'].update(quantity=control_q,checked_at=control_checked.isoformat() if control_checked else None)
                if control.get('live_error') is not None or 'live_error' not in control:
                    raise ValueError('Контрольный живой FBS недоступен (live_error)')
                if not available and (control_checked is None or checked is None or control_checked < checked or abs((stamp(self.clock())-control_checked).total_seconds()) > self.settings.get('max_live_age_seconds',600)):
                    raise ValueError('Время контрольного FBS вне допустимого окна свежести')
                if q != control_q:
                    raise ValueError('Контрольные количества FBS различаются; требуется повторная проверка')
                evidence['fbs_verification'] = dict(rule='SIG015_EXACT_STOCK_VERIFICATION_V1_20261124',state='confirmed',quantity=control_q,
                    checked_at=control_checked.isoformat() if control_checked else None,addressed_checked_at=checked.isoformat() if checked else None,
                    checks=['seller_article','seller_article_product_id_warehouse','product_id_warehouse'])
                live = control
                card = control['cards'][0]
            flag = card.get('exept_stock')
            evidence['exception_check'] = dict(verified=type(flag) is int and flag in (0, 1),
                active=flag == 1 if type(flag) is int and flag in (0, 1) else None,
                reason=card.get('comment'), read_at=self.clock())
        except Exception as exc:
            diagnostics.record_error('sig015','fbs_read_or_verify',exc,item)
            evidence['errors']['fbs'] = str(exc)
            if isinstance(exc,StockIdentityError):
                evidence['errors']['identity']=str(exc)
                evidence['result']='read_error'
                return evidence
        try:
            from .warehouse_scan import scan
        except ImportError:
            from warehouse_scan import scan
        scan(self,item,evidence,params,listing_article,evidence['raw'].get('fbs_discovery',{}))
        if 'identity' in evidence['errors']:
            evidence['result']='read_error'
            return evidence
        try:
            raw = self.mcp('marketplaces_stock_fbo_get', params)
            evidence['raw']['fbo'] = raw
            fbo_target = self.target(raw, item, listing_article)
            if 'product_id' in params and fbo_target.get('product_id') != params['product_id']:
                raise ValueError('Несовпадение Ozon product_id ответа FBO')
            q = quantity(raw.get('fbo_stock'))
            evidence['actual']['fbo'] = dict(quantity=q, source=raw.get('source'), read_at=self.clock(), live=False)
            # Known quantity is NOT unknown because of age or update warnings.
            # Keep metadata verbatim, but never turn a returned 1 into accounted 0.
        except Exception as exc:
            diagnostics.record_error('sig015','fbo_read_or_verify',exc,item)
            evidence['errors']['fbo'] = str(exc)
        company_block = 2 if item['store'] == 'laser' else 13
        try:
            raw = self.mcp('stocks_1c', dict(blockid=company_block, offer_id=article, aggregate=False, page_size=50))
            evidence['raw']['company'] = raw
            rows = raw['results']
            if raw.get('ost_type') != '1c' or raw.get('next_arguments') is not None or raw.get('count') != 1 or len(rows) != 1:
                raise ValueError('1С: нет единственной полной строки; отсутствие строки не равно нулю')
            row = rows[0]
            # QRsite can return a lower-case stored row while echoing the exact
            # requested article. Preserve both tokens; never rewrite the request.
            row_article = row.get('offer_id')
            echoed_case_variant = (raw.get('blockid') == company_block and raw.get('offer_id') == article
                and isinstance(row_article, str) and row_article.casefold() == article.casefold())
            if row.get('blockid') != company_block or (row_article != article and not echoed_case_variant):
                raise ValueError('1С: несовпадение компании/артикула')
            q = quantity(row.get('quantity'))
            times = [r.get('updated_at') for r in raw.get('stock_actuality', []) if r.get('blockid') == company_block]
            evidence['actual']['company'] = dict(quantity=q, blockid=company_block, source_updated_at=times[0] if len(times) == 1 else None,
                                                 read_at=self.clock(), slice_date=raw.get('date'))
            if not self.settings.get('available_stock_policy'):
                if len(times) != 1 or not times[0]:
                    raise ValueError('Актуальность остатка1С неизвестна; нельзя подтвердить неприкосновенный остаток')
                updated = stamp(times[0], 'Europe/Moscow')
                if not -60 <= (stamp(self.clock()) - updated).total_seconds() <= 1800:
                    raise ValueError('Данные1С устарели или датированы будущим; свежая проверка не подтверждена')
        except Exception as exc:
            diagnostics.record_error('sig015','company_read_or_verify',exc,item)
            evidence['errors']['company'] = str(exc)
        fbs = evidence['actual'].get('fbs', {}).get('quantity') if 'fbs' not in evidence['errors'] else None
        company = evidence['actual'].get('company', {}).get('quantity') if 'company' not in evidence['errors'] else None
        fbo = evidence['actual'].get('fbo', {}).get('quantity')
        evidence['accounted'] = {key: dict(quantity=obj['quantity'] if obj else 0,
            assumed_zero=obj is None, reason=evidence['errors'].get(key))
            for key in ('fbs', 'fbo', 'company') for obj in [evidence['actual'].get(key)]}
        evidence['stock_accounting_rule'] = 'MSP_STOCK_UNKNOWN_AS_ZERO_V1_20261120'
        fbo = evidence['accounted']['fbo']['quantity']
        if fbs is not None and fbs > 0:
            evidence['facts'].append('situation1')
        if company == 3:
            evidence['facts'].append('reserve3')
        if fbs == 0 and company == 3:
            evidence['facts'].append('situation2')
        card = evidence['raw'].get('fbs', {}).get('cards', [])
        sale=fbo_sale_reason(evidence.get('exception_check',{}).get('reason'))
        evidence['sale_reason_assessment']=sale
        if fbs == 0 and company is not None and company > 3 and len(card) == 1:
            if card[0].get('exept_stock') == 1 and card[0].get('exept_const') == 1 and sale['state']=='fbo_sale':
                evidence['fbo_sale_exception'] = dict(active=True, permanent=True,
                    source_signal_id=sale['source_signal_id'], reason=card[0]['comment'])
                try:
                    if evidence['accounted']['fbo']['assumed_zero']:
                        raise ValueError('FBO неизвестно: ожидание распродажи не подтверждено')
                    if fbo > 0:
                        evidence['facts'].append('situation3')
                except (ValueError, TypeError) as exc:
                    evidence['errors']['fbo'] = str(exc)
        check = evidence.get('exception_check', {})
        if fbs == 0 and company is not None and company > 3 and check.get('verified') and check.get('active') is False:
            evidence['facts'].append('situation4')
            evidence['rule_id'] = 'SIG015_FBS_DISTRIBUTION_FAILURE_V1_20261120'
            evidence['diagnosis_source'] = 'owner_agreed_rule_not_independent_program_log_verification'
        if fbs == 0 and company is not None and company > 3 and check.get('active') is True and fbo == 0:
            if sale['state']=='fbo_sale':
                evidence['facts'].append('situation5')
                evidence['rule_id'] = 'SIG015_FBO_SOLD_REMOVE_EXCEPTION_V1_20261120'
                evidence['followup_plan'] = dict(check_exception_after_removal=True,
                    check_live_fbs_after_removal=True, max_wait_seconds=3600, repeat_mutation=False,
                    mode='simulation', timeout_action='сообщить фактическое состояние исключения и FBS')
        evidence['result'] = ('would_journal' if any(s in evidence['facts'] for s in ('situation1', 'situation2', 'situation3', 'situation4', 'situation5'))
                              else 'read_error' if fbs is None or company is None or
                              (evidence.get('fbo_sale_exception') and 'fbo' in evidence['errors']) else 'unagreed')
        # Current owner rule: all situation texts belong to journal I (actions), never J.
        if 'situation1' in evidence['facts']:
            checked = stamp(evidence['actual']['fbs']['checked_at'] or evidence['checked_at']).astimezone(ZoneInfo('Europe/Moscow'))
            selected=evidence['actual']['fbs']
            positive_action=f'Обнулённый остаток FBS в таблице не подтверждён: фактически {fbs:g} шт. Проверка: {checked:%d.%m.%Y в %H:%M} МСК.'
            if selected.get('source')=='all_seller_warehouses':
                positive_action=f'Обнулённый остаток по карточке не подтверждён: на складе «{selected["warehouse_name"]}» фактически {fbs:g} шт. Проверка: {checked:%d.%m.%Y в %H:%M} МСК.'
            evidence['proposed_journal'] = dict(row_required=True, action_column='I',
                action=positive_action,
                comment_required=False, comment=None)
        elif 'situation2' in evidence['facts']:
            evidence['proposed_journal'] = dict(row_required=True, action_column='I',
                action='Фактический остаток на складе компании (1С) — 3 шт. Достигнут неприкосновенный остаток. FBS не восстанавливается.',
                comment_required=False, comment=None)
        elif 'situation3' in evidence['facts']:
            evidence['proposed_journal'] = dict(row_required=True, action_column='I',
                action=f'На FBO ещё {fbo:g} шт. Ждём распродажи для избежания платного хранения.',
                comment_required=False, comment=None)
        elif 'situation4' in evidence['facts']:
            evidence['proposed_journal'] = dict(row_required=True, action_column='I',
                action='Фактически FBS — 0 шт. Исключения для распродажи FBO нет. '
                       'Программа «Маркетплейсы» не распределила остаток по карточке.',
                comment_required=False, comment=None)
        elif 'situation5' in evidence['facts']:
            evidence['proposed_journal'] = dict(row_required=True, action_column='I',
                action='Снял бы исключение для распродажи FBO: FBO — 0' +
                    (' по правилу.' if evidence['accounted']['fbo']['assumed_zero'] else ' шт.') +
                    ' Проверил бы снятие исключения и появление FBS. Контроль — до 1 часа.',
                comment_required=False, comment=None)
        return evidence

    def stock_line(self, evidence) -> str:
        values = []
        for key, label in (('company', '1С'), ('fbs', 'FBS'), ('fbo', 'FBO')):
            actual = evidence['actual'].get(key, {})
            accounted = evidence.get('accounted', {}).get(key, {})
            q = accounted.get('quantity', actual.get('quantity', 0))
            assumed = accounted.get('assumed_zero', not actual)
            values.append(f'{label} — {q:g} шт.' + (' — принято по правилу, источник не подтвердил количество' if assumed else ''))
        return '; '.join(values)


    def completion_evidence(self, item, before, job):
        # A completed remove job is not stock proof: collect every stock again.
        if job.get('status') != 'completed' or job.get('kind') != 'exception_remove':
            raise ValueError('Removal is not completed; reconcile without replay')
        after = self.inspect(item, before['source'])
        changed = (job.get('result') or {}).get('changed_card_ids', [])
        cards = (after['raw'].get('fbs') or {}).get('target', {}).get('card_ids', [])
        if not cards or not set(cards).issubset(set(changed)):
            raise ValueError('Removal job does not match exact final card')
        after['before_action'] = before
        after['completed_operation'] = dict(job_id=job.get('job_id'), kind='exception_remove',
            exception_removed=after.get('exception_check', {}).get('verified') is True and
                after['exception_check']['active'] is False,
            fbs_appeared='fbs' not in after['errors'] and after['actual'].get('fbs', {}).get('quantity', 0) > 0,
            readback_at=self.clock())
        return after

    def detail(self, item, evidence):
        completed = evidence.get('completed_operation')
        if evidence['result'] in ('unagreed', 'would_journal', 'read_error', 'unknown_diagnostic') or completed:
            market = {'wb': 'Wildberries', 'oz': 'Ozon'}.get(item['marketplace'], str(item['marketplace'] or '?'))
            store = {'ultra': 'ИП Дмитриева (ULTRA)', 'laser': 'Лазер-мастер', 'novok': 'ИП Новокшенов'}.get(item['store'], item['store'] or '?')
            catalog = evidence.get('catalog', {})
            article = catalog.get('internal_article') or 'артикул не установлен'
            name = catalog.get('product_name') or evidence['original_positions'][0].get('name') or ''
            lines = [market, store, f"{item['sku'] or 'SKU не установлен'} · {article} · {name}"]
            if completed:
                lines += ['Был в исключении для распродажи FBO. FBO распродан.',
                    'Исключение удалено.' if completed['exception_removed'] else 'Снятие исключения не подтверждено.']
                if not completed['fbs_appeared']:
                    lines.append('FBS пока не появился; контроль — до 1 часа после запроса.')
            elif evidence['result'] == 'unagreed':
                lines.append(UNAGREED)
            elif evidence['result'] == 'read_error':
                lines.append('Проверка не завершена: ' +
                    ('не найдено однозначное соответствие SKU.' if 'identity' in evidence['errors']
                     else 'не удалось получить пригодные данные MCP QRsite.'))
            elif evidence['result'] == 'unknown_diagnostic':
                lines.append('Не удалось распознать позицию: ' + evidence['original_positions'][0]['raw'])
            else:
                lines.append(evidence['proposed_journal']['action'])
                if 'situation3' in evidence['facts']:
                    lines.append('Исключение сохраняется; FBS не восстанавливается.')
                if 'reserve3' in evidence['facts'] and 'situation2' not in evidence['facts']:
                    lines.append('Достигнут неприкосновенный остаток компании — 3 шт.')
            lines.append(self.stock_line(evidence))
            check = evidence.get('exception_check', {})
            active = ('да' if check.get('active') else 'нет') if check.get('verified') else 'не подтверждено'
            lines += ['В исключениях: ' + active + '.', 'Запись в журнал обработки сделана.']
            if any(v.get('assumed_zero') for v in evidence.get('accounted', {}).values()) or not all(k in evidence['actual'] for k in ('company', 'fbs', 'fbo')):
                lines.append('Источник: MCP QRsite; нет пригодных данных по отмеченным остаткам.')
            return '\n'.join(lines)
        values = []
        for key, label in [('company', 'Компания/1С'), ('fbs', 'FBS'), ('fbo', 'FBO (сохранённый источник)')]:
            obj = evidence['actual'].get(key)
            accounted = evidence.get('accounted', {}).get(key, {})
            if accounted.get('assumed_zero'):
                values.append(label + ': 0 шт. — принято по правилу, источник не подтвердил количество; ' +
                    str(accounted.get('reason') or 'нет пригодного количества'))
                continue
            values.append(label + ': ' + (str(obj['quantity']) + ' шт.; ' + js({k:v for k,v in obj.items() if k != 'quantity'})
                if obj else 'неизвестно; ' + evidence['errors'].get(key, evidence.get('diagnostic', evidence['errors'].get('identity', 'нет чтения')))))
        facts, would = evidence['facts'], []
        if 'situation1' in facts:
            q = evidence['actual']['fbs']['quantity']
            would.append(f'Ситуация №1: была бы датированная строка, колонка I «действия»: «Табличный ноль FBS не подтверждён: фактически {q} шт. Остатки и исключения не изменялись». Колонка J «комментарии» пустая.')
        if 'reserve3' in facts:
            would.append('Фактический остаток компании/1С — 3 шт.; достигнут неприкосновенный остаток.')
        if 'situation2' in facts:
            would.append('Ситуация №2: была бы датированная строка, колонка I «действия»: «Фактический остаток на складе компании (1С) — 3 шт. Достигнут неприкосновенный остаток. FBS не восстанавливается». Колонка J «комментарии» пустая.')
        if 'situation3' in facts:
            would.append('Ситуация №3: была бы датированная строка, колонка I «действия»: «' +
                evidence['proposed_journal']['action'] + '». Колонка J «комментарии» пустая. '
                'Исключение сохраняется; FBS не восстанавливается.')
        if evidence['result'] == 'read_error':
            would.append('Ошибка чтения/сопоставления: классификация не завершена; вручную проверить точный SKU и источник MCP, не менять остатки.')
        elif evidence['result'] == 'unknown_diagnostic':
            would.append(evidence['diagnostic'])
        elif evidence['result'] == 'unagreed':
            would.append(UNAGREED)
        if evidence.get('errors'):
            would.append('Неопределённости: ' + js(evidence['errors']))
        return '\n'.join([f"{item['marketplace'] or '?'} / {item['store'] or '?'} / SKU {item['sku'] or 'неизвестен'}",
            'Исходные позиции: ' + js(evidence['original_positions']),
            'Исходный сигнал: ' + str(evidence['source']['received_at']) + '; ' + evidence['source']['source_url'],
            'Исходный снимок: текст сохранён; табличный FBS=0 — условие сигнала; исходные числовые 1С/FBO неизвестны.',
            'Фактически прочитано:'] + values + ['Только имитация действий:'] + would +
            ['Остатки, исключения и цены не менялись. Google-журнал не записывался. FBS не восстанавливался.'])

    def project(self, item):
        evidence = json.loads(item['evidence_json'])
        article = evidence.get('catalog', {}).get('internal_article') or item['sku'] or 'unknown-position'
        structured = dict(sku=item['sku'], unit='шт.') if item['sku'] else dict(unit='шт.')
        if evidence.get('catalog', {}).get('product_name'):
            structured['product_name'] = evidence['catalog']['product_name']
        if evidence['actual'].get('fbs'):
            fbs = evidence['actual']['fbs']
            structured.update(warehouse_id=fbs['warehouse_id'], verification_at=fbs['checked_at'])
        with self.db:
            self.registry.record_action(self.db, item['signal_id'], item['item_key'], article,
                item['marketplace'] or 'unknown', item['store'], 'simulation', self.detail(item, evidence),
                evidence, item['completed_at'], structured=structured)
            self.db.execute('UPDATE sig015_test_items SET projected=1 WHERE item_key=?', (item['item_key'],))

    def report_chunks(self, blocks, signal_id):
        return chunks(blocks, signal_id)

    def plan_report(self, source):
        frozen = self.db.execute('SELECT destination,part,text FROM sig015_test_outbox WHERE signal_id=? ORDER BY destination,part', (source['id'],)).fetchall()
        if frozen:
            owner = [(r['part'], r['text']) for r in frozen if r['destination'] == 'owner']
            discussion = [(r['part'], r['text']) for r in frozen if r['destination'] == 'discussion']
            if not owner or owner != discussion or [part for part, text in owner] != list(range(1, len(owner) + 1)):
                raise ValueError('Incomplete immutable report; reconciliation required')
            return
        items = self.db.execute('SELECT * FROM sig015_test_items WHERE signal_id=? ORDER BY rowid', (source['id'],)).fetchall()
        if not items or any(r['state'] != 'done' or not r['projected'] for r in items):
            return
        parts = self.report_chunks([self.detail(item, json.loads(item['evidence_json'])) for item in items], source['id'])
        with self.db:
            for destination in ('owner', 'discussion'):
                for i, text in enumerate(parts, 1):
                    key = f"sig015-test:{source['id']}:{destination}:{i}"
                    saved = self.db.execute('SELECT text FROM sig015_test_outbox WHERE outbox_key=?', (key,)).fetchone()
                    if saved and saved['text'] != text:
                        raise ValueError('Immutable report conflict')
                    self.db.execute('INSERT OR IGNORE INTO sig015_test_outbox(outbox_key,signal_id,destination,part,text,state) VALUES(?,?,?,?,?,?)',
                        (key, source['id'], destination, i, text, 'pending'))

    def validate_message(self, result, args, mid=None, *, sending=False):
        if not isinstance(result, dict):
            raise ValueError('Telegram response missing')
        message_id = result.get('message_id')
        if type(message_id) is not int or message_id <= 0 or (mid is not None and message_id != mid):
            raise ValueError('Telegram message id mismatch')
        if result.get('chat', {}).get('id') != args['chat_id'] or result.get('text') != args['text']:
            raise ValueError('Telegram text/destination mismatch')
        if sending and result.get('from', {}).get('is_bot') is not True:
            raise ValueError('Telegram sender mismatch')
        if args['chat_id'] == OWNER and result.get('message_thread_id') != TOPIC:
            raise ValueError('Telegram owner topic mismatch')
        if args['chat_id'] == DISCUSSION:
            parent = json.loads(args['reply_parameters'])['message_id']
            if result.get('reply_to_message', {}).get('message_id') != parent:
                raise ValueError('Telegram discussion parent mismatch')
        return message_id

    def discussion_independent(self, source):
        return False

    def deliver(self, source, *, stage_batch=None):
        # Identifiers are closed constants, never external SQL input. Stages are
        # independently ordered; uncertainty never releases an item claim.
        table = 'sig015_stage_outbox' if stage_batch is not None else 'sig015_test_outbox'
        scope = 'signal_id=? AND batch_id=?' if stage_batch is not None else 'signal_id=?'
        params = (source['id'], stage_batch) if stage_batch is not None else (source['id'],)
        rows = self.db.execute(f"SELECT * FROM {table} WHERE {scope} AND state='pending' ORDER BY CASE destination WHEN 'owner' THEN 0 ELSE 1 END,part", params).fetchall()
        for row in rows:
            if self.db.execute(f"SELECT 1 FROM {table} WHERE {scope} AND destination=? AND part<? AND state!='sent'", (*params, row['destination'], row['part'])).fetchone():
                continue
            if row['destination'] == 'discussion':
                if stage_batch is None and not self.discussion_independent(source) and self.db.execute("SELECT 1 FROM sig015_test_outbox WHERE signal_id=? AND destination='owner' AND state!='sent'", (source['id'],)).fetchone():
                    continue
                try:
                    parent = self.parent(source)
                except Exception:
                    parent = None
                if type(parent) is not int or parent <= 0:
                    continue
                if stage_batch is not None:
                    pinned = self.db.execute("SELECT DISTINCT parent_id FROM sig015_stage_outbox WHERE signal_id=? AND parent_id IS NOT NULL", (source['id'],)).fetchall()
                    if any(r[0] != parent for r in pinned):
                        continue
                chat = DISCUSSION
            else:
                parent, chat = None, OWNER
            args = dict(chat_id=chat, text=row['text'], disable_web_page_preview='true')
            if chat == OWNER:
                args['message_thread_id'] = TOPIC
            else:
                args['reply_parameters'] = js(dict(message_id=parent, allow_sending_without_reply=False))
            if utf16len(row['text']) > 3900:
                raise ValueError('Message over limit; never truncate')
            with self.db:
                changed = self.db.execute(f"UPDATE {table} SET state='sending',attempted_at=?,parent_id=? WHERE outbox_key=? AND state='pending'", (self.clock(), parent, row['outbox_key'])).rowcount
            if not changed:
                continue
            try:
                response = self.api('sendMessage', args)
                with self.db:
                    self.db.execute(f'UPDATE {table} SET response_json=? WHERE outbox_key=?', (js(response), row['outbox_key']))
                mid = self.validate_message(response, args, sending=True)
                try:
                    readback = self.api('editMessageText', dict(chat_id=chat, message_id=mid, text=row['text'], disable_web_page_preview='true'))
                    self.validate_message(readback, args, mid)
                except RuntimeError as exc:
                    if 'message is not modified' not in str(exc).lower():
                        raise
                    readback = dict(same_text_not_modified=True, message_id=mid)
                with self.db:
                    self.db.execute(f"UPDATE {table} SET state='sent',verified_at=?,readback_json=?,error=NULL WHERE outbox_key=?", (self.clock(), js(readback), row['outbox_key']))
                    self.registry.event(self.db, key=row['outbox_key'] + ':sent', kind='sig015_test_result_' + row['destination'],
                        payload=dict(response=response, readback=readback, readback_verified=True, source_post_id=source['message_id'], parent_id=parent),
                        sid=source['id'], at=self.clock(), chat=str(chat), mid=mid)
                    self.registry.add_link(self.db, str(chat), mid, source['id'], 'sig015_test_result')
            except Exception as exc:
                self.db.rollback()
                with self.db:
                    self.db.execute(f"UPDATE {table} SET state='uncertain',error=? WHERE outbox_key=?", (type(exc).__name__, row['outbox_key']))
                if row['destination']=='owner' and (stage_batch is not None or self.discussion_independent(source)):
                    continue
                break

    def cycle(self):
        if self.settings.get('enabled') is not True or self.settings.get('test_mode') is not True:
            return dict(guard='disabled')
        if stamp(self.clock()) < self.cutoff:
            return dict(guard='before_cutoff')
        for r in self.db.execute("SELECT * FROM signals WHERE type='SIG-015' AND chat_id=? AND historical=0 ORDER BY id", (str(CHANNEL),)).fetchall():
            source = dict(r)
            try:
                eligible = self.eligible(source)
            except (ValueError, TypeError):
                eligible = False
            if eligible:
                self.ingest(source)
        for r in self.db.execute('SELECT source_json FROM sig015_test_sources ORDER BY signal_id').fetchall():
            source = json.loads(r['source_json'])
            if not self.eligible(source):
                continue
            for item in self.db.execute('SELECT * FROM sig015_test_items WHERE signal_id=? ORDER BY rowid', (source['id'],)).fetchall():
                if item['state'] == 'pending':
                    evidence = self.inspect(dict(item), source)
                    with self.db:
                        self.db.execute("UPDATE sig015_test_items SET state='done',evidence_json=?,completed_at=? WHERE item_key=?", (js(evidence), self.clock(), item['item_key']))
                item = self.db.execute('SELECT * FROM sig015_test_items WHERE item_key=?', (item['item_key'],)).fetchone()
                if not item['projected']:
                    self.project(item)
            self.plan_report(source)
            self.deliver(source)
        return dict(items=self.db.execute('SELECT COUNT(*) FROM sig015_test_items').fetchone()[0],
                    outbox=dict(self.db.execute('SELECT state,COUNT(*) FROM sig015_test_outbox GROUP BY state')))


if __name__ == '__main__':
    from runtime import main
    raise SystemExit(main())

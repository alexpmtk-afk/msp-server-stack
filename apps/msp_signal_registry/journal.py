"""Passive canonical projection. No network calls or changes to legacy tables.

Call refresh only AFTER the legacy sync has committed, on a sqlite3.Row
connection. Files/catalog are read before BEGIN IMMEDIATE. The source content
is rechecked under that lock; a concurrent edit aborts the entire projection.
No original signals/subjects/actions/events/feedback/authorizations are written.

Schema: SUBJECT_COLUMNS and ACTION_COLUMNS are the ordered TEXT columns except
signal_id/action_id (INTEGER); composite primary keys are (signal_id,item_key)
and (action_id,item_key). canonical_projection_state stores key/value TEXT.
canonical_projection_history is append-only: id INTEGER PRIMARY KEY, projection,
row_key (JSON key tuple), prior_json, new_json, source_hash, observed_at (TEXT).
A missing side of a snapshot is SQL NULL, not the JSON literal null.

The journal view emits one row per current subject without actions, or one per
associated action. Unmatched actions are separate UNION ALL rows. No historical
signal classification/backfill occurs. Current signal text is authoritative;
stale catalog-derived legacy subjects are never promoted to current targets.

Stock amounts use {value,basis[,unit]} JSON. Reported baselines are not live
verification. verified means an archived independent live read corroborates the
matched job/target, at verified_at; it is NOT a new network read by refresh.
All other legacy results remain legacy_reported, regardless of original status.
structured_details.verification_at stays source evidence, not independent proof.
"""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
from typing import Any
from zoneinfo import ZoneInfo
import re
import sqlite3

PARSER_VERSION = 'canonical-journal-1'
VIEW_VERSION = '2'
DEFAULT_CATALOG = Path('/opt/mcp/data/msp/msp_data.sqlite3')
DEFAULT_RECEIPTS = Path('/home/hermes/.hermes/qrsite/stock-operations')

SUBJECT_COLUMNS = ('signal_id item_key entity_kind raw_token marketplace store_key cabinet_id sku '
                   'internal_article product_name campaign_id resolution_state source_ref source_hash '
                   'parser_version evidence_json observed_at').split()
ACTION_COLUMNS = ('action_id item_key signal_id subject_key external_job_id external_command_id '
                  'marketplace store_key sku internal_article product_name operation_kind metric '
                  'before_json after_json verification_state verified_at evidence_ref evidence_json '
                  'source_hash parser_version').split()
DDL = [
    'CREATE TABLE IF NOT EXISTS canonical_subjects (' + ','.join(
        k + (' INTEGER' if k == 'signal_id' else ' TEXT') for k in SUBJECT_COLUMNS
    ) + ', PRIMARY KEY(signal_id,item_key))',
    'CREATE TABLE IF NOT EXISTS canonical_action_items (' + ','.join(
        k + (' INTEGER' if k in ('action_id','signal_id') else ' TEXT') for k in ACTION_COLUMNS
    ) + ', PRIMARY KEY(action_id,item_key))',
    'CREATE TABLE IF NOT EXISTS canonical_projection_state (key TEXT PRIMARY KEY,value TEXT NOT NULL)',
    '''CREATE TABLE IF NOT EXISTS canonical_projection_history (
       id INTEGER PRIMARY KEY,projection TEXT NOT NULL,row_key TEXT NOT NULL,
       prior_json TEXT,new_json TEXT,source_hash TEXT NOT NULL,observed_at TEXT NOT NULL)''',
    '''CREATE VIEW IF NOT EXISTS v_unified_signal_journal AS
    SELECT s.id signal_id,s.type signal_type,s.received_at,s.source_url,cs.item_key subject_key,
           cs.entity_kind,cs.raw_token,cs.marketplace,cs.store_key,cs.sku,
           cs.internal_article,cs.product_name,cs.campaign_id,cs.resolution_state,
           ca.action_id,ca.operation_kind,ca.metric,ca.before_json,ca.after_json,
           ca.verification_state,ca.verified_at,ca.external_job_id,ca.external_command_id,
           a.status status,a.detail detail,ca.evidence_ref,
           COALESCE(ca.source_hash,cs.source_hash) source_hash,
           COALESCE(ca.evidence_json,cs.evidence_json) evidence_json,
           a.occurred_at,a.observed_at,a.source_key,a.job_id legacy_job_id
    FROM signals s LEFT JOIN canonical_subjects cs ON cs.signal_id=s.id
    LEFT JOIN canonical_action_items ca ON ca.signal_id=cs.signal_id AND ca.subject_key=cs.item_key
    LEFT JOIN actions a ON a.id=ca.action_id
    UNION ALL
    SELECT ca.signal_id,s.type,s.received_at,s.source_url,NULL,'product',a.offer_id,
           ca.marketplace,ca.store_key,ca.sku,ca.internal_article,ca.product_name,NULL,
           'unmatched_action',ca.action_id,ca.operation_kind,ca.metric,ca.before_json,
           ca.after_json,ca.verification_state,ca.verified_at,ca.external_job_id,
           ca.external_command_id,a.status,a.detail,ca.evidence_ref,ca.source_hash,ca.evidence_json,
           a.occurred_at,a.observed_at,a.source_key,a.job_id
    FROM canonical_action_items ca JOIN actions a ON a.id=ca.action_id
    LEFT JOIN signals s ON s.id=ca.signal_id WHERE ca.subject_key IS NULL'''
]


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _hash(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _now():
    return datetime.now(timezone.utc).isoformat()


def _rows(c, table):
    return [dict(r) for r in c.execute('SELECT * FROM ' + table)]


def _sources(c):
    return {t: _rows(c, t) for t in ('signals','subjects','actions')}


def _fingerprint(sources):
    return _hash({t: [{k: v for k, v in r.items() if k not in
                     ('observed_at','last_read_at','first_read_at')} for r in rows]
                  for t, rows in sources.items()})


def _catalog(path):
    if path is None:
        return []
    path = Path(path).resolve(strict=True)
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as c:
        c.row_factory = sqlite3.Row
        rows = _rows(c, 'product_listing')
        for row in rows:
            if row.get('marketplace') == 'oz':
                row['marketplace'] = 'ozon'
        return rows


def _resolve(item, catalog):
    if item['entity_kind'] != 'product':
        return item
    matches = []
    for row in catalog:
        if item['marketplace'] is not None and row['marketplace'] != item['marketplace']:
            continue
        if item['store_key'] is not None and row['store'] != item['store_key']:
            continue
        if item['sku'] is not None and str(row['marketplace_sku']) != item['sku']:
            continue
        if item['internal_article'] is not None and str(row['internal_article']).casefold() != item['internal_article'].casefold():
            continue
        if item['sku'] is None and item['internal_article'] is None:
            continue
        matches.append(row)
    unique = {_json({k: r.get(k) for k in ('marketplace','store','marketplace_sku','internal_article','product_name')}): r for r in matches}
    item['resolution_state'] = 'resolved' if len(unique) == 1 else 'ambiguous' if unique else 'unresolved'
    evidence = json.loads(item['evidence_json'])
    evidence['candidates'] = list(unique.values())
    item['evidence_json'] = _json(evidence)
    if len(unique) == 1:
        row = next(iter(unique.values()))
        for key, column in [('marketplace','marketplace'),('store_key','store'),('sku','marketplace_sku'),('internal_article','internal_article'),('product_name','product_name')]:
            if item[key] is None and row.get(column) is not None:
                item[key] = str(row[column])
    return item


def _tokens(signal):
    code, text = signal['type'], signal['text']
    if code == 'NEW-ARTICLES':
        snapshot = json.loads(signal.get('extra_json') or '{}').get('new_articles_snapshot', {})
        if snapshot.get('origin') == 'new_articles_authorized_adapter_v1':
            for item in snapshot.get('items', []):
                if (item.get('marketplace') not in ('wb', 'oz') or item.get('store') not in ('laser', 'novok', 'ultra')
                        or not isinstance(item.get('sku'), str) or not re.fullmatch('[0-9]+', item['sku'])
                        or not isinstance(item.get('article'), str) or not item['article']):
                    continue
                yield {'entity_kind': 'product', 'raw_token': item['article'],
                       'marketplace': 'ozon' if item['marketplace'] == 'oz' else 'wb',
                       'store_key': item['store'], 'sku': item['sku'], 'internal_article': item['article'],
                       'parser_version': 'new_articles_snapshot_v1',
                       'evidence_json': _json({'source_snapshot': snapshot})}
        return
    scoped = re.compile(r'(?<![\w])(?P<raw>(?P<market>oz|ozon|wb)_(?P<store>[^\s_]+)_(?P<value>[^\s,;]+))')
    if code in ('SIG-016','SIG-015','SIG-013','SIG-021','SIG-022'):
        for m in scoped.finditer(text):
            raw, value = m['raw'], m['value']
            item = {'raw_token':raw, 'entity_kind':'product',
                    'marketplace':{'oz':'ozon'}.get(m['market'],m['market']), 'store_key':m['store']}
            if code == 'SIG-016':
                item['internal_article'] = value
            elif code == 'SIG-015':
                parts = value.split('_',1)
                if not parts[0].isdigit():
                    continue
                item['sku'] = parts[0]
                if len(parts) == 2:
                    suffix = text[m.end():].split('\n',1)[0]
                    item['product_name'] = parts[1] + suffix
                    item['raw_token'] = raw + suffix
            elif code == 'SIG-013':
                parts = value.split('_')
                if len(parts) != 3 or not parts[0].isdigit():
                    continue
                item.update(sku=parts[0],internal_article=parts[1],evidence_json=_json({'visibility':parts[2]}))
            else:
                item.update(entity_kind='campaign',campaign_id=value if value.isdigit() else None,
                            evidence_json=_json({'raw_value':value}))
            yield item
    if code == 'SIG-002':
        for m in re.finditer(r'\(\s*(?:арт(?:икул)?\.?\s*[:№]?\s*)?(\d{5,15})\s*\)',text,re.I):
            yield {'entity_kind':'product','raw_token':m[0],'sku':m[1]}
    elif code == 'SIG-032':
        for m in re.finditer(r'^\s*[•*\-—]\s+([^\s,;]+)\s*$',text,re.M):
            yield {'entity_kind':'product','raw_token':m[1],'internal_article':m[1]}
    elif code in ('SIG-021','SIG-022') and not scoped.search(text):
        market = re.search(r'\bРК\s+(wb|oz|ozon)\b',text,re.I)
        for m in re.finditer(r'(?<!\w)(\d{4,})_([0-9]+(?:[.,][0-9]+)?)(?!\w)',text):
            yield {'entity_kind':'campaign','raw_token':m[0],'campaign_id':m[1],
                   'marketplace': {'oz':'ozon'}.get(market[1].lower(),market[1].lower()) if market else None,
                   'evidence_json':_json({'raw_value':m[2]})}
        for m in re.finditer(r'(?:ID\s*РК|РК\s*(?:ID|№)?|campaign_id)\s*[:=]?\s*(\d+)',text,re.I):
            yield {'entity_kind':'campaign','raw_token':m[0],'campaign_id':m[1],
                   'evidence_json':_json({'raw_value':m[1]})}


def _subjects(sources, catalog, observed):
    result = {}
    for s in sources['signals']:
        tokens = list(_tokens(s))
        # Old catalog-derived subjects fan out across stores and survive edits.
        # Only literal, still-present source tokens can supplement the parser.
        if s['type'] not in ('SIG-021','SIG-022'):
            for old in sources['subjects']:
                if old['signal_id'] != s['id'] or old['origin'] == 'product_listing':
                    continue
                key = old['kind']
                value = old['value']
                if key not in ('sku','internal_article') or not value:
                    continue
                if any(token.get('raw_token') == value for token in tokens):
                    continue  # Historical generic parser stored entire scoped tokens as articles.
                flags = re.I if key == 'internal_article' else 0
                if not re.search(r'(?<![\w.\-])'+re.escape(value)+r'(?![\w.\-])',s['text'],flags):
                    continue
                same = lambda token: (token.get(key) is not None and
                       (token[key].casefold() == value.casefold() if key == 'internal_article' else token[key] == value))
                if any(same(token) for token in tokens):
                    continue
                tokens.append({'entity_kind':'product','raw_token':value,key:value,
                               'marketplace':(old['marketplace'] or None) if s['type']=='SIG-033' and old['origin']=='sig033_source' else None,
                               'store_key':(old['store'] or None) if s['type']=='SIG-033' and old['origin']=='sig033_source' else None,
                               'evidence_json':_json({'legacy_subject_origin':old['origin'],
                                                   'scope_basis':'sig033_adapter_scope' if s['type']=='SIG-033' and old['origin']=='sig033_source' else 'literal_unscoped_source'})})
        if not tokens:
            tokens = [{'entity_kind':'raw','raw_token':s['text']}]
        for token in tokens:
            item: dict[str, Any] = {k:None for k in SUBJECT_COLUMNS}
            item.update(signal_id=s['id'],source_ref=s.get('source_url'),source_hash=_hash(s['text']),
                        parser_version=PARSER_VERSION,evidence_json='{}',observed_at=observed,
                        resolution_state='unresolved')
            item.update(token)
            if s['type']=='SIG-033' and item.get('sku'):
                scopes=set()
                for action in sources['actions']:
                    if action['signal_id']!=s['id'] or action['marketplace'] in ('','unknown') or not action['cabinet']:
                        continue
                    details=json.loads(action['evidence_json']).get('structured_details') or {}
                    if str(details.get('sku',''))==item['sku']:
                        scopes.add((action['marketplace'],CABINET_STORES.get(str(action['cabinet']),action['cabinet'])))
                if len(scopes)==1:
                    item['marketplace'],item['store_key']=next(iter(scopes))
            item['item_key'] = _hash(token)
            if item['entity_kind'] == 'campaign':
                item['resolution_state'] = 'identified' if item['campaign_id'] else 'unresolved'
            result[(s['id'],item['item_key'])] = _resolve(item,catalog)
    return list(result.values())


UUID_PATTERN = r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'
# Explicit, audited cabinet alias; never apply fuzzy/case-insensitive store matching.
CABINET_STORES = {'1':'ultra','2':'laser','3':'novok','laser':'laser','ultra':'ultra','novok':'novok',
                  'Лазер':'laser','Лазер мастер':'laser','Лазер-мастер':'laser',
                  'ИП Дмитриева':'ultra','ИП Дмитриева (ULTRA)':'ultra','ULTRA':'ultra',
                  'ИП Новокшенов':'novok'}


def _uuid(value):
    return value if isinstance(value,str) and re.fullmatch(UUID_PATTERN,value) else None


def _external_job(action, evidence, structured):
    for candidate in (structured.get('external_job_id'),evidence.get('job_id'),
                      evidence.get('structuredContent',{}).get('job_id'),action.get('job_id')):
        if _uuid(candidate):
            return candidate
    def strings(value):
        if isinstance(value,str):
            yield value
        elif isinstance(value,dict):
            for child in value.values():
                yield from strings(child)
        elif isinstance(value,list):
            for child in value:
                yield from strings(child)
    found = {m[1] for text in strings(evidence)
             for m in re.finditer(r'\bjob_id=(' + UUID_PATTERN + r')(?![\w-])',text)}
    return next(iter(found)) if len(found) == 1 else None


def _quantity(value, basis, unit=None):
    result = {'value':value,'basis':basis}
    if unit is not None:
        result['unit'] = unit
    return _json(result)


MAX_RECEIPTS = 1024
MAX_RECEIPT_BYTES = 2 * 1024 * 1024
MAX_RECEIPTS_BYTES = 32 * 1024 * 1024


def _receipts(root):
    if root is None:
        return []
    root = Path(root).resolve(strict=True)
    paths = sorted(root.glob('*.json'))
    if len(paths) > MAX_RECEIPTS:
        raise ValueError('Receipt file count limit exceeded: ' + str(root))
    result, total = [], 0
    for path in paths:
        # Fixed directory only, no paths supplied in action evidence, no symlinks.
        fd = os.open(path,os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd,'rb') as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_RECEIPT_BYTES:
                raise ValueError('Invalid or oversized receipt: ' + str(path))
            raw = f.read(MAX_RECEIPT_BYTES + 1)
        total += len(raw)
        if len(raw) > MAX_RECEIPT_BYTES or total > MAX_RECEIPTS_BYTES:
            raise ValueError('Receipt byte limit exceeded: ' + str(path))
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise ValueError('Invalid receipt JSON: ' + str(path)) from exc
        if not isinstance(data,dict):
            raise ValueError('Receipt must be an object: ' + str(path))
        result.append((str(path),data,_hash(data)))
    return result


def _verified_time(value, zone=None):
    if not isinstance(value,str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace('Z','+00:00'))
        if stamp.tzinfo is None:
            if not zone:
                return None
            stamp = stamp.replace(tzinfo=ZoneInfo(zone))
        return stamp.astimezone(timezone.utc).isoformat()
    except (ValueError,KeyError,TypeError):
        return None


def _receipt_matches_target(target, row):
    return (isinstance(target,dict) and row['marketplace'] is not None
            and target.get('marketplace') == row['marketplace'] and row['store_key'] is not None
            and CABINET_STORES.get(str(target.get('blockid')),str(target.get('blockid'))) == row['store_key']
            and row['internal_article'] is not None and isinstance(target.get('offer_id'),str)
            and target['offer_id'].casefold() == row['internal_article'].casefold())


def _stock_receipt(row, action, receipts):
    matches = []
    for ref, receipt, digest in receipts:
        args = receipt.get('arguments',receipt.get('args',{}))
        if not isinstance(args,dict):
            continue
        request = args.get('request_key')
        if not isinstance(request,str) or not request:
            continue
        local_key = receipt.get('local_operation_key')
        explicit_local = isinstance(local_key,str) and local_key == action['job_id'] and action['source_key'].endswith(':'+local_key)
        if request != action['job_id'] and not action['source_key'].endswith(':'+request) and not explicit_local:
            continue
        if not _receipt_matches_target(args,row):
            continue
        matches.append((ref,receipt,digest,args))
    if len(matches) != 1:
        if matches:
            evidence = json.loads(row['evidence_json'])
            evidence.update(receipt_matching_state='ambiguous',receipt_candidates=[r[0] for r in matches])
            row['evidence_json'] = _json(evidence)
        return
    ref,receipt,digest,args = matches[0]
    evidence = json.loads(row['evidence_json'])
    evidence['receipt'] = receipt
    evidence['receipt_hash'] = digest
    row['evidence_json'] = _json(evidence)
    row['evidence_ref'] = ref
    row['source_hash'] = _hash([row['source_hash'],digest])
    verification = receipt.get('verification') or {}
    status = verification.get('marketplaces_stock_job_status') or {}
    live = verification.get('marketplaces_stock_get') or {}
    response = receipt.get('response') or {}
    response = response.get('structuredContent',response)
    job = _uuid(status.get('job_id')) or _uuid(response.get('job_id'))
    if row['external_job_id'] is not None and row['external_job_id'] != job:
        evidence['receipt_error'] = 'job_id_mismatch'
        row['evidence_json'] = _json(evidence)
        return
    if job:
        row['external_job_id'] = job
    if not job or status.get('job_id') != job or status.get('request_key') != args['request_key']:
        return
    if response.get('job_id') not in (None,job) or response.get('request_key') not in (None,args['request_key']):
        return
    if not _receipt_matches_target(status.get('target'),row) or not _receipt_matches_target(live.get('target'),row):
        return
    warehouse = args.get('warehouse_id')
    result = status.get('result') or {}
    stock = live.get('live_stock') or {}
    quantity = stock.get('stock')
    checked = _verified_time(live.get('live_checked_at') or live.get('checked_at'),live.get('timezone'))
    if (warehouse is None or status['target'].get('warehouse_id') != warehouse
            or stock.get('warehouse_id') != warehouse or live.get('live_error')
            or (stock.get('sku') is not None and row['sku'] is not None and str(stock['sku']) != row['sku'])
            or status.get('status') != 'confirmed' or result.get('stock_confirmed') is not True
            or result.get('currently_matches') is not True or checked is None
            or isinstance(quantity,bool) or not isinstance(quantity,(int,float))
            or result.get('requested_stock') != quantity):
        return
    # result.before/after contain exception flags, never stock quantities.
    row['after_json'] = _quantity(quantity,'live_stock.stock')
    row['verification_state'] = 'verified'
    row['verified_at'] = checked


def _actions(sources, subjects, catalog, receipts):
    signals = {s['id']:s for s in sources['signals']}
    result = []
    for action in sources['actions']:
        evidence = json.loads(action['evidence_json'])
        if not isinstance(evidence,dict):
            raise ValueError('Action evidence must be a JSON object: ' + str(action['id']))
        structured = evidence.get('structured_details') or {}
        if not isinstance(structured,dict):
            raise ValueError('structured_details must be an object')
        code = signals.get(action['signal_id'],{}).get('type')
        price = code == 'SIG-002' or action['source_key'].startswith('price:')
        stock = code == 'SIG-016' or any(k in structured for k in ('stock_before','stock_after'))
        dimensions = code == 'SIG-032' or action['source_key'].startswith(('workflow:','direct:'))
        kind = 'price' if price else 'stock' if stock else 'visibility' if code == 'SIG-013' else 'dimensions' if dimensions else 'unknown'
        item: dict[str, Any] = {k:None for k in SUBJECT_COLUMNS}
        item.update(entity_kind='product',marketplace=action['marketplace'] or None,
                    store_key=CABINET_STORES.get(str(action['cabinet']),action['cabinet'] or None),
                    evidence_json='{}',resolution_state='unresolved')
        if code == 'SIG-033' and item['marketplace'] == 'unknown':
            item['marketplace'] = None
        if item['marketplace'] == 'oz':
            item['marketplace'] = 'ozon'
        if structured.get('sku') is not None:
            item['sku'] = str(structured['sku'])
        if price or code in ('SIG-013','SIG-015'):
            if item['sku'] is None:
                item['sku'] = action['offer_id'] or None
        elif stock or kind == 'dimensions':
            item['internal_article'] = action['offer_id'] or None
        item['product_name'] = structured.get('product_name')
        if code == 'NEW-ARTICLES':
            item['internal_article'] = action['offer_id'] or None
        _resolve(item,catalog)
        row: dict[str, Any] = {k:None for k in ACTION_COLUMNS}
        row.update(action_id=action['id'],item_key='target',signal_id=action['signal_id'],
                   external_job_id=None if price else _external_job(action,evidence,structured),
                   external_command_id=str(evidence['command_id']) if evidence.get('command_id') is not None else str(action['job_id']) if price else None,
                   operation_kind=kind,metric='stock' if stock else 'price' if price else None,
                   verification_state='legacy_reported',parser_version=PARSER_VERSION)
        for k in ('marketplace','store_key','sku','internal_article','product_name'):
            row[k] = item[k]
        for field, target in [('stock_before','before_json'),('stock_after','after_json')]:
            if field in structured and structured[field] is not None:
                row[target] = _quantity(structured[field],'reported',structured.get('unit'))
        if stock and row['before_json'] is None:
            m = re.search(r'(?<![\d.])(\d+(?:\.\d+)?)\s*(?:→|->)\s*(\d+(?:\.\d+)?)(?![\d.])',action['detail'])
            if m:
                row['before_json'] = _quantity(json.loads(m[1]),'reported')
                if row['after_json'] is None:
                    row['after_json'] = _quantity(json.loads(m[2]),'reported')
        candidates = [s for s in subjects if s['signal_id'] == action['signal_id']
                      and s['entity_kind'] == 'product' and row['marketplace'] is not None
                      and row['store_key'] is not None and s['marketplace'] == row['marketplace']
                      and s['store_key'] == row['store_key'] and s['resolution_state'] != 'ambiguous'
                      and ((row['sku'] is not None and row['sku'] == s['sku']) or
                           (row['internal_article'] is not None and s['internal_article'] is not None
                            and row['internal_article'].casefold() == s['internal_article'].casefold()))]
        if code == 'SIG-033':
            # This approved adapter has one immutable source/SKU key. A missing
            # catalog or previously unknown scope must not create a second row.
            candidates = [s for s in subjects if s['signal_id']==action['signal_id']
                          and s['entity_kind']=='product' and s['sku']==row['sku']
                          and (row['marketplace'] is None or s['marketplace']==row['marketplace'])
                          and (row['store_key'] is None or s['store_key']==row['store_key'])]
            row['operation_kind'], row['metric'] = 'minimum_price', 'min_price'
        if code == 'NEW-ARTICLES':
            row['operation_kind'], row['metric'], row['parser_version'] = 'duplicate_mapping', 'article_pair', 'new_articles_snapshot_v1'
            proof = evidence.get('evidence', {})
            if isinstance(proof, str):
                try:proof = json.loads(proof)
                except ValueError:proof = {}
            nomenclature=isinstance(proof,dict) and proof.get('operation')=='nomenclature'
            if nomenclature:row['operation_kind'],row['metric']='nomenclature_import','nomenclature_fields'
            if isinstance(proof, dict) and proof.get('verified') is True:
                pairs = proof.get('added', []) if action['status'] == 'updated' else proof.get('already', []) if action['status'] == 'already_equal' else []
                if nomenclature:
                    pair=next((p for p in pairs if str(p.get('sku'))==row['sku'] and p.get('article')==action['offer_id'] and ('ozon' if p.get('marketplace')=='oz' else p.get('marketplace'))==row['marketplace'] and p.get('store')==row['store_key']),None)
                else:
                    pair = next((p for p in pairs if p.get('duplicate') == action['offer_id'] and isinstance(p.get('base'), str)), None)
                verified_at = _verified_time(proof.get('verified_at'))
                if pair and verified_at:
                    row['after_json'] = _json(pair)
                    row['verification_state'], row['verified_at'] = 'sheet_readback', verified_at
        if len(candidates) == 1:
            row['subject_key'] = candidates[0]['item_key']
        row['evidence_json'] = _json({'source':evidence,'local_job_key':action['job_id'],
                                      'cabinet_id':action['cabinet'],'resolution':json.loads(item['evidence_json']),
                                      'resolution_state':item['resolution_state'],
                                      'subject_candidates':[s['item_key'] for s in candidates]})
        row['source_hash'] = _hash({k:v for k,v in action.items() if k != 'observed_at'})
        if stock:
            _stock_receipt(row,action,receipts)
        result.append(row)
    return result


def _insert(c, table, columns, row):
    c.execute('INSERT OR REPLACE INTO ' + table + '(' + ','.join(columns) + ') VALUES(' + ','.join('?' for _ in columns) + ')', [row[k] for k in columns])


def _reconcile(c, table, columns, incoming, key_columns, fingerprint, observed):
    def key(row):
        return tuple(row[k] for k in key_columns)

    def content(row):
        return {k:v for k,v in row.items() if k != 'observed_at'} if row else None

    old = {key(r):r for r in _rows(c,table)}
    new = {key(r):r for r in incoming}
    changes = 0
    for row_key in sorted(old.keys() | new.keys()):
        prior, current = old.get(row_key), new.get(row_key)
        if content(prior) == content(current):
            continue
        c.execute('INSERT INTO canonical_projection_history(projection,row_key,prior_json,new_json,source_hash,observed_at) VALUES(?,?,?,?,?,?)',
                  (table,_json(row_key),_json(prior) if prior else None,
                   _json(current) if current else None,fingerprint,observed))
        if current is None:
            c.execute('DELETE FROM ' + table + ' WHERE ' + ' AND '.join(k+'=?' for k in key_columns),row_key)
        else:
            _insert(c,table,columns,current)
        changes += 1
    return changes


def _current_card_mapping(subjects, sources):
    """Preserve independently verified SIG015 mapping over stale catalog display.

    This changes only projection metadata, not catalog, legacy actions or results.
    Bare article claims and mismatched target/card/SKU cannot override anything.
    """
    blocks={'laser':2,'novok':3,'ultra':1}
    signals={s['id']:s['type'] for s in sources['signals']}
    for action in sorted(sources['actions'],key=lambda r:(r.get('observed_at') or '',r['id'])):
        if signals.get(action['signal_id'])!='SIG-015' or action.get('status') not in ('updated','already_equal'):
            continue
        try:
            payload=json.loads(action['evidence_json']);evidence=payload.get('evidence',payload)
            proof=evidence['identity_resolution'];snapshot=proof['snapshot'];target=proof['current_card']['target'];cards=proof['current_card']['cards']
            if proof.get('rule')=='SIG015_SIGNAL_ITEM_REQUIRED_V1_20261127' and proof.get('source')=='full_master':
                master=proof.get('master_mapping',{})
                if (master.get('state')!='matched' or master.get('identity')!=snapshot.get('identity')
                    or master.get('book')!='102UCSV0KZ4zlA-D1siATWfnL_Jgf4XFMV1rO9ChqFGQ' or master.get('title')!='импорт цен'):
                    continue
                # Normalized proof for projection only, not a replacement of
                # the original absent/unknown filtered-source snapshot.
                snapshot=dict(state='matched',identity=master['identity'],values=[*master['identity'],master['internal_article']])
                proof_rule='SIG015_CURRENT_CARD_MAPPING_PREFLIGHT_V1_20261125'
            else:proof_rule=proof.get('rule')
            if proof_rule!='SIG015_CURRENT_CARD_MAPPING_PREFLIGHT_V1_20261125' or proof.get('state')!='confirmed' or snapshot.get('state')!='matched' or len(cards)!=1:
                continue
            market,store,sku=snapshot['identity'];values=snapshot['values'];card=cards[0];article=proof['query_article'];seller=proof['listing_article']
            if market!='wb' or store!=action['cabinet'] or action['marketplace']!='wb' or values[:3]!=[market,store,sku] or not isinstance(article,str) or article.casefold()!=values[3].casefold() or action['offer_id']!=article:
                continue
            if target.get('marketplace')!='wb' or target.get('blockid')!=blocks.get(store) or str(target.get('nmID'))!=sku or target.get('offer_id')!=seller or card.get('id') not in target.get('card_ids',[]) or card.get('blockid_id')!=blocks.get(store) or str(card.get('nmID'))!=sku or card.get('vendorCode')!=seller:
                continue
            for subject in subjects:
                if (subject['signal_id'],subject['marketplace'],subject['store_key'],subject['sku'])!=(action['signal_id'],market,store,sku):continue
                subject['internal_article']=article
                subject['product_name']=evidence.get('catalog',{}).get('product_name') or subject['product_name']
                subject['resolution_state']='resolved'
                archived=json.loads(subject['evidence_json']);archived['verified_mapping']=dict(action_id=action['id'],proof=proof)
                subject['evidence_json']=_json(archived)
        except (KeyError,TypeError,ValueError,AttributeError):
            continue


def refresh(c, catalog_path=DEFAULT_CATALOG, receipt_root=DEFAULT_RECEIPTS, export_root=None):
    """Return projection counts; own one short transaction, never commit caller work.

    catalog_path=None explicitly disables catalog enrichment. receipt_root=None
    disables receipt evidence. export_root must be None (export belongs to CLI).
    """
    if c.in_transaction:
        raise ValueError('Commit legacy sync before refresh')
    if c.row_factory is not sqlite3.Row:
        raise ValueError('sqlite3.Row row_factory is required')
    if export_root is not None:
        raise NotImplementedError('CSV export belongs to the read-only exporter')
    sources = _sources(c)
    fingerprint = _fingerprint(sources)
    catalog = _catalog(catalog_path)
    observed = _now()
    subjects = _subjects(sources, catalog, observed)
    _current_card_mapping(subjects,sources)
    receipts = _receipts(receipt_root)
    actions = _actions(sources,subjects,catalog,receipts)
    c.execute('BEGIN IMMEDIATE')
    try:
        if _fingerprint(_sources(c)) != fingerprint:
            raise RuntimeError('Concurrent source edit; retry refresh after sync commit')
        for statement in DDL:
            if statement.lstrip().startswith('CREATE VIEW'):
                version=c.execute("SELECT value FROM canonical_projection_state WHERE key='view_version'").fetchone()
                if version is None or version[0] != VIEW_VERSION:
                    c.execute('DROP VIEW IF EXISTS v_unified_signal_journal')
            c.execute(statement)
        changes = _reconcile(c,'canonical_subjects',SUBJECT_COLUMNS,subjects,
                             ('signal_id','item_key'),fingerprint,observed)
        changes += _reconcile(c,'canonical_action_items',ACTION_COLUMNS,actions,
                              ('action_id','item_key'),fingerprint,observed)
        for key, value in [('source_hash',fingerprint),('parser_version',PARSER_VERSION),('view_version',VIEW_VERSION)]:
            c.execute('INSERT INTO canonical_projection_state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE value != excluded.value',(key,value))
        c.commit()
    except BaseException:
        c.rollback()
        raise
    return {'subjects':len(subjects),'action_items':len(actions),'changes':changes}

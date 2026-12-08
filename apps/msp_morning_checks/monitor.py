"""Bounded read-only checks of the documented QRsite Marketplaces sections."""
from datetime import date, timedelta
import hashlib
import json
import re
import time

RULE = 'MSP_MORNING_MCP_CHECKS_V1_20261130'
# Reviewed names, not a dynamic execution of tools/list or descriptions.
SPECS = (
    ('Управление рекламными кампаниями WB', 'wb_campaign_status', {}),
    ('Остатки и исключения WB/Ozon', 'marketplaces_stock_exceptions_list',
     {'marketplace': 'wb', 'blockid': 3, 'limit': 1}),
    ('Остатки 1С', 'stocks_1c', {'blockid': 13, 'page_size': 1}),
    ('История остатков', 'stock_1c_history',
     {'offer_id': 'DON.0270', 'blockid': 13, 'page_size': 1}),
    ('Поиск компании', 'marketplaces_blocks', {'q': 'novok', 'page_size': 1}),
    ('Лента заказов wb', 'wb_orders', {'blockid': 3, 'page_size': 1}),
    ('Обновление цен WB и Ozon', 'marketplaces_prices_preview',
     {'marketplace': 'wb', 'blockid': 3, 'items': [
         {'sku': 2003687287, 'old_price': 1000, 'discount': 10, 'min_price': 800}]}),
    ('Обновление размеров и веса WB/Ozon', 'marketplaces_dimensions_preview',
     {'offer_id': 'DON.0270', 'length_cm': 25, 'width_cm': 15, 'height_cm': 5, 'weight_g': 350}),
    ('Решения Orgobot', 'orgobot_price_decisions_list', {'limit': 1}),
)
READ_TOOLS = frozenset(name for _, name, args in SPECS if args is not None)


def section_catalog():
    return [title for title, _, _ in SPECS]


def documented_sections(text):
    """Read only the documentation navigation, never operational links."""
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    start = lines.index('Маркетплейсы') + 1
    end = lines.index('ГЗП лазер', start)
    titles = lines[start:end]
    if not titles or len(titles) > 100 or len(set(titles)) != len(titles):
        raise ValueError('Invalid catalog navigation')
    return titles


def error_status(exc):
    # Never include arbitrary exception text or server content in receipts/messages.
    text = str(exc)
    hit = re.search(r'\bHTTP (\d{3})\b', text)
    code = int(hit.group(1)) if hit else None
    if code == 401:
        return 'AUTH_401'
    if code == 403:
        return 'ACCESS_403'
    if code == 429:
        return 'RATE_LIMIT_429'
    if code is not None:
        return 'HTTP_' + str(code)
    if isinstance(exc, TimeoutError):
        return 'TIMEOUT'
    if 'transport unavailable' in text:
        return 'TRANSPORT_UNAVAILABLE'
    if 'secret' in text.lower() or 'credential' in text.lower():
        return 'LOCAL_CREDENTIAL_SETUP'
    return 'LOCAL_OR_PROTOCOL_ERROR'


def validate_probe(schema, arguments):
    # Fail closed if validation support is missing or schema has drifted.
    import jsonschema
    jsonschema.validate(arguments, schema)


def method_error_status(payload):
    # Only explicit structured codes, never arbitrary server text or credentials.
    if isinstance(payload, dict):
        error = payload.get('error')
        sources = [error, payload] if isinstance(error, dict) else [payload]
        for source in sources:
            for key in ('http_status', 'http_status_code', 'status_code', 'code'):
                code = source.get(key)
                if type(code) is int and 400 <= code <= 599:
                    return error_status(RuntimeError('HTTP ' + str(code)))
    return 'METHOD_ERROR'


def outcome(result):
    if not isinstance(result, dict):
        return 'INVALID_RESPONSE'
    payload = result.get('structuredContent')
    if payload is None:
        texts = [x.get('text') for x in result.get('content', [])
                 if isinstance(x, dict) and x.get('type') == 'text']
        if len(texts) != 1:
            return 'METHOD_ERROR' if result.get('isError') else 'INVALID_RESPONSE'
        if not isinstance(texts[0], str):
            return 'INVALID_RESPONSE'
        try:
            payload = json.loads(texts[0])
        except (TypeError, ValueError):
            return 'METHOD_ERROR' if result.get('isError') else 'INVALID_RESPONSE'
    if result.get('isError'):
        return method_error_status(payload)
    if not isinstance(payload, (dict, list)):
        return 'INVALID_RESPONSE'
    if isinstance(payload, dict):
        if payload.get('error') or payload.get('success') is False:
            return method_error_status(payload)
        if payload.get('status') in ('needs_input', 'error', 'failed', 'blocked'):
            return method_error_status(payload)
    # A valid empty sample is an available read, NOT proof of fresh/full data.
    return 'READ_OK'


def check_block(reader, catalog, day, *, validate=validate_probe, clock=time.monotonic,
                budget_seconds=600):
    started = clock()
    result = {'rule_id': RULE, 'day': day, 'scope': 'MCP; not direct WB/Ozon cabinet API',
              'connection': {'status': 'NOT_CHECKED'}, 'sections': [], 'all_functional': False}
    for title in catalog:
        result['sections'].append({'title': title, 'status': 'NOT_CHECKED'})
    stage = 'initialize'
    try:
        reader.initialize()
        stage = 'tools/list'
        tools = reader.tools()
        if not isinstance(tools, list) or not all(isinstance(t, dict) and isinstance(t.get('name'), str) for t in tools):
            raise ValueError('Invalid tool inventory')
        if len({t['name'] for t in tools}) != len(tools):
            raise ValueError('Duplicate tool inventory')
        visible = {t['name']: t for t in tools}
        result['connection'] = {'status': 'OK', 'stage': stage, 'visible_tool_count': len(visible)}
    except Exception as exc:
        status = error_status(exc)
        result['connection'] = {'status': status, 'stage': stage}
        for row in result['sections']:
            row['reason'] = 'prerequisite:' + status
        return result
    mapping = {title: (name, args) for title, name, args in SPECS}
    mapping['Пауза рекламной кампании WB'] = ('wb_campaign_status', {})
    for row in result['sections']:
        title = row['title']
        if clock() - started >= budget_seconds:
            row.update(status='NOT_CHECKED', reason='TIME_BUDGET')
            continue
        if title not in mapping:
            row.update(status='NOT_CHECKED', reason='NEW_SECTION_NO_REVIEWED_PROBE')
            continue
        name, base_args = mapping[title]
        row['tool'] = name
        if name not in visible:
            row.update(status='TOOL_NOT_VISIBLE', reason='Token scope or server catalog; not a transport outage')
            continue
        if base_args is None:
            row.update(status='VISIBLE_ONLY', reason='Write-only operation; never pause a campaign for a test')
            continue
        if visible[name].get('annotations', {}).get('readOnlyHint') is False:
            row.update(status='NOT_CHECKED', reason='READ_ONLY_SCHEMA_CONTRADICTION')
            continue
        if name == 'wb_campaign_status' and (visible[name].get('annotations', {}).get('readOnlyHint') is not True or
                                            visible[name].get('annotations', {}).get('destructiveHint') is not False):
            row.update(status='NOT_CHECKED', reason='READ_ONLY_SCHEMA_CONTRADICTION')
            continue
        args = json.loads(json.dumps(base_args))
        if name == 'wb_campaign_status':
            try:
                args = reader.campaign_probe_arguments(day)
                row['campaign_id'] = args['campaign_id']
            except Exception:
                row.update(status='NOT_CHECKED', reason='CAMPAIGN_CANDIDATE_UNAVAILABLE')
                continue
        if name == 'stock_1c_history':
            yesterday = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
            args.update(date_from=yesterday, date_to=yesterday)
        try:
            validate(visible[name]['inputSchema'], args)
        except Exception:
            row.update(status='NOT_CHECKED', reason='SCHEMA_OR_VALIDATOR_UNAVAILABLE')
            continue
        row['started_offset_seconds'] = round(clock() - started, 3)
        try:
            response = reader.read(name, args)
            if name == 'wb_campaign_status' and response.get('_probe_not_checked'):
                row.update(status='NOT_CHECKED', reason=response['_probe_not_checked'])
            else:
                row['status'] = outcome(response)
            if name == 'wb_campaign_status':
                payload = response.get('structuredContent')
                if row['status'] == 'READ_OK' and (not isinstance(payload, dict) or
                        type(payload.get('campaign_id')) is not int or payload['campaign_id'] != args['campaign_id'] or
                        type(payload.get('blockid')) is not int or payload['blockid'] <= 0 or
                        type(payload.get('campaign_status_id')) is not int or payload['campaign_status_id'] < 1 or
                        not isinstance(payload.get('status_label'), str) or not payload['status_label'].strip() or
                        payload.get('status') not in ('active', 'paused', 'ready', 'completed')):
                    row['status'] = 'INVALID_RESPONSE'
                row['checked_at'] = response.get('_probe_checked_at')
                row['reused'] = bool(response.get('_probe_reused'))
            row['response_sha256'] = hashlib.sha256(json.dumps(response, sort_keys=True).encode()).hexdigest()
        except Exception as exc:
            row['status'] = error_status(exc)
        row['finished_offset_seconds'] = round(clock() - started, 3)
    result['all_functional'] = bool(result['sections']) and all(x['status'] == 'READ_OK' for x in result['sections'])
    return result

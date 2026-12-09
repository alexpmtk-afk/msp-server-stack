"""Pure, configuration-driven table metric presence checks. No transport or writes."""
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
import re
from zoneinfo import ZoneInfo


class InvalidSource(ValueError):
    pass


def positive(value):
    if value is None or isinstance(value, bool):
        return False
    try:
        number = Decimal(''.join(str(value).split()).replace(',', '.'))
        return number.is_finite() and number > 0
    except (InvalidOperation, ValueError):
        return False


def validate(config):
    if config.get('schema') != 1 or config.get('rule') != 'MSP_TABLE_METRIC_PRESENCE_V1':
        raise ValueError('CONFIG_SCHEMA')
    if config.get('destination') != {'chat_id': -1002485321031, 'thread_id': 1214}:
        raise ValueError('CONFIG_DESTINATION')
    sources = config.get('sources', [])
    if not sources or len({s['id'] for s in sources}) != len(sources):
        raise ValueError('CONFIG_SOURCE_IDS')
    for source in sources:
        if not re.fullmatch(r'[A-Za-z0-9_-]{20,100}', source['book']):
            raise ValueError('CONFIG_BOOK')
        if type(source['gid']) is not int or source['gid'] < 0 or not source['tab']:
            raise ValueError('CONFIG_TAB')
        if len(source['group_columns']) != 2 or len(set(source['group_columns'])) != 2:
            raise ValueError('CONFIG_GROUPS')
        scopes = source['scopes']
        keys = [(s['market'], s['shop']) for s in scopes]
        if not keys or len(set(keys)) != len(keys):
            raise ValueError('CONFIG_SCOPE_IDS')
        metrics = source['metrics']
        if not metrics or len({m['id'] for m in metrics}) != len(metrics):
            raise ValueError('CONFIG_METRIC_IDS')
        for metric in metrics:
            if not metric['field'] or type(metric['min_values']) is not int or metric['min_values'] < 1:
                raise ValueError('CONFIG_METRIC')
        labels = [source['label'], source['tab']]
        if 'freshness' in source:
            fresh = source['freshness']
            if (fresh.get('policy') != 'same_moscow_day' or fresh.get('timezone') != 'Europe/Moscow' or
                    fresh.get('locator') != 'last_nonempty_header_cell' or fresh.get('format') != 'DD-MM HH:MM' or
                    not re.fullmatch(r'[a-z0-9_]{1,60}', fresh.get('id', '')) or
                    fresh['id'] in {m['id'] for m in metrics}):
                raise ValueError('CONFIG_FRESHNESS')
            labels.append(fresh['label'])
        labels += [m['label'] for m in metrics]
        labels += [v for scope in scopes for v in (scope['market_name'], scope['shop_name'])]
        if any(not isinstance(s, str) or not s.strip() or len(s) > 160 or '\n' in s for s in labels):
            raise ValueError('CONFIG_LABEL')


def assess(source, rows):
    required = source['group_columns'] + [m['field'] for m in source['metrics']]
    if not rows or any(rows[0].count(name) != 1 for name in set(required)):
        raise InvalidSource('HEADER')
    header = rows[0]
    group_cols = [header.index(name) for name in source['group_columns']]
    metric_cols = {m['id']: header.index(m['field']) for m in source['metrics']}
    counts = Counter()
    group_rows = Counter()
    for row in rows[1:]:
        if len(row) <= max(group_cols):
            continue
        key = tuple(str(row[i]) for i in group_cols)
        group_rows[key] += 1
        for metric in source['metrics']:
            col = metric_cols[metric['id']]
            if len(row) > col and positive(row[col]):
                counts[(key, metric['id'])] += 1
    items = []
    for scope in source['scopes']:
        key = (scope['market'], scope['shop'])
        for metric in source['metrics']:
            count = counts[(key, metric['id'])]
            status = 'OK' if count >= metric['min_values'] else ('MISSING' if count == 0 else 'INSUFFICIENT')
            items.append({**scope, 'metric_id': metric['id'], 'field': metric['field'],
                          'label': metric['label'], 'minimum': metric['min_values'],
                          'count': count, 'group_rows': group_rows[key], 'status': status})
    return {'source_id': source['id'], 'label': source['label'], 'tab': source['tab'],
            'code': 'READ_OK', 'rows_read': len(rows) - 1, 'items': items}


def unknown_freshness(source):
    config = source['freshness']
    return {'id': config['id'], 'label': config['label'], 'policy': config['policy'],
            'timezone': config['timezone'], 'raw': None, 'column_1based': None,
            'day_month': None, 'time': None, 'expected_day_month': None,
            'year_in_source': False, 'checked_at': None, 'status': 'UNKNOWN'}


def freshness_value(source, raw, column, now):
    if now is None or now.utcoffset() is None:
        raise ValueError('FRESHNESS_CHECK_TIME')
    now = now.astimezone(ZoneInfo('Europe/Moscow'))
    result = unknown_freshness(source)
    result.update(raw=raw, column_1based=column, expected_day_month=now.strftime('%d-%m'),
                  checked_at=now.isoformat(), status='MISSING')
    if raw is None:
        return result
    if type(column) is not int or column < 1:
        raise ValueError('FRESHNESS_COLUMN')
    value = str(raw).strip()
    match = re.fullmatch(r'(?:🔄\s*)?([0-9]{2})-([0-9]{2})\s+([0-9]{2}):([0-9]{2})', value)
    if not match:
        if value.startswith('🔄') or re.match(r'[0-9]', value):
            result['status'] = 'INVALID'
        return result
    day, month, hour, minute = map(int, match.groups())
    try:
        # A leap calendar validates day/month without assigning a source year.
        datetime(2000, month, day, hour, minute)
    except ValueError:
        result['status'] = 'INVALID'
        return result
    result.update(day_month=f'{day:02d}-{month:02d}', time=f'{hour:02d}:{minute:02d}')
    if (day, month) != (now.day, now.month):
        result['status'] = 'NOT_TODAY'
    elif (hour, minute) > (now.hour, now.minute):
        result['status'] = 'FUTURE_TIME'
    else:
        result['status'] = 'OK'
    return result


def header_freshness(source, rows, now):
    cells = [(index + 1, value) for index, value in enumerate(rows[0] if rows else [])
             if value is not None and str(value).strip()]
    column, raw = cells[-1] if cells else (None, None)
    return freshness_value(source, raw, column, now)

"""Pure, configuration-driven table metric presence checks. No transport or writes."""
from collections import Counter
from decimal import Decimal, InvalidOperation
import re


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

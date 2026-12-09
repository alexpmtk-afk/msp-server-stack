"""Pure whole-column import presence. Never interprets absence as warehouse stock."""
from decimal import Decimal, InvalidOperation
import json
import re


def validate_source(source):
    metrics = source.get('metrics')
    if (source.get('value_rule') != 'nonzero_numeric' or 'freshness' in source or
            not isinstance(metrics, list) or not metrics):
        raise ValueError('CONFIG_COLUMN_PRESENCE')
    if len({m['id'] for m in metrics}) != len(metrics) or len({m['field'] for m in metrics}) != len(metrics):
        raise ValueError('CONFIG_COLUMN_METRICS')
    labels = [source.get('label'), source.get('tab')]
    for metric in metrics:
        if (not re.fullmatch(r'[a-z0-9_]{1,60}', metric.get('id', '')) or
                type(metric.get('min_values')) is not int or metric['min_values'] != 1):
            raise ValueError('CONFIG_COLUMN_METRIC')
        labels.extend([metric.get('field'), metric.get('label')])
    if any(not isinstance(s, str) or not s.strip() or len(s) > 160 or '\n' in s for s in labels):
        raise ValueError('CONFIG_LABEL')


def classification(value):
    if value is None or isinstance(value, str) and not value.strip():
        return 'blank'
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return 'invalid'
    try:
        number = Decimal(''.join(str(value).split()).replace(',', '.'))
        if not number.is_finite():
            return 'invalid'
        return 'zero' if number == 0 else 'nonzero'
    except (InvalidOperation, ValueError):
        return 'invalid'


def unknown_item(metric, reason):
    return {'metric_id': metric['id'], 'field': metric['field'], 'label': metric['label'],
            'minimum': metric['min_values'], 'count': None, 'stats': None,
            'column_1based': None, 'status': 'UNKNOWN', 'reason': reason}


def failure(source, code):
    return {'source_id': source['id'], 'label': source['label'], 'tab': source['tab'],
            'code': code, 'items': [unknown_item(m, code) for m in source['metrics']]}


def assess_evidence(source, evidence):
    json.dumps(evidence, allow_nan=False)
    header, values, count = evidence['header'], evidence['column_values'], evidence['row_count']
    ids = {m['id'] for m in source['metrics']}
    if (not isinstance(header, list) or not isinstance(values, dict) or set(values) != ids or
            type(count) is not int or count < 0):
        raise ValueError('COLUMN_EVIDENCE')
    items = []
    for metric in source['metrics']:
        cells = values[metric['id']]
        if header.count(metric['field']) != 1:
            if cells is not None:
                raise ValueError('COLUMN_HEADER_EVIDENCE')
            items.append(unknown_item(metric, 'HEADER'))
            continue
        if not isinstance(cells, list) or len(cells) != count:
            raise ValueError('COLUMN_VALUES')
        stats = {k: 0 for k in ('nonzero', 'zero', 'blank', 'invalid')}
        for value in cells:
            stats[classification(value)] += 1
        row = unknown_item(metric, None)
        row.update(count=stats['nonzero'], stats=stats,
                   column_1based=header.index(metric['field']) + 1,
                   status='OK' if stats['nonzero'] >= metric['min_values'] else 'MISSING')
        items.append(row)
    return {'source_id': source['id'], 'label': source['label'], 'tab': source['tab'],
            'code': 'READ_OK', 'rows_read': count, 'items': items, 'evidence': evidence}


def assess(source, rows):
    if not isinstance(rows, list) or not rows or any(not isinstance(row, list) for row in rows):
        raise ValueError('HEADER')
    header = rows[0]
    columns = {}
    for metric in source['metrics']:
        if header.count(metric['field']) != 1:
            columns[metric['id']] = None
        else:
            col = header.index(metric['field'])
            columns[metric['id']] = [row[col] if len(row) > col else None for row in rows[1:]]
    return assess_evidence(source, {'header': header, 'column_values': columns, 'row_count': len(rows) - 1})


def validate_result(source, result):
    try:
        wanted = (assess_evidence(source, result['evidence']) if result['code'] == 'READ_OK'
                  else failure(source, result['code']))
        if (json.dumps(result, sort_keys=True, allow_nan=False) !=
                json.dumps(wanted, sort_keys=True, allow_nan=False)):
            raise ValueError('COLUMN_RESULT')
    except (KeyError, TypeError):
        raise ValueError('COLUMN_RESULT') from None

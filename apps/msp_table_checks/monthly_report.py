"""Pure monthly Ozon report evidence; no I/O, credentials or calendar cache."""
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import json
import re
from zoneinfo import ZoneInfo

import period_value


def validate_source(source):
    if (source.get('scope_id') not in ('ultra', 'laser', 'novok') or
            source.get('tab') != 'OZ' + source.get('scope_id', '') or
            type(source.get('start_day')) is not int or source['start_day'] != 4 or
            source.get('timezone') != 'Europe/Moscow' or
            source.get('expected_month') != 'previous_calendar_month' or
            source.get('identity_fields') != ['market_article', 'Артикул'] or
            'freshness' in source):
        raise ValueError('CONFIG_MONTHLY_REPORT')
    for key in ('label', 'tab', 'scope_label'):
        value = source.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > 160 or '\n' in value:
            raise ValueError('CONFIG_LABEL')


def clock(source, now):
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError('MONTHLY_CHECK_TIME')
    return now.astimezone(ZoneInfo(source['timezone']))


def expected_month(source, now):
    local = clock(source, now)
    return (local.date().replace(day=1) - timedelta(days=1)).strftime('%Y-%m')


def due(source, now):
    return clock(source, now).day >= source['start_day']


def parse_month(value, locale=None):
    """The sole local extension is explicit MM.YY in the 2000–2099 context."""
    if isinstance(value, str):
        match = re.fullmatch(r'([0-9]{1,2})\s*\.\s*([0-9]{2})', value.strip())
        if match:
            value = f'{2000 + int(match[2])}-{int(match[1]):02d}'
    return period_value.month(value, locale=locale).strftime('%Y-%m')


def blank(value):
    return value is None or isinstance(value, str) and not value.strip()


def numeric(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        return False
    try:
        return Decimal(''.join(str(value).split()).replace(',', '.')).is_finite()
    except (InvalidOperation, ValueError):
        return False


def technical(value):
    match = re.fullmatch(r'(?:🔄\s*)?([0-9]{2})-([0-9]{2})\s+([0-9]{2}):([0-9]{2})',
                         str(value).strip())
    if not match:
        return False
    day, month, hour, minute = map(int, match.groups())
    try:
        datetime(2000, month, day, hour, minute)
        return True
    except ValueError:
        return False


def item(source, now):
    return {'scope_id': source['scope_id'], 'label': source['scope_label'],
            'expected_month': expected_month(source, now), 'checked_at': clock(source, now).isoformat(),
            'latest_month': None, 'latest_column_1based': None, 'stats': None,
            'status': 'UNKNOWN', 'reason': None}


def failure(source, code, now):
    row = item(source, now)
    if not due(source, now):
        code = 'NOT_DUE'
        row.update(status='NOT_DUE', reason='BEFORE_START_DAY')
    return {'source_id': source['id'], 'label': source['label'], 'tab': source['tab'],
            'code': code, 'items': [row]}


def month_columns(source, header, locale):
    """Preserve physical order; every non-identity non-technical header is material."""
    columns, unrecognized = [], []
    for index, value in enumerate(header):
        if blank(value) or value in source['identity_fields'] or technical(value):
            continue
        try:
            observed = parse_month(value, locale)
        except (ValueError, TypeError, OverflowError):
            unrecognized.append(index + 1)
        else:
            columns.append({'column_1based': index + 1, 'month': observed})
    return columns, unrecognized


def assess_evidence(source, evidence, now):
    # Reject corrupt/non-JSON transport values before the durable atomic write.
    json.dumps(evidence, allow_nan=False)
    header, locale = evidence['header'], evidence['locale']
    values, count = evidence['column_values'], evidence['row_count']
    if (not isinstance(header, list) or not isinstance(locale, str) or not locale.strip() or
            not isinstance(values, list) or type(count) is not int or count < 0 or
            any(header.count(name) != 1 for name in source['identity_fields'])):
        raise ValueError('MONTHLY_EVIDENCE')
    columns, unrecognized = month_columns(source, header, locale)
    if len(values) != (count if columns else 0):
        raise ValueError('MONTHLY_VALUES')
    row = item(source, now)
    stats = {'numeric': sum(numeric(v) for v in values),
             'blank': sum(blank(v) for v in values),
             'invalid': sum(not blank(v) and not numeric(v) for v in values), 'rows': len(values)}
    row.update(stats=stats, reason='STRUCTURE')
    if columns:
        latest = columns[-1]
        row.update(latest_month=latest['month'], latest_column_1based=latest['column_1based'])
        target_count = sum(c['month'] == row['expected_month'] for c in columns)
        if (unrecognized or any(c['month'] > row['expected_month'] for c in columns) or
                target_count > 1 or target_count == 1 and latest['month'] != row['expected_month']):
            pass  # An ambiguous structure is never a proven missing report.
        elif latest['month'] < row['expected_month']:
            row.update(status='MISSING', reason='NO_EXPECTED_COLUMN')
        elif stats['numeric']:
            row.update(status='OK', reason='NUMERIC_DATA')
        elif stats['invalid']:
            row.update(status='UNKNOWN', reason='DATA_ERRORS')
        else:
            row.update(status='MISSING', reason='NO_NUMERIC_DATA')
    return {'source_id': source['id'], 'label': source['label'], 'tab': source['tab'],
            'code': 'READ_OK', 'rows_read': count, 'items': [row],
            'columns': columns, 'unrecognized_columns': unrecognized, 'evidence': evidence}


def assess(source, rows, now, locale):
    if (not isinstance(rows, list) or not rows or any(not isinstance(r, list) for r in rows) or
            any(rows[0].count(name) != 1 for name in source['identity_fields'])):
        raise ValueError('HEADER')
    columns, _ = month_columns(source, rows[0], locale)
    column = columns[-1]['column_1based'] - 1 if columns else None
    # Retain only the measured column, not SKU identities or other financial cells.
    values = [r[column] if len(r) > column else None for r in rows[1:]] if column is not None else []
    evidence = {'header': rows[0], 'locale': locale, 'column_values': values, 'row_count': len(rows) - 1}
    return assess_evidence(source, evidence, now)


def validate_result(source, result, doc):
    rows = result.get('items')
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise ValueError('MONTHLY_COVERAGE')
    try:
        observed = datetime.fromisoformat(rows[0]['checked_at'])
        if (observed.utcoffset() is None or
                clock(source, observed).date().isoformat() != doc['day'] or
                observed < datetime.fromisoformat(doc['checked_at'])):
            raise ValueError('MONTHLY_OBSERVATION_TIME')
        is_due = due(source, observed)
        if (result['code'] == 'NOT_DUE') != (not is_due):
            raise ValueError('MONTHLY_DUE_STATUS')
        if result['code'] != 'READ_OK':
            wanted = failure(source, result['code'], observed)
        else:
            wanted = assess_evidence(source, result['evidence'], observed)
        # JSON distinguishes bools/floats from integers (Python equality does not).
        if (json.dumps(result, sort_keys=True, allow_nan=False) !=
                json.dumps(wanted, sort_keys=True, allow_nan=False)):
            raise ValueError('MONTHLY_RESULT')
    except (KeyError, TypeError, OverflowError):
        raise ValueError('MONTHLY_RESULT') from None

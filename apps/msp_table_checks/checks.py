"""Pure, configuration-driven table metric presence checks. No transport or writes."""
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import re
from zoneinfo import ZoneInfo
import monthly_report
import column_presence
import economy_reports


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
        if source.get('kind') == 'latest_date':
            validate_latest_source(source)
            continue
        if source.get('kind') == 'monthly_report':
            monthly_report.validate_source(source)
            continue
        if source.get('kind') == 'column_presence':
            column_presence.validate_source(source)
            continue
        if source.get('kind') == 'economy_reports':
            economy_reports.validate_source(source)
            continue
        if source.get('kind', 'presence') != 'presence':
            raise ValueError('CONFIG_KIND')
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


def validate_latest_source(source):
    if (source.get('date_field') != 'datedoc' or
            type(source.get('max_age_days')) is not int or source['max_age_days'] != 1 or
            source.get('timezone') != 'Europe/Moscow' or
            'group_field' not in source or source['group_field'] not in (None, 'nameblock') or
            'freshness' in source):
        raise ValueError('CONFIG_LATEST_DATE')
    scopes = source.get('scopes')
    if (not isinstance(scopes, list) or not scopes or
            any(not isinstance(s, dict) or not isinstance(s.get('id'), str) or
                not re.fullmatch(r'[a-z0-9_]{1,60}', s['id']) for s in scopes) or
            len({s['id'] for s in scopes}) != len(scopes)):
        raise ValueError('CONFIG_SCOPE_IDS')
    if source['group_field'] is None:
        if len(scopes) != 1 or scopes[0]['id'] != 'all':
            raise ValueError('CONFIG_SCOPE_IDS')
    else:
        values = [s.get('value') for s in scopes]
        if (any(not isinstance(v, str) or not v.strip() for v in values) or
                len({v.strip().casefold() for v in values}) != len(values)):
            raise ValueError('CONFIG_SCOPE_VALUES')
    labels = [source['label'], source['tab']] + [s.get('label') for s in scopes]
    if any(not isinstance(s, str) or not s.strip() or len(s) > 160 or '\n' in s for s in labels):
        raise ValueError('CONFIG_LABEL')


def parse_date(value):
    """Google numeric dates use the literal 1899-12-30 epoch, not UTC."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float, Decimal)):
        try:
            number = Decimal(str(value))
            if not number.is_finite() or number <= 0:
                return None
            return date(1899, 12, 30) + timedelta(days=int(number))
        except (InvalidOperation, ValueError, OverflowError):
            return None
    if not isinstance(value, str):
        return None
    value = value.strip()
    try:
        if re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
            return date.fromisoformat(value)
        if re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}'
                        r'(?::[0-9]{2}(?:\.[0-9]+)?)?(?:Z|[+-][0-9]{2}:[0-9]{2})?', value):
            observed = datetime.fromisoformat(value)
            if observed.utcoffset() is not None:
                observed = observed.astimezone(ZoneInfo('Europe/Moscow'))
            return observed.date()
        if re.fullmatch(r'[0-9]{2}\.[0-9]{2}\.[0-9]{4}(?: [0-9]{2}:[0-9]{2}(?::[0-9]{2})?)?', value):
            fmt = '%d.%m.%Y' + (' %H:%M:%S' if value.count(':') == 2 else
                                     ' %H:%M' if ':' in value else '')
            return datetime.strptime(value, fmt).date()
    except ValueError:
        pass
    return None


def latest_item(source, scope, latest=None, valid=None, invalid=None, group_rows=None, now=None):
    item = {'scope_id': scope['id'], 'label': scope['label'], 'latest_date': latest,
            'valid_dates': valid, 'invalid_dates': invalid, 'group_rows': group_rows,
            'checked_at': None, 'earliest_acceptable_date': None, 'status': 'UNKNOWN'}
    if now is None:
        return item
    if now.utcoffset() is None:
        raise ValueError('LATEST_CHECK_TIME')
    now = now.astimezone(ZoneInfo(source['timezone']))
    earliest = now.date() - timedelta(days=source['max_age_days'])
    item.update(checked_at=now.isoformat(), earliest_acceptable_date=earliest.isoformat())
    if latest is None:
        item['status'] = 'MISSING'
    else:
        observed = date.fromisoformat(latest)
        item['status'] = ('FUTURE' if observed > now.date() else 'OK' if observed >= earliest else
                          'UNKNOWN' if invalid else 'STALE')
    return item


def assess_latest(source, rows, now):
    required = [source['date_field']] + ([source['group_field']] if source['group_field'] else [])
    if (not isinstance(rows, list) or not rows or any(not isinstance(r, list) for r in rows) or
            any(rows[0].count(name) != 1 for name in required)):
        raise InvalidSource('HEADER')
    header = rows[0]
    date_col = header.index(source['date_field'])
    group_col = header.index(source['group_field']) if source['group_field'] else None
    stats = {s['id']: {'latest': None, 'valid': 0, 'invalid': 0, 'rows': 0} for s in source['scopes']}
    groups = {s['value'].strip().casefold(): s['id'] for s in source['scopes']} if group_col is not None else {}
    data_rows = [r for r in rows[1:] if any(v is not None and str(v).strip() for v in r)]
    for row in data_rows:
        key = ('all' if group_col is None else
               groups.get(str(row[group_col]).strip().casefold()) if len(row) > group_col else None)
        if key not in stats:
            continue
        stat = stats[key]
        stat['rows'] += 1
        value = parse_date(row[date_col] if len(row) > date_col else None)
        if value is None:
            stat['invalid'] += 1
        else:
            stat['valid'] += 1
            stat['latest'] = max(stat['latest'], value) if stat['latest'] else value
    items = []
    for scope in source['scopes']:
        stat = stats[scope['id']]
        latest = stat['latest'].isoformat() if stat['latest'] else None
        items.append(latest_item(source, scope, latest, stat['valid'], stat['invalid'], stat['rows'], now))
    return {'source_id': source['id'], 'label': source['label'], 'tab': source['tab'],
            'code': 'READ_OK', 'rows_read': len(data_rows), 'items': items}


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

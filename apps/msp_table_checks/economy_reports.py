"""Economy report timestamps: server refresh is not report freshness; no money I/O."""
from datetime import datetime
import json
import re
from zoneinfo import ZoneInfo

FIELDS = ['мп', 'производство', 'начисления']
NAMES = {'daily': 'Ежедневные детализации', 'seller_summary': 'Сводный по продавцу', 'economy': 'Экономика магазина'}
STAMP = r'([0-9]{2})-([0-9]{2})\s+([0-9]{2}):([0-9]{2})'


def norm(value):
    return ' '.join(str(value).casefold().split())


def validate_source(source):
    policy = source.get('article_policy')
    if policy not in (None, 'current_rows_v1'):
        raise ValueError('CONFIG_ECONOMY_ARTICLE_POLICY')
    if (source.get('market') not in ('wb', 'oz') or source.get('shop') not in ('ultra', 'laser', 'novok') or
            source.get('tab') != 'storeeco_' + source['market'] + '_' + source['shop'] or
            source.get('timezone') != 'Europe/Moscow' or source.get('identity_fields') != FIELDS or
            'freshness' in source):
        raise ValueError('CONFIG_ECONOMY')
    reports = source.get('reports')
    expected = {'daily', 'seller_summary'} if source['market'] == 'wb' else {'economy'}
    if not isinstance(reports, list) or len(reports) != len(expected) or {r['id'] for r in reports} != expected:
        raise ValueError('CONFIG_ECONOMY_REPORTS')
    labels = [source.get('label'), source.get('shop_name')]
    articles = []
    for report in reports:
        if norm(report.get('name')) != norm(NAMES[report['id']]):
            raise ValueError('CONFIG_ECONOMY_REPORT_NAME')
        labels += [report.get('name'), report.get('label')]
        if policy == 'current_rows_v1':
            if 'articles' in report:
                raise ValueError('CONFIG_ECONOMY_FIXED_ARTICLES')
        else:
            # Only historical snapshots retain the original inventory contract.
            if not isinstance(report.get('articles'), list) or not report['articles']:
                raise ValueError('CONFIG_ECONOMY_ARTICLES')
            labels += report['articles']
            articles += [norm(a) for a in report['articles']]
    if len(articles) != len(set(articles)):
        raise ValueError('CONFIG_ECONOMY_ARTICLES')
    if any(not isinstance(s, str) or not s.strip() or len(s) > 160 or '\n' in s for s in labels):
        raise ValueError('CONFIG_LABEL')


def timestamp(raw, now):
    result = {'raw': raw, 'day_month': None, 'time': None, 'year_in_source': False, 'status': 'UNKNOWN'}
    if not isinstance(raw, str):
        return result
    match = re.fullmatch(STAMP, raw.strip())
    if not match:
        return result
    day, month, hour, minute = map(int, match.groups())
    try:
        datetime(2000, month, day, hour, minute)
    except ValueError:
        return result
    result.update(day_month=f'{day:02d}-{month:02d}', time=f'{hour:02d}:{minute:02d}')
    result['status'] = ('NOT_TODAY' if (day, month) != (now.day, now.month) else
                        'FUTURE_TIME' if (hour, minute) > (now.hour, now.minute) else 'OK')
    return result


def stamp_column(header):
    indices = [i for i, v in enumerate(header) if isinstance(v, str) and
               (v.strip().startswith('🔄') or re.fullmatch(STAMP, v.strip()))]
    return indices[0] if len(indices) == 1 else None


def local(now):
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError('ECONOMY_CHECK_TIME')
    return now.astimezone(ZoneInfo('Europe/Moscow'))


def failure(source, code, now):
    now = local(now)
    return {'source_id': source['id'], 'label': source['label'], 'tab': source['tab'],
            'code': code, 'checked_at': now.isoformat(), 'server': timestamp(None, now),
            'items': [{'report_id': r['id'], 'label': r['label'], 'status': 'UNKNOWN', 'report_status': 'UNKNOWN', 'articles': []}
                      for r in source['reports']]}


def report_stamp(raw, name, now):
    text = norm(raw) if isinstance(raw, str) else ''
    # Match the date immediately belonging to this named report; weekly never substitutes daily.
    pattern = STAMP + r'\s+' + re.escape(norm(name)) + r'(?=$|\s|🗓|⏺)'
    found = list(re.finditer(pattern, text))
    return timestamp(found[0].group(0)[:found[0].group(0).find(' ' + norm(name))], now) if len(found) == 1 else timestamp(None, now)


def assess_evidence(source, evidence, now):
    now = local(now)
    json.dumps(evidence, allow_nan=False)
    header, rows = evidence['header'], evidence['rows']
    if not isinstance(header, list) or not isinstance(rows, list) or any(header.count(f) != 1 for f in FIELDS):
        raise ValueError('ECONOMY_EVIDENCE')
    col = stamp_column(header)
    raw_server = header[col].strip().removeprefix('🔄').strip() if col is not None else None
    result = failure(source, 'READ_OK', now)
    result.update(server=timestamp(raw_server, now), column_1based=col + 1 if col is not None else None,
                  rows_read=len(rows), evidence=evidence)
    if source.get('article_policy') == 'current_rows_v1':
        return assess_current_rows(source, result, rows, col, now)
    by_article = {}
    structural = False
    known = {norm(a) for report in source['reports'] for a in report['articles']}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {'market', 'shop', 'article', 'stamp'}:
            raise ValueError('ECONOMY_ROW')
        key = norm(row['article'])
        if norm(row['market']) != source['market'] or norm(row['shop']) != source['shop'] or key not in known:
            structural = True
        by_article.setdefault(key, []).append(row)
    for configured, item in zip(source['reports'], result['items']):
        measured = []
        for article in configured['articles']:
            matches = by_article.get(norm(article), [])
            raw = matches[0]['stamp'] if len(matches) == 1 and col is not None else None
            measured.append({'article': article, **report_stamp(raw, configured['name'], now)})
        statuses = [v['status'] for v in measured]
        state = ('UNKNOWN' if structural or 'UNKNOWN' in statuses else
                 'FUTURE_TIME' if 'FUTURE_TIME' in statuses else
                 'NOT_TODAY' if 'NOT_TODAY' in statuses else 'OK')
        combined = [state, result['server']['status']]
        effective = next((s for s in ('UNKNOWN', 'FUTURE_TIME', 'NOT_TODAY') if s in combined), 'OK')
        item.update(status=effective, report_status=state, articles=measured)
    return result


def assess_current_rows(source, result, rows, col, now):
    """Classify every current row by its report, never by an article inventory."""
    measured = {r['id']: [] for r in source['reports']}
    structural = False
    for row in rows:
        if not isinstance(row, dict) or set(row) != {'market', 'shop', 'article', 'stamp'}:
            raise ValueError('ECONOMY_ROW')
        if (norm(row['market']) != source['market'] or norm(row['shop']) != source['shop'] or
                not isinstance(row['article'], str) or not row['article'].strip()):
            structural = True
        text = norm(row['stamp']) if isinstance(row['stamp'], str) else ''
        reports = [r for r in source['reports'] if re.search(
            re.escape(norm(r['name'])) + r'(?=$|\s|🗓|⏺)', text)]
        if not reports and source['market'] == 'wb' and 'еженедельные детализации' in text:
            # A weekly-only row still cannot prove the required daily report.
            reports = [r for r in source['reports'] if r['id'] == 'daily']
        if not reports:
            structural = True
        for report in reports:
            value = report_stamp(row['stamp'] if col is not None else None, report['name'], now)
            measured[report['id']].append({'article': row['article'], **value})
    for item in result['items']:
        articles = measured[item['report_id']]
        statuses = [a['status'] for a in articles]
        state = ('UNKNOWN' if structural or not articles or 'UNKNOWN' in statuses else
                 'FUTURE_TIME' if 'FUTURE_TIME' in statuses else
                 'NOT_TODAY' if 'NOT_TODAY' in statuses else 'OK')
        effective = next((s for s in ('UNKNOWN', 'FUTURE_TIME', 'NOT_TODAY')
                          if s in (state, result['server']['status'])), 'OK')
        item.update(status=effective, report_status=state, articles=articles)
    return result


def assess(source, rows, now):
    if not isinstance(rows, list) or not rows or any(not isinstance(r, list) for r in rows) or any(rows[0].count(f) != 1 for f in FIELDS):
        raise ValueError('HEADER')
    header = rows[0]
    positions = [header.index(f) for f in FIELDS]
    col = stamp_column(header)
    projected = []
    for row in rows[1:]:
        if not any(v is not None and str(v).strip() for v in row):
            continue
        values = [row[i] if len(row) > i else None for i in positions]
        projected.append(dict(zip(('market', 'shop', 'article', 'stamp'),
                                  values + [row[col] if col is not None and len(row) > col else None])))
    return assess_evidence(source, {'header': header, 'rows': projected}, now)


def validate_result(source, result, doc):
    try:
        now = datetime.fromisoformat(result['checked_at'])
        if local(now).date().isoformat() != doc['day'] or now < datetime.fromisoformat(doc['checked_at']):
            raise ValueError('ECONOMY_OBSERVATION_TIME')
        wanted = (assess_evidence(source, result['evidence'], now) if result['code'] == 'READ_OK'
                  else failure(source, result['code'], now))
        if json.dumps(result, sort_keys=True, allow_nan=False) != json.dumps(wanted, sort_keys=True, allow_nan=False):
            raise ValueError('ECONOMY_RESULT')
    except (KeyError, TypeError):
        raise ValueError('ECONOMY_RESULT') from None


def render_lines(source, result):
    market = 'Wildberries' if source['market'] == 'wb' else 'Ozon'
    prefix = market + ' — ' + source['shop_name'] + ' — '
    bad = [r for r in result['items'] if r['report_status'] != 'OK']
    if source['market'] == 'oz':
        if bad:
            reason = ('дата отчёта не сегодняшняя' if bad[0]['report_status'] == 'NOT_TODAY'
                      else 'не удалось подтвердить дату отчёта')
            return [prefix + reason]
    else:
        if bad:
            return [prefix + r['label'] + ': ' + ('дата отчёта не сегодняшняя' if r['report_status'] == 'NOT_TODAY'
                    else 'не удалось подтвердить дату отчёта') for r in bad]
    if result['server']['status'] != 'OK':
        return [prefix + ('не обновлено на сервере' if result['server']['status'] == 'NOT_TODAY'
                          else 'не удалось подтвердить обновление на сервере')]
    return []

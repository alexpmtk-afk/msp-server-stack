"""Daily table checks: read-only Google, durable results, problem-only delivery; no LLM."""
import argparse
import contextlib
from datetime import datetime, timedelta
import fcntl
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import checks
import monthly_report
import column_presence
import economy_reports

ROOT = Path('/home/hermes/.local/share/msp/table-checks')
MSK = ZoneInfo('Europe/Moscow')
REASONS = {
    'HEADER': 'нет ожидаемых столбцов или заголовки неоднозначны',
    'TAB': 'нужная вкладка не найдена или переименована',
    'AUTH': 'не удалось выполнить авторизацию для чтения; данные не проверены',
    'HTTP_401': 'авторизация Google отклонена; данные не проверены',
    'HTTP_403': 'нет доступа к таблице; данные не проверены',
    'HTTP_404': 'таблица недоступна или не найдена; данные не проверены',
    'HTTP_429': 'лимит чтения Google; данные не проверены',
    'READ': 'не удалось прочитать таблицу; данные не проверены',
    'INTERRUPTED': 'проверка прервалась; наличие данных не установлено',
}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     allow_nan=False).encode()).hexdigest()


def atomic(path, value):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.check-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(value, stream, ensure_ascii=False, allow_nan=False)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def helper(key):
    pins = json.loads((Path(__file__).parent / 'integrations.json').read_text())
    entry = pins[key]
    path = Path(entry['path'])
    if hashlib.sha256(path.read_bytes()).hexdigest() != entry['sha256']:
        raise ValueError('HELPER_DRIFT')
    spec = importlib.util.spec_from_file_location('_table_check_' + key, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('REDIRECT_FORBIDDEN')


def reader():
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        token = helper('google').auth()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    def get(path, params):
        if not path.startswith('/v4/spreadsheets/') or '..' in path:
            raise ValueError('READ_SCOPE')
        request = urllib.request.Request('https://sheets.googleapis.com' + path + '?' +
                                        urllib.parse.urlencode(params),
                                        headers={'Authorization': 'Bearer ' + token}, method='GET')
        with opener.open(request, timeout=25) as response:
            raw = response.read(20_000_001)
            if len(raw) > 20_000_000:
                raise ValueError('RESPONSE_TOO_LARGE')
            return json.loads(raw)
    return get


def failed(source, code, now=None):
    if source.get('kind') == 'economy_reports':
        return economy_reports.failure(source, code if code in REASONS else 'READ', now or datetime.now(MSK))
    if source.get('kind') == 'column_presence':
        return column_presence.failure(source, code if code in REASONS else 'READ')
    if source.get('kind') == 'monthly_report':
        return monthly_report.failure(source, code if code in REASONS else 'READ', now or datetime.now(MSK))
    if source.get('kind') == 'latest_date':
        return {'source_id': source['id'], 'label': source['label'], 'tab': source['tab'],
                'code': code if code in REASONS else 'READ',
                'items': [checks.latest_item(source, scope) for scope in source['scopes']]}
    result = {'source_id': source['id'], 'label': source['label'], 'tab': source['tab'],
            'code': code if code in REASONS else 'READ',
            'items': [{**scope, 'metric_id': metric['id'], 'field': metric['field'],
                       'label': metric['label'], 'minimum': metric['min_values'],
                       'count': None, 'group_rows': None, 'status': 'UNKNOWN'}
                      for scope in source['scopes'] for metric in source['metrics']]}
    if 'freshness' in source:
        result['freshness'] = checks.unknown_freshness(source)
    return result


def read_source(source, get, now=None):
    if source.get('kind') == 'monthly_report' and not monthly_report.due(source, now or datetime.now(MSK)):
        return monthly_report.failure(source, 'NOT_DUE', now or datetime.now(MSK))
    base = '/v4/spreadsheets/' + source['book']
    fields = 'spreadsheetId,sheets(properties(sheetId,title))'
    if source.get('kind') == 'monthly_report':
        fields += ',properties(locale)'
    meta = get(base, {'fields': fields})
    if meta.get('spreadsheetId') != source['book']:
        raise checks.InvalidSource('TAB')
    matches = [s['properties']['title'] for s in meta.get('sheets', [])
               if s['properties']['sheetId'] == source['gid']]
    if matches != [source['tab']]:
        raise checks.InvalidSource('TAB')
    locale = None
    if source.get('kind') == 'monthly_report':
        locale = meta.get('properties', {}).get('locale')
        if not isinstance(locale, str) or not locale.strip():
            raise checks.InvalidSource('READ')
    area = "'" + source['tab'].replace("'", "''") + "'"
    data = get(base + '/values/' + urllib.parse.quote(area, safe=''),
               {'valueRenderOption': 'UNFORMATTED_VALUE'})
    rows = data.get('values', [])
    try:
        if source.get('kind') == 'economy_reports':
            result = economy_reports.assess(source, rows, now or datetime.now(MSK))
        elif source.get('kind') == 'column_presence':
            result = column_presence.assess(source, rows)
        elif source.get('kind') == 'monthly_report':
            result = monthly_report.assess(source, rows, now or datetime.now(MSK), locale)
        elif source.get('kind') == 'latest_date':
            result = checks.assess_latest(source, rows, now or datetime.now(MSK))
        else:
            result = checks.assess(source, rows)
    except checks.InvalidSource as error:
        result = failed(source, str(error))
    if 'freshness' in source:
        result['freshness'] = checks.header_freshness(source, rows, now or datetime.now(MSK))
    return result


def collect(path, config, factory=reader, now=None):
    checks.validate(config)
    fixed_clock = now is not None
    now = now or datetime.now(MSK)
    if path.exists():
        saved = json.loads(path.read_text())
        if saved['day'] != now.astimezone(MSK).date().isoformat():
            raise ValueError('CACHED_REPORT_DATE')
        if saved['stage'] != 'COMPLETE':
            saved.update(stage='COMPLETE', interrupted=True)
            atomic(path, saved)
        validate_document(saved)
        return saved
    doc = {'rule': config['rule'], 'day': now.astimezone(MSK).date().isoformat(), 'checked_at': now.isoformat(),
           'stage': 'STARTED', 'registry': config,
           'sources': [failed(s, 'INTERRUPTED', now) for s in config['sources']]}
    atomic(path, doc)
    try:
        active = any(s.get('kind') != 'monthly_report' or monthly_report.due(s, now)
                     for s in config['sources'])
        get = factory() if active else None
    except (Exception, SystemExit):
        doc['sources'] = [failed(s, 'AUTH', now) for s in config['sources']]
    else:
        for index, source in enumerate(config['sources']):
            try:
                result = read_source(source, get, now if fixed_clock else None)
            except checks.InvalidSource as error:
                result = failed(source, str(error), now)
            except urllib.error.HTTPError as error:
                result = failed(source, 'HTTP_' + str(error.code), now)
                error.close()
            except Exception:
                result = failed(source, 'READ', now)
            doc['sources'][index] = result
            atomic(path, doc)
    doc.update(stage='COMPLETE', finished_at=datetime.now(MSK).isoformat())
    validate_document(doc)
    atomic(path, doc)
    return doc


def validate_latest_result(source, result, doc):
    scopes = {s['id']: s for s in source['scopes']}
    items = result.get('items')
    if (not isinstance(items, list) or len(items) != len(scopes) or
            any(not isinstance(r, dict) for r in items) or
            {r.get('scope_id') for r in items} != set(scopes)):
        raise ValueError('LATEST_COVERAGE')
    if 'freshness' in result:
        raise ValueError('UNEXPECTED_FRESHNESS')
    if result['code'] != 'READ_OK':
        if result['code'] not in REASONS or any(
                row != checks.latest_item(source, scopes[row['scope_id']]) for row in items):
            raise ValueError('LATEST_SOURCE_FAILURE')
        return
    rows_read = result.get('rows_read')
    if type(rows_read) is not int or rows_read < 0:
        raise ValueError('LATEST_ROWS')
    total_rows = 0
    for row in items:
        scope = scopes[row['scope_id']]
        counts = [row.get(k) for k in ('valid_dates', 'invalid_dates', 'group_rows')]
        if any(type(v) is not int or v < 0 for v in counts):
            raise ValueError('LATEST_COUNTS')
        valid, invalid, group_rows = counts
        if valid + invalid != group_rows or group_rows > rows_read:
            raise ValueError('LATEST_COUNTS')
        total_rows += group_rows
        latest = row.get('latest_date')
        parsed_latest = checks.parse_date(latest)
        if ((valid == 0) != (latest is None) or
                (latest is not None and (not isinstance(latest, str) or
                 parsed_latest is None or parsed_latest.isoformat() != latest))):
            raise ValueError('LATEST_DATE')
        try:
            observed_at = datetime.fromisoformat(row['checked_at'])
        except (KeyError, TypeError, ValueError):
            raise ValueError('LATEST_OBSERVATION_TIME') from None
        if (observed_at.utcoffset() is None or
                observed_at.astimezone(MSK).date().isoformat() != doc['day'] or
                observed_at < datetime.fromisoformat(doc['checked_at'])):
            raise ValueError('LATEST_OBSERVATION_TIME')
        wanted = checks.latest_item(source, scope, latest, valid, invalid, group_rows, observed_at)
        if row != wanted:
            raise ValueError('LATEST_STATUS')
    if total_rows > rows_read or (source['group_field'] is None and total_rows != rows_read):
        raise ValueError('LATEST_ROWS')


def validate_document(doc):
    checks.validate(doc['registry'])
    if doc['rule'] != doc['registry']['rule'] or doc['stage'] != 'COMPLETE':
        raise ValueError('INCOMPLETE_REPORT')
    if datetime.fromisoformat(doc['checked_at']).astimezone(MSK).date().isoformat() != doc['day']:
        raise ValueError('REPORT_DATE')
    expected = {s['id']: s for s in doc['registry']['sources']}
    if len(doc['sources']) != len(expected) or {s['source_id'] for s in doc['sources']} != set(expected):
        raise ValueError('SOURCE_COVERAGE')
    for result in doc['sources']:
        source = expected[result['source_id']]
        if result['label'] != source['label'] or result['tab'] != source['tab']:
            raise ValueError('SOURCE_IDENTITY')
        if source.get('kind') == 'economy_reports':
            if result.get('code') not in (*REASONS, 'READ_OK'):
                raise ValueError('ECONOMY_SOURCE_CODE')
            economy_reports.validate_result(source, result, doc)
            continue
        if source.get('kind') == 'column_presence':
            if result.get('code') not in (*REASONS, 'READ_OK'):
                raise ValueError('COLUMN_SOURCE_CODE')
            column_presence.validate_result(source, result)
            continue
        if source.get('kind') == 'monthly_report':
            if result.get('code') not in (*REASONS, 'READ_OK', 'NOT_DUE'):
                raise ValueError('MONTHLY_SOURCE_CODE')
            monthly_report.validate_result(source, result, doc)
            continue
        if source.get('kind') == 'latest_date':
            validate_latest_result(source, result, doc)
            continue
        if 'freshness' in source:
            fresh = result.get('freshness')
            if not isinstance(fresh, dict):
                raise ValueError('FRESHNESS_COVERAGE')
            if result['code'] in ('READ_OK', 'HEADER') and fresh.get('status') != 'UNKNOWN':
                observed_at = datetime.fromisoformat(fresh['checked_at'])
                if (observed_at.astimezone(MSK).date().isoformat() != doc['day'] or
                        observed_at < datetime.fromisoformat(doc['checked_at'])):
                    raise ValueError('FRESHNESS_OBSERVATION_TIME')
                expected_fresh = checks.freshness_value(source, fresh['raw'], fresh['column_1based'],
                                                        observed_at)
            else:
                expected_fresh = checks.unknown_freshness(source)
                if result['code'] == 'READ_OK':
                    raise ValueError('FRESHNESS_UNCHECKED')
            if fresh != expected_fresh:
                raise ValueError('FRESHNESS_STATUS')
        elif 'freshness' in result:
            raise ValueError('UNEXPECTED_FRESHNESS')
        keys = {(s['market'], s['shop'], m['id']): (s, m)
                for s in source['scopes'] for m in source['metrics']}
        observed = {(r['market'], r['shop'], r['metric_id']) for r in result['items']}
        if len(result['items']) != len(keys) or observed != set(keys):
            raise ValueError('METRIC_COVERAGE')
        for row in result['items']:
            scope, metric = keys[(row['market'], row['shop'], row['metric_id'])]
            count = row['count']
            if result['code'] != 'READ_OK':
                if (result['code'] not in REASONS or row['status'] != 'UNKNOWN' or
                        count is not None or row['minimum'] != metric['min_values'] or
                        row['field'] != metric['field'] or row['label'] != metric['label'] or
                        any(row[k] != scope[k] for k in ('market_name', 'shop_name'))):
                    raise ValueError('INVALID_SOURCE_FAILURE')
                continue
            if type(count) is not int or count < 0:
                raise ValueError('INVALID_COUNT')
            wanted = 'OK' if count >= metric['min_values'] else ('MISSING' if count == 0 else 'INSUFFICIENT')
            if (row['status'] != wanted or row['minimum'] != metric['min_values'] or
                    row['field'] != metric['field'] or row['label'] != metric['label'] or
                    any(row[k] != scope[k] for k in ('market_name', 'shop_name'))):
                raise ValueError('METRIC_STATUS')


def render(doc, max_units=3800):
    validate_document(doc)
    date = datetime.fromisoformat(doc['checked_at']).astimezone(MSK).strftime('%d.%m.%Y %H:%M МСК')
    header = 'Проверка таблиц\n' + date
    blocks = []
    compact_spp = doc['registry'].get('spp_message_format') == 'compact_v1'
    spp_lines = []
    monthly_lines = []
    economy_lines = []
    monthly_ids = {s['id'] for s in doc['registry']['sources'] if s.get('kind') == 'monthly_report'}
    latest_ids = {s['id'] for s in doc['registry']['sources'] if s.get('kind') == 'latest_date'}
    for source in doc['sources']:
        title = '«' + source['label'] + '»'
        configured = next(s for s in doc['registry']['sources'] if s['id'] == source['source_id'])
        if configured.get('kind') == 'economy_reports':
            economy_lines.extend(economy_reports.render_lines(configured, source))
            continue
        if configured.get('kind') == 'column_presence':
            lines = []
            for row in source['items']:
                if row['status'] == 'OK':
                    continue
                if source['code'] != 'READ_OK':
                    reason = 'не удалось проверить таблицу'
                elif row['status'] == 'UNKNOWN':
                    reason = 'не удалось проверить столбец'
                elif row['stats']['zero'] and not row['stats']['invalid']:
                    reason = 'в таблице только нули'
                else:
                    reason = 'в таблице нет ненулевых числовых данных'
                lines.append(row['label'] + ' — ' + reason)
            if lines:
                blocks.append(source['label'] + '\n' + '\n'.join(lines))
            continue
        if source['source_id'] in monthly_ids:
            row = source['items'][0]
            if row['status'] not in ('OK', 'NOT_DUE'):
                period = row['expected_month'][5:7] + '.' + row['expected_month'][:4]
                reason = 'не получен за ' if row['status'] == 'MISSING' else 'не удалось проверить отчёт за '
                monthly_lines.append(row['label'] + ' — ' + reason + period)
            continue
        if source['source_id'] in latest_ids:
            for row in source['items']:
                if row['status'] == 'OK':
                    continue
                if compact_spp and source['source_id'] in ('wb_spp', 'oz_spp'):
                    latest = (datetime.fromisoformat(row['latest_date']).strftime('%d.%m.%Y')
                              if row['latest_date'] else 'не установлена')
                    market = 'Wildberries' if source['source_id'] == 'wb_spp' else 'Ozon'
                    label = market if source['source_id'] == 'wb_spp' else market + ' — ' + row['label']
                    spp_lines.append(label + ' — последняя дата обновления: ' + latest)
                    continue
                if source['code'] != 'READ_OK':
                    reason = REASONS[source['code']]
                else:
                    reason = {'STALE': 'найденная максимальная дата устарела',
                              'FUTURE': 'найдена будущая дата; свежесть не подтверждена',
                              'MISSING': 'даты не найдены',
                              'UNKNOWN': 'есть нераспознанные даты; свежесть не проверена'}[row['status']]
                latest = row['latest_date'] or 'не установлена'
                earliest = row['earliest_acceptable_date'] or (
                    datetime.fromisoformat(doc['checked_at']).astimezone(MSK).date() -
                    timedelta(days=1)).isoformat()
                blocks.append(title + '\n⚠️ ' + row['label'] + ' — ' + reason +
                              '; максимальная дата: ' + latest +
                              '; допустимая дата: от ' + earliest + ' до ' + doc['day'] + ' по Москве.')
            continue
        fresh = source.get('freshness')
        if fresh and fresh['status'] not in ('OK', 'UNKNOWN'):
            reasons = {'MISSING': 'метка обновления в конце первой строки не найдена',
                       'INVALID': 'не удалось распознать дату обновления: ожидается ДД-ММ ЧЧ:ММ',
                       'NOT_TODAY': 'дата обновления не сегодняшняя',
                       'FUTURE_TIME': 'время обновления находится в будущем; свежесть не подтверждена'}
            detail = reasons[fresh['status']]
            if fresh['day_month'] is not None:
                detail += '; последняя отметка: ' + fresh['day_month'] + ' ' + fresh['time']
            detail += '; требуется дата ' + fresh['expected_day_month'] + ' по Москве.'
            blocks.append(title + '\n❌ ' + fresh['label'] + ' — ' + detail)
        if source['code'] != 'READ_OK':
            blocks.append(title + '\n⚠️ ' + REASONS[source['code']])
            continue
        for row in source['items']:
            if row['status'] == 'OK':
                continue
            reason = 'нет данных' if row['count'] == 0 else (
                'недостаточно данных: ' + str(row['count']) + ', требуется хотя бы ' + str(row['minimum']))
            blocks.append(title + '\n❌ ' + row['market_name'] + ' → ' + row['shop_name'] +
                          ' — ' + row['label'] + ': ' + reason + '.')
    if spp_lines:
        blocks.append('Скидка постоянного покупателя\n' + '\n'.join(spp_lines))
    if monthly_lines:
        blocks.append('Финансовый отчёт Ozon\n' + '\n'.join(monthly_lines))
    if economy_lines:
        blocks.append('Экономика маркетплейсов\n' + '\n'.join(economy_lines))
    if not blocks:
        return []
    chunks = []
    current = header
    for block in blocks:
        proposed = current + '\n\n' + block
        if len(proposed.encode('utf-16-le')) // 2 > max_units:
            if current == header:
                raise ValueError('REPORT_BLOCK_TOO_LONG')
            chunks.append(current)
            current = header + '\n\n' + block
            if len(current.encode('utf-16-le')) // 2 > max_units:
                raise ValueError('REPORT_BLOCK_TOO_LONG')
        else:
            current = proposed
    chunks.append(current)
    return chunks


def notify(path, doc, api=None):
    texts = render(doc)
    signature = digest(doc)
    target = doc['registry']['destination']
    if path.exists():
        previous = json.loads(path.read_text())
        if previous['source_sha256'] != signature or previous['destination'] != target:
            raise ValueError('DELIVERY_SOURCE_MISMATCH')
        return previous
    entry = {'day': doc['day'], 'destination': target, 'source_sha256': signature,
             'status': 'PREPARED' if texts else 'SILENT_OK',
             'parts': [{'text': text, 'status': 'PREPARED'} for text in texts]}
    atomic(path, entry)
    if not texts:
        return entry
    api = api or helper('telegram').api
    for part in entry['parts']:
        part['status'] = 'SENDING'
        entry['status'] = 'SENDING'
        atomic(path, entry)
        try:
            payload = {'chat_id': target['chat_id'], 'message_thread_id': target['thread_id'],
                       'text': part['text'], 'disable_web_page_preview': True,
                       'disable_notification': False}
            answer = api('sendMessage', payload)
            mid = answer.get('message_id')
            def matches(message):
                return (type(mid) is int and message.get('message_id') == mid and
                        message.get('chat', {}).get('id') == target['chat_id'] and
                        message.get('message_thread_id') == target['thread_id'] and
                        message.get('text') == part['text'])
            if not matches(answer):
                raise ValueError('DELIVERY_IDENTITY')
            part.update(status='ACCEPTED', message_id=mid)
            atomic(path, entry)
            try:
                confirmed = matches(api('editMessageText', {'chat_id': target['chat_id'],
                                                           'message_id': mid, 'text': part['text']}))
            except RuntimeError as error:
                confirmed = 'message is not modified' in str(error).lower()
            part.update(status='SENT' if confirmed else 'UNCERTAIN', content_readback=confirmed)
            if not confirmed:
                raise ValueError('READBACK_UNCONFIRMED')
        except Exception as error:
            part.update(status='UNCERTAIN', error_type=type(error).__name__)
            entry['status'] = 'UNCERTAIN'
            atomic(path, entry)
            return entry
        atomic(path, entry)
    entry['status'] = 'SENT'
    atomic(path, entry)
    return entry


def verify(root=ROOT, day=None):
    day = day or datetime.now(MSK).date().isoformat()
    doc = json.loads((root / 'runs' / (day + '.json')).read_text())
    entry = json.loads((root / 'deliveries' / (day + '.json')).read_text())
    validate_document(doc)
    texts = render(doc)
    if (doc['day'] != day or entry['day'] != day or entry['source_sha256'] != digest(doc) or
            entry['destination'] != doc['registry']['destination']):
        raise ValueError('DAY_RECEIPT_MISMATCH')
    if texts:
        if (entry['status'] != 'SENT' or [p['text'] for p in entry['parts']] != texts or
                any(p['status'] != 'SENT' or not p.get('content_readback') for p in entry['parts'])):
            raise ValueError('DELIVERY_NOT_VERIFIED')
    elif entry['status'] != 'SILENT_OK' or entry['parts']:
        raise ValueError('SILENCE_NOT_VERIFIED')
    return {'verified': True, 'day': day, 'status': entry['status'],
            'metrics': sum(len(s['items']) + ('freshness' in s) for s in doc['sources']), 'messages': len(texts)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['run', 'collect', 'verify'])
    parser.add_argument('--state', type=Path, default=ROOT)
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == 'verify':
        print(json.dumps(verify(args.state), ensure_ascii=False))
        return 0
    now = datetime.now(MSK)
    if now.strftime('%H:%M') < '08:30':
        print('{"status":"BEFORE_WINDOW"}')
        return 0
    args.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (args.state / 'worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        day = now.date().isoformat()
        config = json.loads((Path(__file__).parent / 'registry.json').read_text())
        doc = collect(args.state / 'runs' / (day + '.json'), config)
        if args.action == 'collect':
            print(json.dumps({'day': day, 'sources': doc['sources']}, ensure_ascii=False))
            return 0
        notify(args.state / 'deliveries' / (day + '.json'), doc)
        print(json.dumps(verify(args.state, day), ensure_ascii=False))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        print(json.dumps({'status': 'BLOCKED', 'error_type': type(error).__name__}))
        raise SystemExit(1)

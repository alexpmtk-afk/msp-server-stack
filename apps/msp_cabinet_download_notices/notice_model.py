"""Pure status-only projection of the existing daily loader's published results."""
from datetime import date, timedelta
import hashlib
import json

WB = ('wb_dmitrieva', 'wb_laser_master', 'wb_novokshenov')
OZ = ('ozon_dmitrieva', 'ozon_laser_master', 'ozon_novokshenov')
NAMES = {'dmitrieva': 'ИП Дмитриева', 'laser_master': 'Лазер-мастер', 'novokshenov': 'ИП Новокшенов'}
STATES = {'VERIFIED', 'HOLD', 'WAITING_NEXT_RUN', 'WAITING_NEXT_DAY',
          'UNCONFIRMED', 'WAITING_DATA', 'PENDING', 'IN_FLIGHT'}


def canonical_day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError('Invalid source date')
    return value


def current_items(report):
    kind = report.get('kind')
    if kind not in ('daily', 'weekly'):
        raise ValueError('Unknown result kind')
    day = canonical_day(report['day'])
    end_day = date.fromisoformat(day)
    if kind == 'weekly' and end_day.weekday() != 6:
        raise ValueError('Weekly end must be Sunday')
    cabinets = WB if kind == 'weekly' else WB + OZ
    expected_start = (end_day - timedelta(days=6)).isoformat() if kind == 'weekly' else day
    rows = {}
    seen = set()
    for row in report['items']:
        cab = row['cabinet']
        start, end = canonical_day(row['start']), canonical_day(row['end'])
        key = cab, start, end
        valid_period = (start == end if kind == 'daily' else
                        date.fromisoformat(end).weekday() == 6 and
                        (date.fromisoformat(end) - date.fromisoformat(start)).days == 6)
        if cab not in cabinets or row['status'] not in STATES or not valid_period or end > day or key in seen:
            raise ValueError('Source cabinet/date/state mismatch')
        if type(row.get('attempts', 0)) is not int or row.get('attempts', 0) < 0:
            raise ValueError('Invalid source attempt count')
        if type(row.get('covered_weekly', False)) is not bool:
            raise ValueError('Invalid coverage marker')
        if kind == 'weekly' and row.get('covered_weekly'):
            raise ValueError('Daily replacement marker in weekly result')
        seen.add(key)
        if start == expected_start and end == day:
            rows[cab] = row
    if set(rows) != set(cabinets):
        raise ValueError('Incomplete cabinet source snapshot')
    return [rows[cab] for cab in cabinets]


def ready(report):
    return all(row['status'] not in ('WAITING_DATA', 'PENDING', 'IN_FLIGHT') for row in current_items(report))


def row_text(row):
    name = NAMES[row['cabinet'].split('_', 1)[1]]
    status, code = row['status'], row.get('error_code')
    if status == 'VERIFIED' and row.get('published_missing'):
        return '⚠️ ' + name + ' — сводка противоречива: отмечена нескачанная опубликованная часть отчёта.'
    if status == 'VERIFIED':
        return ('⚠️ ' + name + ' — данные в недельном отчёте; дневной отдельно не скачан.'
                if row.get('covered_weekly') else '✅ ' + name)
    if status == 'UNCONFIRMED':
        return '⚪ ' + name + ' — результат скачивания не подтверждён.'
    if code in ('UNKNOWN_NETWORK_OUTCOME_NO_REPLAY', 'UNKNOWN_HTTP_OUTCOME_NO_REPLAY'):
        return '⚠️ ' + name + ' — исход запроса неизвестен; повтор заблокирован до сверки.'
    if status in ('WAITING_NEXT_RUN', 'WAITING_NEXT_DAY'):
        reason = 'отчёт не получен после ' + str(row.get('attempts', 0)) + ' проверок.'
    else:
        reasons = {
            'TECHNICAL_BUDGET_EXHAUSTED': 'исчерпан лимит технических запросов.',
            'TECHNICAL_DEPENDENCY_RETRIES_EXHAUSTED': 'зависимость сервера не восстановилась после проверок.',
            'LOCAL_VALIDATION_ERROR': 'полученный отчёт не прошёл проверку данных.',
            'PERMANENT_HTTP_401': 'HTTP 401: авторизация отклонена.',
            'PERMANENT_HTTP_403': 'HTTP 403: доступ к отчётам запрещён.',
        }
        http = row.get('http_status')
        reason = reasons.get(code, 'технический сбой; точная причина не установлена.')
        if type(http) is int and 400 <= http <= 599:
            context = {401: 'авторизация отклонена.', 403: 'доступ к отчётам запрещён.',
                       429: 'лимит запросов маркетплейса.'}.get(http, 'ошибка ответа маркетплейса.')
            reason = 'HTTP ' + str(http) + ': ' + context
    if row.get('published_missing'):
        reason += ' Не скачана опубликованная часть отчёта.'
    return '❌ ' + name + ' — ' + reason


def render(report, *, update=False):
    rows = current_items(report)
    if not ready(report):
        raise ValueError('Download processing is still pending')
    end = date.fromisoformat(report['day'])
    if report['kind'] == 'weekly':
        title = ('Еженедельные отчёты Wildberries за ' + (end - timedelta(days=6)).strftime('%d.%m.%Y')
                 + '–' + end.strftime('%d.%m.%Y'))
        lines = [('Обновление: ' if update else '') + title, '']
        lines.extend(row_text(row) for row in rows)
        text = '\n'.join(lines)
        if len(text.encode('utf-16-le')) // 2 > 3900:
            raise ValueError('Weekly status report too long; never truncate')
        return text
    title = 'Ежедневные отчёты за ' + end.strftime('%d.%m.%Y')
    lines = [('Обновление: ' if update else '') + title]
    for title, cabinets in (('Wildberries', WB), ('Ozon', OZ)):
        lines += ['', title]
        lines.extend(row_text(row) for row in rows if row['cabinet'] in cabinets)
    text = '\n'.join(lines)
    if len(text.encode('utf-16-le')) // 2 > 3900:
        raise ValueError('Status report too long; never truncate')
    return text


def signature(report):
    rows = [(r['cabinet'], row_text(r)) for r in current_items(report)]
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()

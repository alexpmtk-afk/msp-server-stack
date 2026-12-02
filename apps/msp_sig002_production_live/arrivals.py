"""SIG002_AGREEMENT_DAY_STOCK_V1_20261120: readonly 1C control after 10 MSK."""
from datetime import datetime, date, timedelta
from decimal import Decimal, InvalidOperation
import json
from zoneinfo import ZoneInfo

MOSCOW = ZoneInfo('Europe/Moscow')
RULE = 'SIG002_AGREEMENT_DAY_STOCK_V1_20261120'


def number(value):
    if value is None or isinstance(value, bool):
        raise ValueError('Количество не получено')
    q = Decimal(str(value))
    if not q.is_finite() or q < 0:
        raise ValueError('Количество некорректно')
    return q


def fmt(value):
    return format(number(value), 'f').rstrip('0').rstrip('.') if '.' in format(number(value), 'f') else str(value)


def schedule(engine, case):
    from engine import connect, dumps
    if ((case.get('result') or {}).get('outcome') != 'confirmed'
            or not case.get('agreed_date') or not case.get('agreed_quantity')):
        return
    now = datetime.fromtimestamp(engine.clock(), MOSCOW)
    if case['agreed_date'] < now.date().isoformat():
        return
    data = {'rule': RULE, 'agreed_date': case['agreed_date'], 'quantity': case['agreed_quantity'],
            'responder': case.get('responder'), 'response': case['result'], 'local_time': '10:01',
            'timezone': 'Europe/Moscow', 'price_execution': False}
    with connect(engine.path) as db:
        existing = db.execute('SELECT 1 FROM arrival_checks WHERE case_id=?', (case['id'],)).fetchone()
    if existing:
        return
    engine._record(case, 'arrival_scheduled', data)
    with connect(engine.path) as db:
        db.execute('INSERT OR IGNORE INTO arrival_checks VALUES(?,?,?,?,0)',
                   (case['id'], case['agreed_date'], dumps(data), 'pending'))


def inspect(raw, article, block, now):
    current = raw['current']
    rows = current.get('results', [])
    if (current.get('ost_type') != '1c' or current.get('aggregate') is not False
            or current.get('next_arguments') is not None or current.get('count') != 1 or len(rows) != 1):
        raise ValueError('1С: нет единственной полной строки; отсутствие строки не равно нулю')
    row = rows[0]
    if row.get('blockid') != block or row.get('offer_id') != article:
        raise ValueError('1С: не совпадают компания или артикул')
    if row.get('date_ost') != now.date().isoformat() or current.get('date') != now.date().isoformat():
        raise ValueError('1С: строка не относится к дню текущей проверки')
    actual = number(row.get('quantity'))
    times = [x.get('updated_at') for x in current.get('stock_actuality', []) if x.get('blockid') == block]
    if len(times) != 1 or not times[0]:
        raise ValueError('1С: неизвестно время обновления')
    updated = datetime.fromisoformat(times[0].replace('Z', '+00:00'))
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=MOSCOW)
    age = (now - updated).total_seconds()
    fresh = (-60 <= age <= 1800 and updated.astimezone(MOSCOW).date() == now.date()
             and updated.astimezone(MOSCOW).hour >= 10)
    result = {'quantity': str(actual), 'updated_at': updated.isoformat(), 'fresh': fresh,
              'blockid': block, 'read_at': now.isoformat(), 'history': []}
    history = raw.get('history')
    result['history_error'] = raw.get('history_error')
    if history:
        try:
            if history.get('ost_type') != '1c' or history.get('aggregate') is not False or history.get('next_arguments') is not None:
                raise ValueError('Неполная история1С')
            seen = set()
            for h in history.get('results', []):
                if h.get('offer_id') != article or h.get('blockid') != block:
                    raise ValueError('История1С: чужой артикул или компания')
                day = h.get('date_ost')
                date.fromisoformat(day)
                if day in seen:
                    raise ValueError('История1С: неоднозначная дата')
                seen.add(day)
                result['history'].append({'date': day, 'quantity': str(number(h.get('quantity')))})
            result['history'].sort(key=lambda h: h['date'])
        except (ValueError, TypeError, InvalidOperation):
            result['history'] = []
            result['history_error'] = 'History data invalid or incomplete'
    return result


def render(case, data):
    from report_format import order_reference
    agreed = data['agreed_date']
    rows = [r for r in case['evidence'].get('rows', []) if r.get('source') == case.get('route')
            and r.get('confirmed_date') == case.get('planned_date') and r.get('assessment') == 'after_boundary']
    parts = ['Контроль договорённости с производством', '',
             f'Товар: {case["product_name"]}', f'Наш артикул: {case["article"]}',
             f'Заказ производству: {order_reference(rows)}.',
             f'Договорённость на {date.fromisoformat(agreed):%d.%m.%Y}: {fmt(data["quantity"])} шт.',
             f'Подтвердил(а): {dict(mvn_antlazer="Настя", nixonkos="Егор", lubov_artamonova1="Люба", kezim3000="Кирилл").get(case.get("responder"), "автор сохранён в реестре")}.']
    observation = data['observation']
    checked = datetime.fromisoformat(observation['checked_at']).astimezone(MOSCOW)
    parts.append(f'Проверка: {checked:%d.%m.%Y %H:%M} МСК, MCP QRsite — Остатки 1С (склад компании).')
    if observation.get('error'):
        parts += ['Общий остаток: неизвестен. ' + observation['error'],
                  'Поступление по договорённости не подтверждено; отсутствие данных не означает отсутствие товара.']
    else:
        stock = observation['stock']
        q, promised = number(stock['quantity']), number(data['quantity'])
        parts.append(f'Общий остаток 1С: {fmt(q)} шт. Обновление: {datetime.fromisoformat(stock["updated_at"]).astimezone(MOSCOW):%d.%m.%Y %H:%M:%S} МСК.')
        if not stock['fresh']:
            parts.append('Данные устарели либо обновлены до 10:00 МСК. Наличие и поступление на момент контроля неизвестны.')
        elif q == 0:
            parts.append(f'Товара в доступном остатке нет. До оговорённого количества не хватает {fmt(promised)} шт.')
        elif q < promised:
            parts.append(f'Товар виден, но оговорённое количество {fmt(promised)} шт. в остатке не обеспечено: не хватает {fmt(promised-q)} шт.')
        else:
            parts.append(f'Товар виден; общий остаток не меньше оговорённых {fmt(promised)} шт.')
        if stock['fresh']:
            for previous, later in zip(stock['history'], stock['history'][1:]):
                if ((date.fromisoformat(later['date']) - date.fromisoformat(previous['date'])).days == 1
                        and later['date'] < agreed):
                    growth = number(later['quantity']) - number(previous['quantity'])
                    if growth > 0:
                        parts.append(f'До срока, {date.fromisoformat(later["date"]):%d.%m.%Y}, наблюдался рост остатка на {fmt(growth)} шт. (с {fmt(previous["quantity"])} до {fmt(later["quantity"])} шт.).')
        if stock.get('history_error'):
            parts.append('Историю получить не удалось; раннее поступление не проверено.')
        parts.append('Общий остаток и его изменение не подтверждают поступление именно согласованной партии: возможны прежний запас, расход и другие приходы.')
    parts.append('Исходный сигнал: https://t.me/c/3375632914/' + str(case['source_mid']))
    return '\n'.join(parts)


def process(engine):
    from engine import connect, dumps, DeliveryUncertain, OWNER_TARGET
    if engine.arrival_reader is None:
        return
    now = datetime.fromtimestamp(engine.clock(), MOSCOW)
    with connect(engine.path) as db:
        rows = [dict(r) for r in db.execute("SELECT * FROM arrival_checks WHERE status='pending' AND due_date<=? AND retry_at<=?", (now.date().isoformat(), engine.clock()))]
    for row in rows:
        if row['due_date'] == now.date().isoformat() and (now.hour, now.minute) < (10, 1):
            continue
        case, data = engine.case(row['case_id']), json.loads(row['data_json'])
        try:
            if case['status'] != 'done' or case.get('agreed_date') != data['agreed_date'] or case.get('agreed_quantity') != data['quantity']:
                engine._record(case, 'arrival_held', {'schedule': data, 'reason': 'case_conflict_or_agreement_changed'})
                with connect(engine.path) as db:
                    db.execute("UPDATE arrival_checks SET status='held' WHERE case_id=?", (case['id'],))
                continue
            if 'observation' not in data:
                observation = {'checked_at': now.isoformat()}
                if row['due_date'] < now.date().isoformat():
                    observation['error'] = 'Контроль в согласованный день пропущен; сегодняшние данные не заменяют проверку за ту дату.'
                else:
                    try:
                        stores = {r.get('store') for r in case['evidence'].get('listings', [])}
                        if len(stores) != 1 or not stores.issubset({'laser', 'novok', 'ultra'}) or not case.get('article'):
                            raise ValueError('Не удалось однозначно определить артикул и склад компании')
                        block = 2 if stores == {'laser'} else 13
                        raw = engine.arrival_reader(case['article'], block, data['agreed_date'])
                        observation['raw'] = raw
                        observation['stock'] = inspect(raw, case['article'], block, now)
                    except Exception as error:
                        observation['error'] = ('Не удалось достоверно проверить остаток 1С: ' + str(error)
                                                if isinstance(error, (ValueError, InvalidOperation, KeyError))
                                                else 'Сбой чтения MCP QRsite; остаток не подтверждён.')
                data['observation'] = observation
                with connect(engine.path) as db:
                    db.execute('UPDATE arrival_checks SET data_json=? WHERE case_id=?', (dumps(data), case['id']))
            engine._record(case, 'arrival_checked', data)
            text = render(case, data)
            try:
                receipt = engine._deliver(case, 'arrival_owner', *OWNER_TARGET, text)
            except DeliveryUncertain:
                engine._record(case, 'arrival_report_uncertain', {'schedule': data, 'automatic_retry': False})
                state = 'uncertain'
            else:
                engine._record(case, 'arrival_report_sent', {'schedule': data, 'receipt': receipt})
                state = 'sent'
            with connect(engine.path) as db:
                db.execute('UPDATE arrival_checks SET status=? WHERE case_id=?', (state, case['id']))
        except Exception:
            with connect(engine.path) as db:
                db.execute('UPDATE arrival_checks SET retry_at=? WHERE case_id=?', (engine.clock()+60, case['id']))

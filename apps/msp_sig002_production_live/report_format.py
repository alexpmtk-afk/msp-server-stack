"""Owner-approved concise SIG-002 message; no execution or network."""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

CATALOGS = {
    'sewing': '«ГЗП Маскировка | Швейка»',
    'metal': '«МП Загрузка производства АНТ и ЛМ» (Лазер-Мастер / АНТ)',
    'wood': '«МП Загрузка производства ИП Таранов, ИП Шалаев» (деревянные изделия)',
}

def day(value):
    return date.fromisoformat(value).strftime('%d.%m.%Y') if value else 'не установлена'

def positive(row):
    try:
        return Decimal(str(row.get('remaining_qty') or '0')) > 0
    except InvalidOperation:
        return False

def order_reference(rows):
    """Order identifiers are literal text, never invoices or physical row IDs."""
    numbers = []
    missing = False
    for row in rows:
        raw = row.get('order_number')
        if raw is None or not str(raw).strip():
            missing = True
        elif str(raw) not in numbers:
            numbers.append(str(raw))
    if not numbers:
        return 'номер заказа в таблице не указан'
    text = ('заказ ' if len(numbers) == 1 else 'заказы ') + ', '.join('№ ' + n for n in numbers)
    if missing:
        text += '; по части партий номер заказа в таблице не указан'
    return text

def owner_report(case, names=None):
    """All table checks stay internal; only context-relevant source names are shown."""
    item = case['evidence']
    rows = item.get('rows', [])
    active = [r for r in rows if r.get('assessment') not in ('completed', 'cancelled')]
    ordered = bool(active)
    unconfirmed = [r for r in active if r.get('assessment') == 'unconfirmed_date']
    reliable = [r for r in active if r.get('assessment') in ('qualifying', 'after_boundary') and positive(r) and r.get('confirmed_date')]
    reliable.sort(key=lambda r: r['confirmed_date'])
    sources = {r.get('source') for r in (active or rows) if r.get('source') in CATALOGS}
    if case.get('route'):
        sources = {case['route']}
    if not sources:
        sources = {c.get('source') for c in item.get('catalogs', []) if c.get('source') in CATALOGS}
    catalogs = 'каталог ' + ', '.join(CATALOGS[s] for s in ('sewing', 'metal', 'wood') if s in sources) if sources else 'направление не установлено'
    listings = item.get('listings', [])
    markets = {str(r.get('marketplace', '')).lower() for r in listings}
    market = 'WB' if markets == {'wb'} else 'Ozon' if markets in ({'oz'}, {'ozon'}) else ''
    sku_label = 'SKU' + (' ' + market if market else '')
    days = item.get('days')
    if type(days) is int:
        unit = 'дней' if 11 <= days % 100 <= 14 else 'день' if days % 10 == 1 else 'дня' if days % 10 in (2,3,4) else 'дней'
        stock = f'{days} {unit} — до {day(case.get("boundary"))}.'
    else:
        stock = 'не удалось определить из сигнала.'
    unavailable = (not case.get('article') or bool(item.get('source_errors'))
                   or case.get('decision') == 'UNKNOWN' and not active)
    if unavailable:
        order = 'не удалось проверить — данные недоступны или товар не сопоставлен.'
    elif not ordered:
        order = 'товар не заказан.'
    elif reliable:
        party = reliable[0]
        parties = [r for r in reliable if r.get('source') == party.get('source') and r['confirmed_date'] == party['confirmed_date']]
        order = 'товар заказан; ' + '; '.join(
            f'{order_reference([r])}; передача {day(r["confirmed_date"])} — {r["remaining_qty"]} шт.' for r in parties)
    elif active and len(unconfirmed) == len(active):
        order = f'товар заказан; {order_reference(active)}; срок не подтверждён.'
    else:
        order = f'заказ есть; {order_reference(active)}; срок или количество передачи требуют уточнения.'
    if unconfirmed and not unavailable:
        order += ' Партии без подтверждённого срока не учитываются.'
    route = case.get('route')
    if route:
        recipients = 'Любе и Кириллу' if route == 'sewing' else 'Насте и Егору'
        request = f'отправлен {recipients}; передать до {day(case["boundary"])}.'
    elif not ordered and not unavailable:
        request = 'не отправлялся — нет запланированной партии для согласования более ранней передачи.'
    elif reliable and case.get('decision') == 'NO_RAISE':
        request = 'не отправлялся — передача запланирована до границы запаса.'
    elif reliable and reliable[0].get('source') == 'wood':
        request = 'не отправлялся — контакты деревянного производства пока не определены.'
    elif reliable:
        request = 'не отправлялся — срок передачи вне условия переноса на 1–10 дней.'
    elif active and len(unconfirmed) == len(active):
        request = 'не отправлялся — нет партии с подтверждённой датой для согласования переноса.'
    else:
        request = 'не отправлялся.'
    parts = [
        'Сигнал: Поднять цену', '',
        'Товар: ' + (case.get('product_name') or 'не удалось определить'),
        'Наш артикул: ' + (case.get('article') or 'не сопоставлен'),
        sku_label + ': ' + str(case.get('sku') or 'не указан'),
        'Исходный сигнал: https://t.me/c/3375632914/' + str(case['source_mid']), '',
        'Запас: ' + stock,
        'Где проверял: ' + catalogs + '.',
        'Заказ производству: ' + order,
        'Запрос производству: ' + request,
    ]
    if route and case.get('responder'):
        name = (names or {}).get(case['responder'], case['responder'])
        if (case.get('result') or {}).get('outcome') == 'refused':
            response = f'{name} — передать к запрошенному сроку не смогут.'
        else:
            response = f'{name} — передадут к {day(case.get("agreed_date"))}, {case.get("agreed_quantity")} шт.'
        parts.append('Ответ производства: ' + response)
    decision = case.get('decision')
    if decision == 'RAISE':
        why = ('Заказа производству нет, ожидаемая передача отсутствует.' if not ordered else
               'Нет партий с подтверждённым сроком передачи.' if active and len(unconfirmed) == len(active) else
               'Производство не сможет передать к нужному сроку.' if route and (case.get('result') or {}).get('outcome') == 'refused' else
               'Подтверждённая передача позже допустимого срока.')
        result = 'Решение: ПОДНЯТЬ ЦЕНУ. ' + why + ' Повышение — после твоего подтверждения.'
    elif decision == 'NO_RAISE':
        if item.get('exception_evidence'):
            why = 'Товар снимается с производства или распродаётся по решению владельца.'
        elif case.get('agreed_date') and case.get('boundary') and date.fromisoformat(case['agreed_date']) == date.fromisoformat(case['boundary']) + timedelta(days=1):
            why = 'Передача на один день позже границы; применён согласованный допуск.'
        else:
            why = 'Передача подтверждена до границы запаса.'
        result = 'Решение: НЕ ПОДНИМАТЬ ЦЕНУ. ' + why
    elif decision == 'EXCLUDED':
        result = 'Решение: ИСКЛЮЧЕНО из автоматического анализа по действующим ограничениям.'
    else:
        evidence_reason = item.get('reason', '')
        if not case.get('article'):
            reason = 'Не удалось однозначно сопоставить товар.'
        elif item.get('source_errors'):
            reason = 'Нет свежих проверенных данных производства.'
        elif 'источник/схема недоступны' in evidence_reason:
            reason = 'Не удалось прочитать таблицы производства.'
        elif 'не все строки источника' in evidence_reason:
            reason = 'Таблицы производства загружены не полностью.'
        elif not case.get('boundary') or days is None:
            reason = 'В сигнале не хватает данных о запасе или дате.'
        elif 'повтор SKU с различающимися' in evidence_reason:
            reason = 'В сигнале разные запасы для одного SKU.'
        else:
            reason = 'Не удалось проверить заказ производства.' if unavailable else 'Нужно уточнить срок или количество по действующему заказу.'
        result = 'Решение: УТОЧНИТЬ. ' + reason + ' Повышение пока не предлагаю.'
    parts.extend(['', result])
    return '\n'.join(parts)

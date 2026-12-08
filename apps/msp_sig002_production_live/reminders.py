"""SIG002_TWO_DAY_REMINDER_V1_20261120: durable, model-free private notices."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

MOSCOW = ZoneInfo('Europe/Moscow')


def schedule(engine, case):
    from engine import connect, dumps, ROUTES
    from report_format import order_reference
    if (case.get('finished_at') or case.get('route') not in ROUTES
            or (case.get('result') or {}).get('outcome') != 'confirmed'
            or not case.get('agreed_date') or not case.get('agreed_quantity')):
        return
    agreed = datetime.fromisoformat(case['agreed_date']).date()
    due = agreed - timedelta(days=2)
    rows = [r for r in case['evidence'].get('rows', [])
            if r.get('source') == case['route'] and r.get('assessment') == 'after_boundary'
            and r.get('confirmed_date') == case.get('planned_date')]
    order = order_reference(rows)
    prefix = ('по заказу ' + order[len('заказ '):] if order.startswith('заказ ')
              else 'по заказам ' + order[len('заказы '):] if order.startswith('заказы ') else order)
    text = (f'Коллеги, привет! Напоминаю: {prefix}, артикул {case["article"]} — '
            f'{case["product_name"]}, договорились о передаче {agreed:%d.%m.%Y}, '
            f'{case["agreed_quantity"]} шт. Осталось два дня.')
    with engine.book.connection() as db:
        contacts = {r['handle']: dict(r) for r in db.execute('SELECT * FROM contacts')}
    handles = ROUTES[case['route']]['handles']
    if any(h not in contacts for h in handles):
        raise ValueError('Both enrolled production recipients required')
    data = {'rule': 'SIG002_TWO_DAY_REMINDER_V1_20261120', 'due_date': due.isoformat(),
            'local_time': '09:00', 'timezone': 'Europe/Moscow', 'agreed_date': case['agreed_date'],
            'quantity': case['agreed_quantity'], 'responder': case['responder'],
            'response': case['result'], 'text': text,
            'recipients': {h: contacts[h]['chat_id'] for h in handles}}
    engine._record(case, 'reminder_scheduled', data)
    with connect(engine.path) as db:
        db.execute('INSERT OR IGNORE INTO reminders(case_id,due_date,data_json,status,retry_at) VALUES(?,?,?,?,0)',
                   (case['id'], due.isoformat(), dumps(data), 'pending'))


def process(engine):
    import json
    from engine import connect, DeliveryUncertain
    now = datetime.fromtimestamp(engine.clock(), MOSCOW)
    with connect(engine.path) as db:
        rows = [dict(r) for r in db.execute("SELECT * FROM reminders WHERE status='pending' AND due_date<=? AND retry_at<=?",
                                          (now.date().isoformat(), engine.clock()))]
    for row in rows:
        case = engine.case(row['case_id'])
        data = json.loads(row['data_json'])
        try:
            if case['status'] != 'done' or case.get('agreed_date') != data['agreed_date'] or case.get('agreed_quantity') != data['quantity']:
                engine._record(case, 'reminder_held', {'schedule': data, 'reason': 'case_not_done_or_agreement_changed'})
                state = 'held'
            elif now.date().isoformat() > row['due_date']:
                engine._record(case, 'reminder_missed', {'schedule': data, 'reason': 'due_day_passed_no_false_two_day_notice'})
                state = 'missed'
            elif now.hour < 9:
                continue
            else:
                uncertain = False
                # Each recipient has an independent durable delivery; unknown never retries network.
                for handle, chat in data['recipients'].items():
                    try:
                        receipt = engine._deliver(case, 'reminder:' + handle, chat, None, data['text'])
                    except DeliveryUncertain:
                        uncertain = True
                        engine._record(case, 'reminder_uncertain', {'handle': handle, 'schedule': data, 'automatic_retry': False})
                        continue
                    engine._record(case, 'reminder_sent', {'handle': handle, 'schedule': data, 'receipt': receipt})
                state = 'partial_uncertain' if uncertain else 'sent'
            with connect(engine.path) as db:
                db.execute('UPDATE reminders SET status=? WHERE case_id=?', (state, case['id']))
        except Exception:
            # Retry bookkeeping only; immutable delivery receipts prevent a second network send.
            with connect(engine.path) as db:
                db.execute('UPDATE reminders SET retry_at=? WHERE case_id=?', (engine.clock() + 60, case['id']))

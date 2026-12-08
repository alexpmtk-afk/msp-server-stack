"""SIG002_DECISION_V2_20261027: production advice, SQLite reads only.

No sender, executor, network, price values or writes. A same-Moscow-day successful
or partial import is a conservative *daily snapshot* criterion, not a guarantee
that a spreadsheet is complete or that a planned transfer has actually arrived.
"""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

MSK = ZoneInfo('Europe/Moscow')
DEFAULT_DB = Path('/opt/mcp/data/msp/msp_data.sqlite3')
RULE = 'SIG002_DECISION_V2_20261027'
SKU = re.compile(r'\(\s*(?:арт(?:икул)?\.?\s*[:№#]?\s*)?(\d{5,15})\s*\)',re.I)
COVER = re.compile(r'_(\d{1,3})(?![\d.,])')
ITEM_START = re.compile(r'(?i)(?<!\w)товар\s*(?:№\s*)?\d+\s*[:.)-]')
WEAPON = re.compile(r'оруж|руж[ьёе]|пистолет|винтов|автомат[ау]?\b|патрон|кобур|глушител|приклад|цевь|арбалет|боеприпас', re.I)
CATALOGS = (
    ('sewing','production_sewing_order','ГЗП Маскировка | Швейка','ГЗП МП/ОРК 25','I','J'),
    ('metal','production_metal_order','МП Загрузка производства АНТ и ЛМ','Загрузка ЛМ/АНТ','M','L'),
    ('wood','production_wood_order','МП Загрузка производства ИП Таранов, ИП Шалаев','Загрузка ','J','K'),
)


def normalize(value):
    return str(value or '').strip().casefold()


def records(text):
    starts = list(ITEM_START.finditer(text))
    if starts:
        return [' '.join(text[m.start():starts[i+1].start() if i+1<len(starts) else len(text)].split()) for i,m in enumerate(starts)]
    return [line.strip() for line in text.splitlines() if line.strip()]


def explicit_date(value):
    """No year inference. Explicit two-digit years map to 2000..2099."""
    try:
        raw = str(value or '').strip()
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}',raw):
            return date.fromisoformat(raw)
        if re.fullmatch(r'\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2})',raw):
            day, month, year = map(int,raw.split('.'))
            return date(year+2000 if year<100 else year,month,day)
    except ValueError:
        pass
    return None


def signal_day(value):
    if isinstance(value,datetime):
        return value.astimezone(MSK).date() if value.tzinfo is not None else None
    if isinstance(value,date):
        return value
    try:
        stamp=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return stamp.astimezone(MSK).date() if stamp.tzinfo is not None else None
    except (ValueError,TypeError):
        return None


def quantity(raw, parsed, empty_zero=False):
    value = str(raw or '').strip()
    if not value:
        return Decimal(0) if empty_zero else None
    try:
        number = Decimal(value.replace(' ','').replace('\u00a0','').replace(',','.'))
        if parsed is not None and Decimal(str(parsed)) != number:
            return None
        return number if number.is_finite() and number>=0 else None
    except InvalidOperation:
        return None


def row_state(row, day, boundary):
    """Interpret only unambiguous whole-order comments; unresolved text is UNKNOWN."""
    requested=quantity(row['requested_qty_raw'],row['requested_qty_decimal'])
    delivered=quantity(row['delivered_qty_raw'],row['delivered_qty_decimal'],True)
    remaining=max(requested-delivered,Decimal(0)) if requested is not None and delivered is not None else None
    row['remaining_qty']=str(remaining) if remaining is not None else None
    raw_date=str(row['confirmed_at_raw'] or '').strip()
    arrival=explicit_date(raw_date or row['confirmed_at_iso'])
    row['confirmed_date']=arrival.isoformat() if arrival else None
    if remaining == 0:
        return 'completed'
    comment=normalize(row['comment_text']).replace('ё','е').strip(' .!')
    # Full-string grammars intentionally reject negation, partial cancellations,
    # prose with qualifications, and split arrangements needing human review.
    if re.fullmatch(r'(?:заказ\s+)?(?:отмена|отмен[аеы]|отменен(?:а|о|ы)?|не будем производить|не будут производить|не производится|снят с производства)',comment):
        return 'cancelled'
    postponed=re.fullmatch(r'(?:перенос(?:\s+срока)?|перенес[её]н(?:о|а)?|срок перенесен)\s+на\s+(\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2}))',comment)
    comment_date=explicit_date(postponed[1]) if postponed else None
    # A generic note containing a date is not a confirmed transfer date.
    if not raw_date and not str(row['confirmed_at_iso'] or '').strip() and comment_date is None:
        row['date_basis']='unconfirmed'
        return 'unconfirmed_date'
    if remaining is None:
        return 'unknown_quantity'
    if comment:
        arrival=comment_date
        if arrival is None:
            return 'unresolved_comment'
        row['confirmed_date']=arrival.isoformat()
        row['date_basis']='explicit_whole_order_postponement'
    else:
        row['date_basis']='confirmed_column'
        # An ISO conversion must not silently repair an explicitly contradictory raw cell.
        iso=explicit_date(row['confirmed_at_iso'])
        if raw_date and row['confirmed_at_iso'] and (arrival is None or iso != arrival):
            return 'conflicting_date'
    if arrival is None or arrival < day:
        return 'unknown_or_overdue_date'
    return 'qualifying' if arrival <= boundary else 'after_boundary'


def evaluate(text, signal_date, *, db_path=DEFAULT_DB, evaluation_date=None, marketplace=None, store=None):
    """Return one structured evidence record per product block, never a command."""
    day=signal_day(signal_date)
    clock=signal_day(evaluation_date) if evaluation_date is not None else datetime.now(MSK).date()
    results=[]
    for block in records(text):
        ids=SKU.findall(block)
        if not ids and not ITEM_START.search(block):
            continue
        cover=COVER.search(block)
        item: dict=dict(rule=RULE,sku=ids[0] if len(ids)==1 else None,days=int(cover[1]) if cover else None,
                  signal_date=day.isoformat() if day else None,evaluation_date=clock.isoformat() if clock else None,
                  input_record=block,boundary=None,decision='UNKNOWN',
                  reason='недостаточно данных: требуется проверка',listings=[],catalogs=[],rows=[],excluded=False)
        results.append(item)
        if WEAPON.search(block):
            item.update(decision='EXCLUDED',excluded=True,reason='исключено: товар связан с оружием/оружейными принадлежностями; ценовой совет не даётся')
            continue
        if day is None or clock is None or len(ids)!=1 or cover is None:
            item['reason']='недостаточно данных: нет точных SKU, _N или исходной даты сигнала МСК'
            continue
        boundary=day+timedelta(days=item['days'])
        item['boundary']=boundary.isoformat()
        try:
            uri=Path(db_path).resolve().as_uri()+'?mode=ro'
            with closing(sqlite3.connect(uri,uri=True,timeout=10)) as db:
                db.row_factory=sqlite3.Row
                db.execute('PRAGMA query_only=ON')
                db.execute('BEGIN')
                listings=[dict(r) for r in db.execute('SELECT marketplace,store,marketplace_sku,internal_article,product_name FROM product_listing WHERE marketplace_sku=?',(item['sku'],))
                          if (marketplace is None or normalize(r['marketplace'])==normalize(marketplace)) and (store is None or normalize(r['store'])==normalize(store))]
                item['listings']=listings
                if any(WEAPON.search(str(r['product_name'] or '')) for r in listings):
                    item.update(decision='EXCLUDED',excluded=True,reason='исключено: товар связан с оружием/оружейными принадлежностями; ценовой совет не даётся')
                    continue
                articles={normalize(r['internal_article']) for r in listings}
                if not listings or '' in articles or len(articles)!=1:
                    item['reason']='недостаточно данных: SKU не сопоставлен однозначно через product_listing'
                    continue
                article=next(iter(articles))
                item['internal_article']=listings[0]['internal_article']
                reliable=[]
                uncertain=[]
                source_errors=[]
                incomplete=[]
                for source,table,title,tab,confirmed,comment in CATALOGS:
                    snapshot=db.execute("SELECT * FROM production_import_run WHERE source=? AND status IN ('success','partial') ORDER BY run_id DESC LIMIT 1",(source,)).fetchone()
                    latest=db.execute('SELECT * FROM production_import_run WHERE source=? ORDER BY run_id DESC LIMIT 1',(source,)).fetchone()
                    snapshot=dict(snapshot) if snapshot else None
                    latest=dict(latest) if latest else None
                    fresh=bool(snapshot and signal_day(snapshot['finished_at'])==clock and not snapshot['error_class']
                               and latest and latest['run_id']==snapshot['run_id'])
                    catalog: dict=dict(source=source,table=table,title=title,tab=tab,confirmed_column=confirmed,comment_column=comment,
                                 snapshot=snapshot,latest_run=latest,fresh=fresh,matched_count=0,
                                 freshness_criterion='последний success/partial завершён в дату оценки МСК; ежедневный снимок, не гарантия полноты или факта прихода')
                    item['catalogs'].append(catalog)
                    if not fresh:
                        source_errors.append(source+': нет свежего проверенного снимка/есть последующая ошибка')
                    if snapshot and (snapshot['missing_article_rows'] or snapshot['source_rows'] != snapshot['present_rows']):
                        incomplete.append(source+': пропущенные артикулы или неполный снимок')
                    required={'source_row','requester','internal_article','product_name','is_current','requested_qty_raw',
                              'requested_qty_decimal','delivered_qty_raw','delivered_qty_decimal','confirmed_at_raw',
                              'confirmed_at_iso','comment_text','order_number','data_quality','issues_json','last_seen_run'}
                    columns={r['name'] for r in db.execute(f'PRAGMA table_info({table})')}
                    if not required.issubset(columns):
                        raise ValueError('production schema mismatch')
                    for row in db.execute(f'SELECT * FROM {table} WHERE is_current=1'):
                        r=dict(row)
                        if normalize(r['requester'])!='мп' or normalize(r['internal_article'])!=article:
                            continue
                        catalog['matched_count']+=1
                        r.update(source=source,catalog=title,tab=tab)
                        # The horizon belongs to the signal, but an unreceived
                        # party already past at review time is not a future arrival.
                        state=row_state(r,max(day,clock),boundary)
                        if snapshot and r['last_seen_run']!=snapshot['run_id']:
                            state='row_not_in_latest_snapshot'
                        r['assessment']=state
                        item['rows'].append(r)
                        if state=='qualifying':
                            reliable.append(r)
                        elif state not in ('completed','cancelled','after_boundary','unconfirmed_date'):
                            uncertain.append(r)
                item['source_errors']=source_errors
                item['completeness_warnings']=incomplete
                weapon_text=' '.join([block]+[str(r.get('product_name') or '') for r in listings+item['rows']])
                if WEAPON.search(weapon_text):
                    item.update(decision='EXCLUDED',excluded=True,reason='исключено: товар связан с оружием/оружейными принадлежностями; ценовой совет не даётся')
                elif item['sku']=='366748699':
                    item.update(decision='NO_RAISE',reason='подтверждённая владельцем распродажа и прекращение производства',
                                exception_evidence='Решение владельца 27.10.2026; msp-signals/references/production-orders.md, раздел 6, контрольный пример WB 366748699')
                elif source_errors:
                    item['reason']='недостаточно данных: '+ '; '.join(source_errors)
                elif reliable:
                    item.update(decision='NO_RAISE',reason='положительная непереданная партия с подтверждённым сроком до/на границе')
                elif any(c['snapshot'] and c['snapshot']['source_rows'] != c['snapshot']['present_rows'] for c in item['catalogs']):
                    item['reason']='недостаточно данных: снимок содержит не все строки источника; отсутствие заказа не проверено'
                elif uncertain:
                    item['reason']='недостаточно данных: срок или количество по незавершённому заказу этого товара требуют уточнения'
                else:
                    item.update(decision='RAISE',reason='во всех трёх свежих ежедневных снимках МП нет подтверждённых незавершённых партий до границы; это рекомендация, не изменение цены')
        except (sqlite3.Error,OSError,ValueError,KeyError,TypeError):
            item['reason']='недостаточно данных: источник/схема недоступны или ошибочны; даты Telegram не используются вместо каталогов'
    for item in results:
        duplicates=[r for r in results if r['sku'] is not None and r['sku']==item['sku']]
        if len({r['days'] for r in duplicates}) > 1 and not item['excluded']:
            item.update(decision='UNKNOWN',reason='недостаточно данных: повтор SKU с различающимися _N; не угадываем нужную карточку/магазин')
    if not results:
        results=[dict(rule=RULE,sku=None,decision='UNKNOWN',reason='недостаточно данных: товары не разобраны',days=None,boundary=None,signal_date=None,listings=[],catalogs=[],rows=[],excluded=False)]
    return results

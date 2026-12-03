"""Pure financial metric extraction; no credentials or network side effects."""
from collections import Counter,defaultdict
from decimal import Decimal
ROLES=('sale_price','bonus','coinvestment','sale_commission')


def number(value):
    if value is None or isinstance(value,bool):raise ValueError('missing money')
    result=Decimal(str(value))
    if not result.is_finite():raise ValueError('nonfinite money')
    return result


def amount(value):
    if not isinstance(value, dict) or value.get('currency') != 'RUB' or value.get('amount') is None or isinstance(value['amount'], bool):
        raise ValueError('missing or foreign-currency amount')
    result = Decimal(str(value['amount']))
    if not result.is_finite():
        raise ValueError('nonfinite amount')
    return result

def commission_amount(commission):
    values=[amount(commission[k]) for k in ('sale_commission','commission') if commission.get(k) is not None]
    if not values:raise ValueError('missing commission amount')
    if any(v!=values[0] for v in values):raise ValueError('conflicting commission representations')
    return values[0]

def ozon_metrics(records, start, end):
    totals = defaultdict(Decimal)
    categories = Counter()
    days = defaultdict(Decimal)
    seen = set()
    chosen = 0
    quantity_counts = Counter()
    for record in records:
        key = (record['date'], str(record['accrual_id']))
        if key in seen:
            raise ValueError('duplicate accrual key')
        seen.add(key)
        if not start <= record['date'] <= end:
            continue
        chosen += 1
        category = record['accrued_category']
        if category not in ('POSTING', 'ITEM', 'NON_ITEM', 'CONTAINER'):
            raise ValueError('unknown category')
        categories[category] += 1
        value = amount(record['total_amount'])
        components = Decimal(0)
        revenue = Decimal(0)
        for product in (record.get('posting') or {}).get('products', []):
            commission = product.get('commission')
            if commission is not None:
                quantity_counts[str(product.get('quantity'))] += 1
                if product.get('quantity') != 1:
                    raise ValueError('commission quantity contract not verified')
                for role in ROLES:
                    a = commission_amount(commission) if role=='sale_commission' else amount(commission.get(role))
                    totals[role] += a
                    components += a
                    if role != 'sale_commission':
                        revenue += a

            for fee in (product.get('delivery') or {}).get('services', []):
                a = amount(fee['accrued'])
                totals['service.' + str(fee['type_id'])] += a
                components += a
        for group in (record.get('item_fees') or {}).get('fees', []):
            for fee in group.get('fees', []):
                a = amount(fee['accrued'])
                totals['service.' + str(fee['type_id'])] += a
                components += a
        fee = record.get('non_item_fee')
        if fee is not None:
            a = amount(fee['accrued'])
            totals['service.' + str(fee['type_id'])] += a
            components += a
        for fee in (record.get('container_fees') or {}).get('fees', []):
            a = amount(fee['accrued'])
            totals['service.' + str(fee['type_id'])] += a
            components += a
        if components != value:
            raise ValueError('API total differs from nonoverlapping components')
        totals['total_amount'] += value
        if revenue >= 0:
            totals['realization_positive_components'] += revenue
        else:
            totals['realization_negative_components'] += revenue
        days[record['date']] += value
    if not chosen:
        raise ValueError('empty selection is not confirmed zero')
    realization = sum((totals[f] for f in ('sale_price', 'bonus', 'coinvestment')), Decimal(0))
    return {'from': start, 'to': end, 'currency': 'RUB', 'rows': chosen, 'categories': dict(categories), 'commission_quantity_counts': dict(quantity_counts), 'net_realization_including_bonus_and_coinvestment': str(realization), 'sale_price_without_compensations': str(totals['sale_price']), 'bonus': str(totals['bonus']), 'coinvestment': str(totals['coinvestment']), 'net_accrual_after_all_returned_expenses': str(totals['total_amount']), 'realization_positive_components': str(totals['realization_positive_components']), 'realization_negative_components': str(totals['realization_negative_components']), 'all_selected_row_components_equal_total_amount': True, 'days': {k: str(v) for k, v in sorted(days.items())}, 'component_totals': {k: str(v) for k, v in sorted(totals.items())}, 'note': 'Provisional current-month API snapshot; realization includes original signed sale_price, bonus, coinvestment; total_amount is net accrual, not bank transfer or profit. Snapshot-to-cabinet metric equivalence remains subject to owner comparison.'}

COST_FIELDS=('deliveryService','paidStorage','paidAcceptance','deduction','penalty','cashbackAmount','cashbackCommissionChange')


def wb_metrics(rows,headers,start,end):
    seen=set();groups={};income=Decimal(0);income_errors=[];net_errors=[]
    for row in rows:
        rid=str(row['reportId']);rrd=str(row['rrdId']);key=(rid,rrd)
        if key in seen:raise ValueError('duplicate WB row')
        seen.add(key)
        identity=(row['dateFrom'][:10],row['dateTo'][:10],row['reportType'],row['currency'])
        if identity[0]!=identity[1] or not start<=identity[0]<=end or identity[2] not in (1,2) or identity[3]!='RUB':raise ValueError('foreign WB detail scope')
        if not start<=row['rrDate'][:10]<=end:raise ValueError('foreign WB operation day')
        group=groups.setdefault(rid,{'identity':identity,'forPay':Decimal(0),'costs':Decimal(0),'supported':True})
        if group['identity']!=identity:raise ValueError('conflicting WB report identity')
        op,doc=row['sellerOperName'],row['docTypeName']
        price=number(row['retailPriceWithDisc'])
        if (op,doc) in (('Продажа','Продажа'),('Возврат','Возврат')):
            if number(row['quantity'])!=1 or price<0:income_errors.append('WB_UNIT_PRICE_NOT_VERIFIED')
            else:income+=price*(-1 if op=='Возврат' else 1)
        elif price!=0:income_errors.append('WB_PRICED_CORRECTION_NOT_CLASSIFIED')
        try:
            pay=number(row['forPay'])
            if pay and (doc not in ('Продажа','Возврат') or (pay<0 and op in ('Продажа','Возврат'))):group['supported']=False
            group['forPay']+=pay*(-1 if doc=='Возврат' else 1)
            group['costs']+=sum((number(row[f]) for f in COST_FIELDS),Decimal(0))
            if number(row['additionalPayment'])!=0:group['supported']=False
        except (KeyError,ValueError,ArithmeticError):group['supported']=False
    by_id={}
    for header in headers:
        rid=str(header['reportId'])
        if rid in by_id:raise ValueError('duplicate WB header')
        identity=(header['dateFrom'][:10],header['dateTo'][:10],header['reportType'],header['currency'])
        if identity[0]!=identity[1] or not start<=identity[0]<=end or identity[2] not in (1,2) or identity[3]!='RUB':raise ValueError('foreign WB header scope')
        if rid in groups and groups[rid]['identity']!=identity:raise ValueError('WB detail/header identity mismatch')
        by_id[rid]=header
    payout=None;source=None
    missing=set(groups)-set(by_id);extra=set(by_id)-set(groups)
    if groups and not missing and not extra:
        payout=sum((number(h['bankPaymentSum']) for h in headers),Decimal(0));source='direct_bankPaymentSum'
    elif groups and by_id and missing and not extra:
        supported=all(g['supported'] for g in groups.values())
        controls=all(g['forPay']-g['costs']==number(by_id[rid]['bankPaymentSum']) for rid,g in groups.items() if rid in by_id)
        if supported and controls:
            payout=sum((g['forPay']-g['costs'] for g in groups.values()),Decimal(0));source='detail_reconstruction_checked_on_all_available_headers'
        else:net_errors.append('WB_MISSING_HEADER_RECONSTRUCTION_UNSUPPORTED')
    else:net_errors.append('WB_DETAIL_HEADER_COVERAGE_UNAVAILABLE')
    if not rows:income_errors.append('WB_NO_DETAIL_DATA_NOT_CONFIRMED_ZERO')
    return {'realization':str(income) if not income_errors else None,'net_payable':str(payout) if payout is not None else None,'metric_status':{'realization':'OK' if not income_errors else 'UNAVAILABLE','net_payable':'OK' if payout is not None else 'UNAVAILABLE'},'errors':sorted(set(income_errors+net_errors)),'payout_source':source,'rows':len(rows),'detail_reports':len(groups),'summary_reports':len(headers),'missing_summary_reports':sorted(missing),'currency':'RUB'}

"""Owner27.11: numbers do not expire; missing quantities count zero after five.
Raw responses/NULL/timestamps remain evidence, never fabricated measurements.
Identity, access, contradictory controls and uncertain commands are not stock.
"""
import math
RULE='SIG015_AVAILABLE_NUMBERS_ALL_WAREHOUSES_AFTER5_V1_20261127'
def observation_time(value,timezone,enabled):
    try:
        try:from .worker import stamp
        except ImportError:from worker import stamp
        return stamp(value,timezone)
    except (ValueError,TypeError,KeyError,AttributeError):
        if not enabled:raise
        return None
def number(value):return type(value) in (int,float) and math.isfinite(value) and value>=0
def apply(e,proof,enabled):
    if not enabled:return e
    errors=e.setdefault('errors',{});actual=e.setdefault('actual',{});scan=e.get('warehouse_scan',{})
    blocked=('несовпад','не совпад','не соответствует','неоднознач','другому складу','контрольные количества','не прошёл независимую сверку','forbidden','unauthorized','access denied','permission','http401','http403','http 401','http 403')
    if 'identity' in errors or any(t in str(errors).casefold() for t in blocked):return e
    if any(t in str(row.get('error','')).casefold() for row in scan.get('rows',[]) for t in blocked):return e
    company_raw=e.get('raw',{}).get('company',{})
    if isinstance(company_raw.get('count'),int) and company_raw['count']>1:return e
    notes=e.setdefault('stock_policy_notes',{})
    for key,text in list(errors.items()):
        if any(t in str(text).casefold() for t in ('устар','свежест','актуальность','датированы будущим','время живого','время контрольного')) and number(actual.get(key,{}).get('quantity')):
            notes[key]=errors.pop(key)
    accounted=e.setdefault('accounted',{});attempts=proof.get('attempts',{})
    for key in ('fbs','fbo','company'):
        q=actual.get(key,{}).get('quantity')
        if number(q):accounted[key]=dict(quantity=q,assumed_zero=False)
        elif attempts.get(key,0)>=5:
            accounted[key]=dict(quantity=0,assumed_zero=True,rule=RULE,attempts=attempts[key])
            if key!='fbs':notes[key]=errors.pop(key,None)
    rows=scan.get('rows',[]);complete=bool(rows) and not scan.get('errors')
    for row in rows:
        q=row.get('quantity');cached=row.get('cached_quantity')
        if number(q):
            if not row.get('verified') and row.get('error') and any(t in str(row['error']).casefold() for t in ('устар','свежест')):
                row['policy_note']=row['error'];row['verified']=True
            if q>0 or (not row.get('verified') and number(cached) and cached>0):complete=False
            elif not row.get('verified') and attempts.get('fbs',0)<5:complete=False
        elif number(cached) and cached>0:complete=False
        elif proof.get('warehouse_attempts',{}).get(str(row['warehouse_id']),0)>=5:
            row['accounted']=dict(quantity=0,assumed_zero=True,attempts=proof['warehouse_attempts'][str(row['warehouse_id'])],rule=RULE)
        else:complete=False
    e['available_stock_policy']=dict(rule=RULE,warehouse_zero_complete=complete,numbers_preserved=True)
    fbs=accounted.get('fbs',{}).get('quantity');company=accounted.get('company',{}).get('quantity');fbo=accounted.get('fbo',{}).get('quantity')
    positive=number(fbs) and fbs>0
    if positive and ('fbs' not in errors or attempts.get('fbs',0)>=5):
        notes['fbs']=errors.pop('fbs',None)
    elif complete and number(fbs) and fbs==0:
        notes['fbs']=errors.pop('fbs',None);scan['accounted_complete']=True
        e['fbs_verification']=dict(state='confirmed',rule=RULE,accounted_zero=True)
    else:return e
    # Reclassify only quantities; never reinterpret exception purpose/authorization.
    if 'fbs' in errors or 'company' in errors:return e
    facts=[]
    if positive:facts.append('situation1')
    if company==3:facts.append('reserve3')
    if fbs==0 and company==3:facts.append('situation2')
    check=e.get('exception_check',{});sale=e.get('sale_reason_assessment',{})
    if fbs==0 and number(company) and company>3 and check.get('verified'):
        if check.get('active') is False:facts.append('situation4')
        elif check.get('active') is True and sale.get('state')=='fbo_sale':
            if number(fbo) and fbo>0:facts.append('situation3')
            elif fbo==0:facts.append('situation5')
    e['facts']=facts;e['result']='would_journal' if any(s.startswith('situation') for s in facts) else 'unagreed'
    if 'situation4' in facts:
        e['rule_id']='SIG015_FBS_DISTRIBUTION_FAILURE_V1_20261120'
        e['proposed_journal']=dict(row_required=True,action_column='J',action='Программа «Маркетплейсы» не распределила остаток по карточке.')
    return e

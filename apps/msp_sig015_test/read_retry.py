"""Five durable readonly measurement attempts; successful indicators are frozen.
Never retries exception_remove, job submissions, Sheets writes or Telegram sends.
"""
import json
from datetime import timedelta
try:
    from . import worker as base
    from . import msp_diag as diagnostics
except ImportError:
    import worker as base
    import msp_diag as diagnostics
GROUPS={'marketplaces_stock_get':'fbs','marketplaces_stock_fbo_get':'fbo','stocks_1c':'company'}
RULE='SIG015_STOCK_READ_RETRY_5X120_V1_20261123'
LIMIT=5
DELAY=120

def exhausted_fbs_diagnosis(worker,item,e):
    """Owner-approved report-only S4 candidate; never authorizes a mutation."""
    retry=e.get('read_retry',{});actual=e.get('actual',{});check=e.get('exception_check',{})
    if e.get('warehouse_scan',{}).get('known_positive'):return e
    if ('identity' in e.get('errors',{}) or actual.get('fbs') is not None
        or retry.get('attempts',{}).get('fbs')!=LIMIT or 'fbs' not in retry.get('exhausted',[])
        or retry.get('pending') or retry.get('blocked')
        or not check.get('verified') or check.get('active') is not False):return e
    # All five must be missing numeric FBS, not a previous known observation
    # later lost, and not an identity/access failure disguised as unknown stock.
    history=retry.get('history',[])
    if {h.get('attempts',{}).get('fbs') for h in history} != set(range(1,LIMIT+1)):return e
    if any('fbs' in h.get('quantities',{}) for h in history):return e
    if not e.get('accounted',{}).get('fbs',{}).get('assumed_zero'):return e
    company=actual.get('company',{})
    try:
        if 'company' in e.get('errors',{}) or base.quantity(company.get('quantity'))<=3:return e
        age=(base.stamp(worker.clock())-base.stamp(company['source_updated_at'],'Europe/Moscow')).total_seconds()
        if not -60<=age<=1800:return e
        if not -60<=(base.stamp(worker.clock())-base.stamp(check['read_at'])).total_seconds()<=600:return e
        if e['accounted']['fbo']['quantity']!=0:return e
    except (ValueError,TypeError,KeyError):return e
    e['diagnostic_fbs_zero']=dict(rule='SIG015_EXHAUSTED_FBS_ZERO_DIAGNOSTIC_V1_20261125',
        quantity=0,assumed_zero=True,attempts=LIMIT,report_only=True,mutation_allowed=False,
        requires_real_stocks_check=True,classified_at=worker.clock())
    if 'situation4' not in e['facts']:e['facts'].append('situation4')
    e['rule_id']='SIG015_FBS_DISTRIBUTION_FAILURE_V1_20261120'
    e['diagnosis_source']='owner_agreed_rule_not_independent_program_log_verification'
    e['result']='would_journal'
    return e

def measure(worker,item,source,obj):
    state=obj.setdefault('read_retry',dict(rule=RULE,attempts={},cache={},confirmed={},history=[],pending=[],next_at=None))
    if state.get('next_at') and base.stamp(worker.clock())<base.stamp(state['next_at']):return None
    if state.get('inflight'):
        # Previous process ended inside a readonly request. Preserve the spent
        # attempt and wait from this detection; never reset its history/count.
        state['inflight']=False
        state['next_at']=(base.stamp(worker.clock())+timedelta(seconds=DELAY)).isoformat()
        worker.save(item,obj,'reading');return None
    original=worker.mcp;used=set();used_warehouses=set();scopes={}
    def observe(response):
        scope=response.get('qrsite_scope') if isinstance(response,dict) else None
        if isinstance(scope,dict):scopes[base.js(scope)]=scope
        return response
    def read(name,args):
        if name not in GROUPS:raise ValueError('Stock retry accepts readonly stock methods only')
        key=base.js([name,args]);group=GROUPS[name]
        if key in state['cache']:return observe(json.loads(base.js(state['cache'][key])))
        if (name=='stocks_1c' and worker.settings.get('company_read_reuse') is True
            and state['attempts'].get('company',0)==0 and len(scopes)==1):
            try:
                try:from .company_read_reuse import lookup
                except ImportError:from company_read_reuse import lookup
                borrowed=lookup(worker,item,source,args,next(iter(scopes.values())))
            except Exception as exc:
                diagnostics.record_error('sig015','company_read_reuse_lookup',exc,dict(signal_id=source['id']))
                borrowed=None
            if borrowed:
                state.setdefault('reused',{})['company']=borrowed['proof']
                state['cache'][key]=json.loads(base.js(borrowed['data']))
                worker.save(item,obj,'reading')
                return observe(borrowed['data'])
        if group not in used:
            if state['attempts'].get(group,0)>=LIMIT:raise RuntimeError('Stock read attempt limit reached')
            used.add(group);state['attempts'][group]=state['attempts'].get(group,0)+1
            state['inflight']=True
            state['next_at']=(base.stamp(worker.clock())+timedelta(seconds=DELAY)).isoformat()
            worker.save(item,obj,'reading')
        wid=args.get('warehouse_id') if name=='marketplaces_stock_get' else None
        if type(wid) is int and wid not in used_warehouses:
            used_warehouses.add(wid);counts=state.setdefault('warehouse_attempts',{})
            counts[str(wid)]=counts.get(str(wid),0)+1
            worker.save(item,obj,'reading')
        response=original(name,args)
        state['cache'][key]=json.loads(base.js(response))
        return observe(response)
    try:
        worker.mcp=read;e=worker.inspect(item,source)
    finally:worker.mcp=original
    state['inflight']=False
    company_proof=state.get('reused',{}).get('company')
    if company_proof and 'company' in e.get('actual',{}):
        e['actual']['company']['read_at']=company_proof['observed_at']
        e['company_read_reuse']=json.loads(base.js(company_proof))
    # Freeze the already observed numeric quantity, with original observation time.
    for key,value in e.get('actual',{}).items():
        if key in state['confirmed'] and not (key=='fbs' and 'fbs' in used):
            for field in ('read_at','checked_at'):
                if field in state['confirmed'][key]:value[field]=state['confirmed'][key][field]
        else:state['confirmed'][key]=json.loads(base.js(value))
    # S1 is a dated successful observation, not a promise of current freshness.
    # Waiting for a different indicator must not demote that observation to a
    # read failure. This never restores zero-stock/mutation eligibility: fresh
    # pre-command inspect remains outside this retry-only reporting rule.
    prior=obj.get('before',{})
    observed=prior.get('actual',{}).get('fbs',{})
    current=e.get('actual',{}).get('fbs',{})
    age_error='Время живого FBS вне допустимого окна свежести'
    same_observation=bool(observed) and all(current.get(k)==observed.get(k) for k in ('quantity','checked_at','warehouse_id','chrtID'))
    if ('situation1' in prior.get('facts',[]) and same_observation
        and observed.get('quantity',0)>0 and e.get('errors',{}).get('fbs')==age_error):
        e.setdefault('observation_age_notes',{})['fbs']=e['errors'].pop('fbs')
        e['facts'].append('situation1')
        e['result']='would_journal'
        e['proposed_journal']=json.loads(base.js(prior['proposed_journal']))
        e['accounted']['fbs']['reason']=None
        if prior.get('exception_check'):
            e['exception_check']=json.loads(base.js(prior['exception_check']))
    errors=e.get('errors',{})
    def terminal(key):
        text=str(errors.get(key,'')).casefold()
        if 'identity' in errors:return True
        blocked=('access denied','permission','forbidden','unauthorized','http401','http403','http 401','http 403','несовпад','неоднознач','не соответствует','не совпад','другому складу')
        if any(token in text for token in blocked):return True
        raw=e.get('raw',{}).get(key,{})
        return key=='company' and isinstance(raw.get('count'),int) and raw['count']>1
    pending=[];exhausted=[];blocked=[]
    for key in ('fbs','fbo','company'):
        control_pending=(key=='fbs' and e.get('fbs_verification',{}).get('state')=='pending')
        if key in e.get('actual',{}) and not control_pending:continue
        if terminal(key):blocked.append(key);continue
        if not state['attempts'].get(key):continue
        if state['attempts'][key]<LIMIT:pending.append(key)
        else:exhausted.append(key)
    state['pending']=pending;state['exhausted']=exhausted;state['blocked']=blocked
    state['history'].append(dict(at=worker.clock(),attempts=dict(state['attempts']),quantities={key:value['quantity'] for key,value in e.get('actual',{}).items()},errors=dict(errors),pending=list(pending)))
    # Invalid/unknown responses are not cached into the next measurement attempt.
    for cache_key in list(state['cache']):
        method,args=json.loads(cache_key)
        verified={r['warehouse_id'] for r in e.get('warehouse_scan',{}).get('rows',[]) if r.get('verified')}
        keep=method=='marketplaces_stock_get' and args.get('warehouse_id') in verified
        if GROUPS[method] in pending and not keep:del state['cache'][cache_key]
    e['read_retry']=dict(rule=RULE,attempts=dict(state['attempts']),warehouse_attempts=dict(state.get('warehouse_attempts',{})),pending=list(pending),exhausted=exhausted,blocked=blocked,history=state['history'])
    obj['before']=e
    if pending:
        state['next_at']=(base.stamp(worker.clock())+timedelta(seconds=DELAY)).isoformat()
        worker.save(item,obj,'reading')
        return None
    state['next_at']=None
    try:
        from .warehouse_scan import account_exhausted
    except ImportError:
        from warehouse_scan import account_exhausted
    if ('fbs' in exhausted and not blocked and e.get('sale_reason_assessment',{}).get('state')=='fbo_sale'
        and any(n>=LIMIT for n in state.get('warehouse_attempts',{}).values())):
        # A successful frozen zero is not a failed stock read. Re-read current
        # primary/company/card for command eligibility, without resetting counts.
        fresh=worker.inspect(item,source)
        fresh['read_retry']=e['read_retry'];e=fresh;obj['before']=e
    account_exhausted(e,state,worker.clock())
    return exhausted_fbs_diagnosis(worker,item,e)

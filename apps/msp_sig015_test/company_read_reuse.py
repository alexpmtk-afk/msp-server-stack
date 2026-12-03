"""Share only real initial 1C observations within one exact signal and scope."""
import json,copy
try:from . import worker as base
except ImportError:import worker as base
RULE='SIG015_COMPANY_INITIAL_REUSE_V1_20261203'


def scope_key(scope):
    if not isinstance(scope,dict) or not all(type(scope.get(k)) is int and scope[k]>0 for k in ('company_id','department_id')):return None
    if 'permission_set_id' in scope and (type(scope['permission_set_id']) is not int or scope['permission_set_id']<=0):return None
    return base.js(scope)


def lookup(w,item,source,args,scope):
    if scope_key(scope) is None or set(args)!= {'blockid','offer_id','aggregate','page_size'}:return None
    if type(args['blockid']) is not int or args['blockid'] not in (2,13) or args['aggregate'] is not False or args['page_size']!=50:return None
    article=args['offer_id']
    if not isinstance(article,str) or not article:return None
    rows=w.db.execute('''SELECT item_key,state,payload_json FROM sig015_live_operations
        WHERE signal_id=? AND item_key<>? AND json_extract(payload_json,'$.before.catalog.internal_article')=?
        ORDER BY item_key LIMIT 101''',(source['id'],item['item_key'],article)).fetchall()
    if len(rows)>100:return None
    candidates=[];signature=None;key=base.js(['stocks_1c',args])
    for row in rows:
        obj=json.loads(row['payload_json']);e=obj.get('before',{});retry=obj.get('read_retry',{})
        if any(k in obj for k in ('request_key','job_id','human_decision','submitted_at')):return None
        errors=str(e.get('errors',{})).casefold()
        if any(s in errors for s in ('http401','http403','http 401','http 403','permission','unauthorized','forbidden','access denied')):return None
        if (row['state'] not in ('reading','checked','finished') or obj.get('state')!=row['state']
            or type(e.get('source',{}).get('id')) is not int or e['source']['id']!=source['id'] or e.get('identity_resolution',{}).get('state')!='confirmed'
            or e.get('company_read_reuse') or 'company' in e.get('errors',{}) or 'identity' in e.get('errors',{})
            or retry.get('rule')!='SIG015_STOCK_READ_RETRY_5X120_V1_20261123' or retry.get('inflight')
            or type(retry.get('attempts',{}).get('company')) is not int or not 1<=retry['attempts']['company']<=5
            or 'company' in retry.get('blocked',[]) or 'company' in retry.get('pending',[])
            or e.get('accounted',{}).get('company',{}).get('assumed_zero') is not False):continue
        raw=e.get('raw',{}).get('company');actual=e.get('actual',{}).get('company',{})
        if not isinstance(raw,dict) or scope_key(raw.get('qrsite_scope'))!=scope_key(scope):continue
        if base.js(retry.get('cache',{}).get(key))!=base.js(raw) or retry.get('confirmed',{}).get('company')!=actual:continue
        if (raw.get('ost_type')!='1c' or raw.get('aggregate') is not False or type(raw.get('count')) is not int
            or raw['count']!=1 or raw.get('next_arguments') is not None or raw.get('has_more') or raw.get('next')
            or len(raw.get('results',[]))!=1 or actual.get('blockid')!=args['blockid']
            or type(raw.get('blockid')) is not int or raw['blockid']!=args['blockid']
            or raw.get('offer_id')!=article or actual.get('slice_date')!=raw.get('date')):continue
        r=raw['results'][0];literal=r.get('offer_id')
        exact=literal==article or (raw.get('offer_id')==article and raw.get('blockid')==args['blockid'] and isinstance(literal,str) and literal.casefold()==article.casefold())
        if type(r.get('blockid')) is not int or r['blockid']!=args['blockid'] or not exact:continue
        try:
            q=base.quantity(r.get('quantity'))
            if q!=base.quantity(actual.get('quantity')):continue
            base.stamp(actual['read_at'])
        except (ValueError,TypeError,KeyError):continue
        current=base.js([q,raw.get('date'),actual.get('source_updated_at'),args['blockid'],scope])
        if signature is not None and current!=signature:return None
        signature=current;candidates.append((row['item_key'],raw,actual))
    if not candidates:return None
    item_key,raw,actual=candidates[0]
    return dict(data=copy.deepcopy(raw),proof=dict(rule=RULE,source_signal_id=source['id'],source_item_key=item_key,
        article=article,blockid=args['blockid'],qrsite_scope=copy.deepcopy(scope),observed_at=actual['read_at'],
        reused_at=w.clock(),new_measurement=False,mcp_calls=0))

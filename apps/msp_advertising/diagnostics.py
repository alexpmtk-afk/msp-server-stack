"""Prepared read-only WB diagnostics. No production activation or token input in CLI."""
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import json
import urllib.request
import urllib.parse
import urllib.error
from zoneinfo import ZoneInfo

CABINETS=('wb_laser_master','wb_dmitrieva','wb_novokshenov')
HOST='https://advert-api.wildberries.ru'
READS={
    'campaign':('GET','/api/advert/v3/adverts'),
    'statistics':('GET','/api/advert/v4/fullstats'),
    'clusters':('POST','/adv/v1/normquery/stats'),
    'cluster_bids':('POST','/adv/v0/normquery/get-bids'),
    'minus_phrases':('POST','/adv/v0/normquery/get-minus'),
    'budget':('POST','/api/advert/v2/budget'),
    'costs':('GET','/adv/v1/upd'),
}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise PermissionError('Redirect denied')


class ReadFailure(PermissionError):
    def __init__(self,code,retry_after=None):
        super().__init__('WB_HTTP_'+str(code))
        self.code=code;self.retry_after=retry_after


class HTTPSReadTransport:
    """Use only inside an approved credential broker with a durable quota claim.

    This module deliberately supplies neither credentials nor a no-op budget.
    The existing root helper does not yet expose these advertising operations.
    """
    def __init__(self,token_provider,budget_claim):
        if not callable(token_provider) or not callable(budget_claim):
            raise ValueError('Protected credentials and durable budget required')
        self.token_provider=token_provider;self.budget_claim=budget_claim
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())

    def __call__(self,plan):
        expected=request_plan(plan['operation'],plan['cabinet'],plan['campaign_id'],plan['start'],plan['end'],plan['requested_skus'])
        if plan!=expected:raise ValueError('Request scope tampered')
        if self.budget_claim(plan) is not True:raise PermissionError('Read quota not claimed')
        token=self.token_provider(plan['cabinet'])
        if not isinstance(token,str) or not token or any(x in token for x in ('\r','\n')):
            raise PermissionError('Protected credential unavailable')
        query=urllib.parse.urlencode(plan['query'])
        body=json.dumps(plan['body']).encode() if plan['body'] is not None else None
        request=urllib.request.Request(HOST+plan['path']+('?' + query if query else ''),data=body,
                                       headers={'Authorization':token,'Accept':'application/json','Content-Type':'application/json'},method=plan['method'])
        try:
            with self.opener.open(request,timeout=30) as response:
                raw=response.read(8*1024*1024+1)
                if len(raw)>8*1024*1024:raise ValueError('Response size limit')
                def redacted(value):
                    if isinstance(value,str):return value.replace(token,'[REDACTED]')
                    if isinstance(value,list):return [redacted(item) for item in value]
                    if isinstance(value,dict):return {redacted(key):redacted(item) for key,item in value.items()}
                    return value
                return redacted(json.loads(raw.decode()))
        except urllib.error.HTTPError as error:
            code=error.code;delays=[]
            for name in ('Retry-After','X-Ratelimit-Retry'):
                try:
                    value=Decimal(str(error.headers.get(name,'')))
                    if value.is_finite() and 0<=value<=Decimal('1e9'):delays.append(float(value))
                except InvalidOperation:pass
            error.close()
            raise ReadFailure(code,max(delays) if delays else None) from None


def positive(value):
    if type(value) is not int or not 1<=value<=9223372036854775807:
        raise ValueError('Exact positive integer identifier required')
    return value


def request_plan(operation,cabinet,campaign,start,end,skus=(),*,today=None):
    if operation not in READS or cabinet not in CABINETS:
        raise ValueError('Operation or cabinet denied')
    positive(campaign)
    begin,finish=date.fromisoformat(start),date.fromisoformat(end)
    today=today or datetime.now(ZoneInfo('Europe/Moscow')).date()
    if not begin<=finish<today or (finish-begin).days>=31:
        raise ValueError('Completed interval of at most 31 days required')
    if not isinstance(skus,(list,tuple)) or len(skus)>100:
        raise ValueError('At most 100 exact SKU identifiers per request')
    members=[positive(value) for value in skus]
    if len(set(members))!=len(members):raise ValueError('Duplicate SKU identifiers')
    method,path=READS[operation];query={};body=None
    if operation in ('campaign','statistics'):
        query={'advertIds':str(campaign)}
        if operation=='statistics':query.update(beginDate=start,endDate=end)
    elif operation in ('clusters','cluster_bids','minus_phrases'):
        if not members:raise ValueError('Verified campaign SKU composition required')
        if operation=='clusters':
            body={'from':start,'to':end,'items':[{'advertId':campaign,'nmId':sku} for sku in members]}
        else:body={'items':[{'advert_id':campaign,'nm_id':sku} for sku in members]}
    elif operation=='budget':body={'advertIds':[campaign]}
    else:query={'from':start,'to':end}
    return {'operation':operation,'cabinet':cabinet,'campaign_id':campaign,
            'host':HOST,'method':method,'path':path,'query':query,'body':body,
            'start':start,'end':end,'requested_skus':members}


def amount(value):
    if type(value) not in (int,float,Decimal):raise ValueError('Numeric value required; missing is not zero')
    try:result=Decimal(str(value))
    except InvalidOperation as exc:raise ValueError('Invalid numeric value') from exc
    if not result.is_finite() or result<0 or result>Decimal('1e18'):
        raise ValueError('Invalid nonnegative value')
    return result


def money(value):return format(value.quantize(Decimal('.01')),'f')


def counter(value):
    result=amount(value)
    if result!=result.to_integral_value():raise ValueError('Whole-number counters required')
    return result


def daily_growth(before,after):
    unavailable={'needs_diagnosis':None,'reason':'No adjacent comparable numeric observations'}
    keys=('campaign_id','cabinet','sku','month')
    if any(before.get(key) is None or before.get(key)!=after.get(key) for key in keys):return unavailable
    if before.get('period_verified') is not True or after.get('period_verified') is not True:return unavailable
    try:
        if date.fromisoformat(after['day'])-date.fromisoformat(before['day'])!=timedelta(days=1):return unavailable
        change=(amount(after['drr'])-amount(before['drr']))*100
    except (ValueError,TypeError,KeyError):return unavailable
    return {'needs_diagnosis':change>5,'change_pp':str(change),
            'from':before['day'],'to':after['day'],
            'basis':'change in observed monthly DRR; not isolated daily DRR',
            'does_not_authorize_mutation':True}


def analyse_statistics(payload,campaign,members,start,end):
    positive(campaign);members={positive(x) for x in members}
    begin,finish=date.fromisoformat(start),date.fromisoformat(end)
    rows=payload['rows']
    if not isinstance(rows,list):raise ValueError('Statistics rows required')
    if not rows:return {'status':'NO_DATA','spend':None,'is_profit':False}
    totals={};currencies=set();seen=set();direct_members=set();placements={}
    fields=('sum','sumPrice','views','clicks','atbs','orders','shks','canceled')
    for row in rows:
        if type(row.get('advertId')) is not int or row['advertId']!=campaign:
            raise ValueError('Campaign identity mismatch')
        nm=positive(row['nmId']);day=date.fromisoformat(row['date'])
        kind=row['conversionType'];placement=row['placement'];currency=row['currency']
        if kind not in ('direct','associated','multicard') or placement not in ('search','recommendation'):
            raise ValueError('Unknown conversion or placement')
        if not isinstance(currency,str) or len(currency)!=3 or not currency.isupper():raise ValueError('Currency required')
        if not begin<=day<=finish:raise ValueError('Statistics date outside request')
        identity=(campaign,nm,row['date'],placement,kind,currency)
        if identity in seen:raise ValueError('Duplicate statistics row')
        seen.add(identity);currencies.add(currency)
        values={field:(amount(row[field]) if field in ('sum','sumPrice') else counter(row[field])) for field in fields}
        if kind=='direct':
            if nm not in members:raise ValueError('Direct SKU outside verified campaign')
            direct_members.add(nm)
        elif values['sum'] or values['clicks']:
            raise ValueError('Non-direct conversion must not add spend or clicks')
        target=totals.setdefault(kind,{field:Decimal(0) for field in fields})
        group=placements.setdefault(placement,{field:Decimal(0) for field in fields})
        for field in fields:target[field]+=values[field];group[field]+=values[field]
    if len(currencies)!=1:raise ValueError('Mixed currencies')
    spend=sum((x['sum'] for x in totals.values()),Decimal(0))
    ordered=sum((x['sumPrice'] for x in totals.values()),Decimal(0))
    def summary(value):
        return {'spend':money(value['sum']),'order_sum':money(value['sumPrice']),
                **{field:int(value[field]) if value[field]==int(value[field]) else str(value[field]) for field in fields[2:]}}
    return {'status':'OBSERVED_ROWS','currency':next(iter(currencies)),
            'spend':money(spend),'attributed_order_sum':money(ordered),
            'raw_attributed_drr_percent':money(spend/ordered*100) if ordered else None,
            'conversion_types':{key:summary(value) for key,value in totals.items()},
            'placements':{key:summary(value) for key,value in placements.items()},
            'members_without_direct_rows':sorted(members-direct_members),
            'coverage':'provider returned rows; missing SKU/day is not a measured zero',
            'date_from':start,'date_to':end,'is_profit':False,'table_coefficient_applied':False}


def analyse_clusters(payload,campaign,members,start,end):
    groups={};seen=set();begin,finish=date.fromisoformat(start),date.fromisoformat(end)
    for item in payload['items']:
        if type(item.get('advertId')) is not int or item['advertId']!=campaign or positive(item['nmId']) not in members:
            raise ValueError('Cluster identity mismatch')
        for daily in item.get('dailyStats',[]):
            if not begin<=date.fromisoformat(daily['date'])<=finish:raise ValueError('Cluster date mismatch')
            row=daily['stat'];term=row['normQuery']
            if not isinstance(term,str) or not term.strip():raise ValueError('Cluster name required')
            identity=(item['nmId'],daily['date'],term)
            if identity in seen:raise ValueError('Duplicate cluster row')
            seen.add(identity)
            group=groups.setdefault((item['nmId'],term),dict(spend=Decimal(0),clicks=Decimal(0),atbs=Decimal(0),orders=Decimal(0),views=Decimal(0)))
            for field in ('spend','clicks','atbs','orders'):
                group[field]+=(amount(row[field]) if field=='spend' else counter(row[field]))
            views=row.get('views')
            if views is not None:views=counter(views)
            if views is None or group['views'] is None:group['views']=None
            else:group['views']+=views
    findings=[]
    for (sku,term),value in groups.items():
        if value['spend']>0 and value['orders']==0:
            findings.append({'sku':sku,'cluster':term,'spend':money(value['spend']),
                             'clicks':int(value['clicks']),'carts':int(value['atbs']),
                             'orders':0,'views':None if value['views'] is None else int(value['views']),
                             'finding':'observed spending without recorded orders; not proven irrelevance',
                             'next_step':'Check relevance and sample size; consider exclusion only if irrelevance is confirmed',
                             'mutation_allowed':False})
    findings.sort(key=lambda row:Decimal(row['spend']),reverse=True)
    return findings


def collect(cabinet,campaign,start,end,*,transport=None,evidence_writer=None):
    first=request_plan('campaign',cabinet,campaign,start,end)
    if transport is None:raise PermissionError('Protected advertising read transport is not installed')
    if isinstance(transport,HTTPSReadTransport) and not callable(evidence_writer):
        raise PermissionError('Live reads require a durable private evidence writer')
    def read(plan):
        payload=transport(plan)
        if evidence_writer is not None:evidence_writer({'request':plan,'payload':payload,'validated':False,'observed_at':datetime.now(ZoneInfo('Europe/Moscow')).isoformat()})
        if not isinstance(payload,dict):raise ValueError('JSON response object required')
        return payload
    metadata=read(first)
    adverts=metadata['adverts']
    if 'next' not in metadata or len(adverts)!=1 or type(adverts[0].get('advertId')) is not int or adverts[0]['advertId']!=campaign or metadata['next']!='':
        raise ValueError('Incomplete or ambiguous campaign metadata')
    advert=adverts[0];payment=advert['settings']['paymentType']
    if payment not in ('cpc','cpm'):raise ValueError('Unknown payment type')
    members=[positive(row['nmId']) for row in advert['nms']]
    if not members or len(members)!=len(set(members)):raise ValueError('Campaign composition unconfirmed')
    stats=analyse_statistics(read(request_plan('statistics',cabinet,campaign,start,end)),campaign,members,start,end)
    if stats.get('currency') is not None and stats['currency']!=advert['currency']:raise ValueError('Metadata/statistics currency mismatch')
    findings=[];cluster_members=set()
    for offset in range(0,len(members),100):
        batch=members[offset:offset+100]
        payload=read(request_plan('clusters',cabinet,campaign,start,end,batch))
        findings.extend(analyse_clusters(payload,campaign,batch,start,end))
        cluster_members.update(item['nmId'] for item in payload['items'] if item.get('dailyStats'))
    findings.sort(key=lambda row:Decimal(row['spend']),reverse=True)
    missing=sorted(set(members)-cluster_members)
    partial=bool(missing or stats.get('members_without_direct_rows') or stats['status']=='NO_DATA')
    return {'status':'PARTIAL' if partial else 'ANALYSED_SUPPLIED_TRANSPORT_RESPONSES','cabinet':cabinet,'campaign_id':campaign,
            'payment_type':payment,'placements':advert['settings'].get('placements'),
            'campaign_skus':members,'statistics':stats,'cluster_findings':findings,
            'cluster_members_without_data':missing,
            'cause_status':'not_established','mutations_authorized':False,
            'bid_action_condition':'Cluster bid changes only for supported CPM/manual mode, after separate authorization',
            'source_warning':'Transport authentication, freshness and complete account scope require independent live acceptance'}


def main(argv=None):
    import argparse
    from pathlib import Path
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('plan','summarise'))
    parser.add_argument('--operation',choices=tuple(READS),default='statistics')
    parser.add_argument('--cabinet',choices=CABINETS,required=True)
    parser.add_argument('--campaign-id',type=int,required=True)
    parser.add_argument('--from',dest='start',required=True)
    parser.add_argument('--to',dest='end',required=True)
    parser.add_argument('--skus',type=int,nargs='*',default=[])
    parser.add_argument('--input',type=Path)
    args=parser.parse_args(argv)
    try:
        plan=request_plan(args.operation,args.cabinet,args.campaign_id,args.start,args.end,args.skus)
        if args.action=='plan':result={'status':'PLAN_NOT_SENT','provider_calls':0,'request':plan}
        else:
            if args.input is None:parser.error('--input required for summarise')
            result=analyse_statistics(json.loads(args.input.read_text()),args.campaign_id,args.skus,args.start,args.end)
            result['source_verified_live']=False
        print(json.dumps(result,ensure_ascii=False));return 0
    except (ValueError,TypeError,KeyError,OSError) as exc:
        print(json.dumps({'status':'UNAVAILABLE','error_type':type(exc).__name__}));return 2


if __name__=='__main__':
    raise SystemExit(main())

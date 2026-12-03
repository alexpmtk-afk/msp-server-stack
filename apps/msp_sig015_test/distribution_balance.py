"""Cross-platform FBS balance used only for a diagnostic conclusion."""
from decimal import Decimal,InvalidOperation
import json,time
from datetime import timedelta
from typing import Any
try:
    from . import worker as base
    from . import msp_diag as diagnostics
except ImportError:
    import worker as base
    import msp_diag as diagnostics
RULE='SIG015_SHARED_FBS_DISTRIBUTION_BALANCE_V2_20261130'
MESSAGE='Общего остатка недостаточно для всех связанных карточек. Остаток распределён на другие карточки.'

def number(value):
    if isinstance(value,bool):raise ValueError('Boolean is not stock')
    q=Decimal(str(value))
    if not q.is_finite() or q<0:raise ValueError('Invalid stock')
    return q

def assess(company,rows):
    result: dict=dict(rule=RULE,confirmed=False,allocated=None,company=company,difference=None)
    seen={}
    try:
        total=number(company)
        for r in rows:
            key=tuple(r.get(k) for k in ('marketplace','blockid','product_id','warehouse_id','chrtID'))
            q=number(r['quantity'])
            if key in seen and seen[key]!=q:raise ValueError('Conflicting observations')
            seen[key]=q
        allocated=sum(seen.values(),Decimal(0));difference=total-allocated
        result.update(allocated=float(allocated),company=float(total),difference=float(difference),confirmed=allocated>0 and difference<=2)
    except (ValueError,TypeError,KeyError,InvalidOperation):result['reason']='unknown_or_conflicting_quantity'
    return result

def identity(data,target):
    actual=data.get('target',{});kind='nmID' if target['marketplace']=='wb' else 'product_id'
    if (actual.get('marketplace')!=target['marketplace'] or actual.get('blockid')!=target['blockid']
        or actual.get(kind)!=target['product_id'] or str(actual.get('offer_id','')).casefold()!=target['offer_id_mp'].casefold()):
        raise ValueError('Related card identity mismatch')
    cards=data.get('cards',[])
    if not cards:raise ValueError('No exact related card')
    for card in cards:
        seller=card.get('vendorCode' if target['marketplace']=='wb' else 'offer_id','')
        if (card.get('blockid_id')!=target['blockid'] or card.get(kind)!=target['product_id']
            or str(seller).casefold()!=target['offer_id_mp'].casefold()):
            raise ValueError('Related card row mismatch')
    return cards

def params(target,**extra):
    args=dict(marketplace=target['marketplace'],blockid=target['blockid'],offer_id=target['offer_id_mp'])
    args['nmID' if target['marketplace']=='wb' else 'product_id']=target['product_id']
    return dict(args,**extra)

def warehouse_number(data,job):
    live=data.get('live_stock');wid=job['warehouse_id'];size=job.get('chrtID')
    if isinstance(live,dict):
        if live.get('warehouse_id')!=wid or (size is not None and live.get('chrtID')!=size):raise ValueError('Related warehouse/size mismatch')
        if live.get('stock') is not None:return float(number(live['stock'])),'live'
    values=[]
    for row in data.get('cached_stocks',[]):
        if row.get('warehouse_id')!=wid or (size is not None and row.get('chrtID')!=size):continue
        raw=row.get('amount',row.get('present',row.get('stock')))
        if raw is not None:values.append(number(raw))
    if len(set(values))>1:raise ValueError('Conflicting cached warehouse values')
    return (float(values[0]),'cached') if values else (None,'unknown')

def schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS sig015_distribution_scans(
        signal_id INTEGER NOT NULL,article TEXT NOT NULL,payload_json TEXT NOT NULL,updated_at TEXT NOT NULL,
        PRIMARY KEY(signal_id,article))''');db.commit()

def save(w,sid,article,state):
    w.db.execute('''INSERT INTO sig015_distribution_scans VALUES(?,?,?,?)
        ON CONFLICT(signal_id,article) DO UPDATE SET payload_json=excluded.payload_json,updated_at=excluded.updated_at''',
        (sid,article,base.js(state),w.clock()));w.db.commit()


def source_present(item,e,targets):
    market='ozon' if item['marketplace']=='oz' else 'wb'
    pid=e.get('raw',{}).get('fbs',{}).get('target',{}).get('product_id') if market=='ozon' else item['sku']
    return pid is not None and any(t.get('marketplace')==market and t.get('blockid')==base.BLOCKS[item['store']]
        and str(t.get('product_id'))==str(pid) for t in targets)

@diagnostics.traced('sig015','shared_distribution_balance')
def step(w,item,source,e,*,monotonic=time.monotonic):
    """Resume a shared signal/article scan. None means waiting, never success.

    Each request intent is committed first. Transport errors propagate to the
    signal-wide MCP gate; pure unknown quantities have their own five reads.
    """
    reads=w.settings.get('distribution_slice_reads',6)
    if type(reads) is not int or not 1<=reads<=24:raise ValueError('Distribution slice must be 1..24 reads')
    started=monotonic()
    schema(w.db);sid=source['id'];article=e['catalog']['internal_article']
    row=w.db.execute('SELECT payload_json FROM sig015_distribution_scans WHERE signal_id=? AND article=?',(sid,article)).fetchone()
    state: dict[str,Any]=json.loads(row[0]) if row else dict(rule=RULE,state='reading',index=0,jobs=[dict(kind='catalog')],rows=[],history=[])
    if not row and w.settings.get('initial_read_reuse') is True:state['initial_read_reuse']='SIG015_INITIAL_READ_REUSE_V1_20261203'
    initial_sources={}
    def store():save(w,sid,article,state)
    if 'targets' in state and not source_present(item,e,state['targets']):
        return dict(state='unknown',confirmed=False,rule=RULE,reason='Source card absent from related catalog',scan=dict(signal_id=sid,article=article))
    if state['state']=='unknown':return dict(state='unknown',confirmed=False,rule=RULE,reason=state['reason'],scan=dict(signal_id=sid,article=article))
    # A bounded slice shares progress among every zero-SKU of the same signal.
    network_reads=0;logical_steps=0
    while network_reads<reads and logical_steps<256:
        logical_steps+=1
        if monotonic()-started>=120:break
        if state['index']>=len(state['jobs']):state['state']='complete';store();break
        ready=next((i for i in range(state['index'],len(state['jobs'])) if not state['jobs'][i].get('next_at') or base.stamp(w.clock())>=base.stamp(state['jobs'][i]['next_at'])),None)
        if ready is None:return None
        if ready!=state['index']:state['jobs'].insert(state['index'],state['jobs'].pop(ready))
        job=state['jobs'][state['index']]
        if job['kind']=='catalog':
            tool='marketplaces_dimensions_preview';args=dict(offer_id=article,length_cm=1,width_cm=1,height_cm=1,weight_g=1)
        else:
            tool='marketplaces_stock_get';args=params(job['target'],refresh=job['kind']!='discover')
            if job['kind']=='stock':
                args['warehouse_id']=job['warehouse_id']
                if job.get('chrtID') is not None:args['chrtID']=job['chrtID']
                if job.get('control'):args.pop('offer_id')
        borrowed=None
        if state.get('initial_read_reuse')=='SIG015_INITIAL_READ_REUSE_V1_20261203' and job['kind'] in ('discover','stock'):
            try:
                try:from .initial_read_reuse import load,select
                except ImportError:from initial_read_reuse import load,select
                key=base.js(job['target'])
                if key not in initial_sources:initial_sources[key]=load(w,sid,article,state.get('catalog',{}).get('qrsite_scope'),job['target'])
                borrowed=select(initial_sources[key],job)
            except Exception as exc:diagnostics.record_error('sig015','initial_read_reuse_lookup',exc,dict(signal_id=sid))
        if borrowed:
            attempt=job.get('attempt',0);data=borrowed['data']
            job['initial_read_reuse']=dict(borrowed['proof'],reused_at=w.clock())
            state['history'].append(dict(index=state['index'],attempt=attempt,tool=tool,args=args,
                outcome='reused_initial',api_sent=False,initial_read_reuse=job['initial_read_reuse']))
            store()
        else:
            network_reads+=1
            attempt=job.get('attempt',0) if job.get('inflight') else job.get('attempt',0)+1
            job.update(attempt=attempt,inflight=True,next_at=(base.stamp(w.clock())+timedelta(seconds=120)).isoformat())
            state['history'].append(dict(index=state['index'],attempt=attempt,started_at=w.clock(),tool=tool,args=args))
            store()
            with diagnostics.span('sig015','distribution_read',dict(signal_id=sid,tool=tool,attempt=attempt,product_id=args.get('product_id'),nmID=args.get('nmID'),warehouse_id=args.get('warehouse_id'))):
                data=w.mcp(tool,args)
            job['inflight']=False;job['next_at']=None
            state['history'][-1].update(completed_at=w.clock(),outcome='response')
        try:
            if job['kind']=='catalog':
                if data.get('status')!='ready' or data.get('offer_id')!=article or any(data.get(k) for k in ('next_arguments','next','has_more')):raise ValueError('Incomplete related-card catalog')
                targets={}
                for target in data.get('targets',[]):
                    if (target.get('marketplace') not in ('wb','ozon') or type(target.get('blockid')) is not int
                        or target['blockid']<=0 or type(target.get('product_id')) is not int or target['product_id']<=0
                        or not isinstance(target.get('offer_id_mp'),str) or not target['offer_id_mp']
                        or str(target.get('offer_id','')).casefold()!=article.casefold()):raise ValueError('Invalid related-card mapping')
                    key=(target['marketplace'],target['blockid'],target['product_id'])
                    if key in targets and targets[key]['offer_id_mp']!=target['offer_id_mp']:raise ValueError('Conflicting related-card mapping')
                    targets[key]=target
                if not source_present(item,e,targets.values()):raise ValueError('Source card absent from related catalog')
                state['catalog']=data;state['targets']=list(targets.values())
                state['jobs'].extend(dict(kind='discover',target=t) for t in targets.values())
            elif job['kind']=='discover':
                target=job['target'];cards=identity(data,target);warehouses={};excluded=set()
                for wh in data.get('warehouses',[]):
                    if str(wh.get('warehouse_type','')).lower() in ('fbo','fbw','fbo_stock'):
                        excluded.add(wh.get('warehouse_id'));continue
                    wid=wh.get('warehouse_id')
                    if type(wid) is not int or wid<=0:raise ValueError('Invalid warehouse id')
                    warehouses[wid]=wh
                for cached in data.get('cached_stocks',[]):
                    wid=cached.get('warehouse_id')
                    if wid in excluded:continue
                    if type(wid) is not int or wid<=0:raise ValueError('Invalid cached warehouse id')
                    warehouses.setdefault(wid,dict(warehouse_id=wid,name=str(wid)))
                sizes={card.get('chrtID') for card in cards} if target['marketplace']=='wb' else {None}
                if target['marketplace']=='wb' and any(type(size) is not int or size<=0 for size in sizes):raise ValueError('Unresolved WB size')
                if not warehouses:raise ValueError('No complete warehouse coverage')
                state['jobs'].extend(dict(kind='stock',target=target,warehouse_id=wid,name=wh.get('name',str(wid)),chrtID=size) for wid,wh in warehouses.items() for size in sorted(sizes,key=str))
                job['response']=data
            else:
                target=job['target'];identity(data,target);q,provenance=warehouse_number(data,job)
                job['response']=data
                if q is None and attempt<5:
                    job['next_at']=(base.stamp(w.clock())+timedelta(seconds=120)).isoformat();store();continue
                if target['marketplace']=='ozon' and q is not None and not job.get('control'):
                    job.update(control=True,first_quantity=q,first_response=data,attempt=0);store();continue
                if job.get('control') and (q is None or q!=job['first_quantity']):raise ValueError('Independent Ozon control is not confirmed')
                state['rows'].append(dict(marketplace=target['marketplace'],blockid=target['blockid'],product_id=target['product_id'],
                    sku=target['product_id'] if target['marketplace']=='wb' else (data.get('live_stock') or {}).get('sku'),
                    article=target['offer_id_mp'],warehouse_id=job['warehouse_id'],warehouse_name=job['name'],chrtID=job.get('chrtID'),
                    quantity=q if q is not None else 0,assumed_zero=q is None,source=provenance,attempts=attempt,
                    checked_at=data.get('live_checked_at'),raw=data,first_response=job.get('first_response')))
                if job.get('initial_read_reuse'):state['rows'][-1]['initial_read_reuse']=job['initial_read_reuse']
            state['index']+=1;store()
        except (ValueError,KeyError,TypeError,InvalidOperation) as exc:
            state.update(state='unknown',reason=str(exc));store()
            return dict(rule=RULE,state='unknown',confirmed=False,reason=str(exc),scan=dict(signal_id=sid,article=article))
    if state['index']<len(state['jobs']):return None
    state['state']='complete';store()
    result=assess(e['actual']['company']['quantity'],state['rows'])
    result.update(state='complete',article=article,targets=state['targets'],rows=state['rows'],
        scan=dict(signal_id=sid,article=article),has_assumptions=any(r['assumed_zero'] for r in state['rows']))
    return result

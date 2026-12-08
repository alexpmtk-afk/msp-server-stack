"""Proven initial reads used for the same signal's read-only allocation scan."""
import json,copy
from typing import Any
try:from . import worker as base
except ImportError:import worker as base
RULE='SIG015_INITIAL_READ_REUSE_V1_20261203'


def load(w,sid,article,scope,target):
    if not isinstance(scope,dict) or not scope or not all(type(scope.get(k)) is int for k in ('company_id','department_id')):return None
    market=target.get('marketplace');pid=target.get('product_id');block=target.get('blockid')
    if market not in ('wb','ozon') or type(pid) is not int or type(block) is not int:return None
    stores=[k for k,v in base.BLOCKS.items() if v==block]
    if len(stores)!=1:return None
    path='$.before.raw.fbs.target.'+('nmID' if market=='wb' else 'product_id')
    rows=w.db.execute('''SELECT i.item_key,i.sku,o.state,o.payload_json FROM sig015_test_items i
        JOIN sig015_live_operations o USING(item_key) WHERE i.signal_id=? AND o.signal_id=?
        AND i.marketplace=? AND i.store=? AND json_extract(o.payload_json,?)=?''',
        (sid,sid,'wb' if market=='wb' else 'oz',stores[0],path,pid)).fetchmany(2)
    if len(rows)!=1:return None
    row=rows[0];obj=json.loads(row['payload_json']);e=obj.get('before',{});retry=obj.get('read_retry',{})
    if (row['state'] not in ('reading','checked','finished') or obj.get('state')!=row['state']
        or any(k in obj for k in ('request_key','job_id','human_decision','submitted_at'))
        or retry.get('rule')!='SIG015_STOCK_READ_RETRY_5X120_V1_20261123' or retry.get('inflight')
        or type(retry.get('attempts',{}).get('fbs')) is not int or not 1<=retry['attempts']['fbs']<=5
        or 'fbs' in retry.get('blocked',[]) or e.get('identity_resolution',{}).get('state')!='confirmed'
        or e.get('source',{}).get('id')!=sid or e.get('catalog',{}).get('internal_article')!=article or 'identity' in e.get('errors',{})
        or e.get('actual',{}).get('fbs',{}).get('report_only')):return None
    errors=str(e.get('errors',{})).casefold()
    if any(s in errors for s in ('http401','http403','http 401','http 403','access denied','permission','unauthorized','forbidden')):return None
    source=dict(item_key=row['item_key'],sku=row['sku'],signal_id=sid,target=target,scope=scope,evidence=e)
    if not valid(e.get('raw',{}).get('fbs'),source):return None
    return source


def valid(data,source):
    if not isinstance(data,dict) or base.js(data.get('qrsite_scope'))!=base.js(source['scope']) or data.get('live_error') is not None or 'live_error' not in data:return False
    if any(data.get(k) for k in ('next_arguments','next','has_more')):return False
    t=source['target'];kind='nmID' if t['marketplace']=='wb' else 'product_id';actual=data.get('target',{});cards=data.get('cards',[])
    if type(actual.get('blockid')) is not int or type(actual.get(kind)) is not int:return False
    if (actual.get('marketplace')!=t['marketplace'] or actual.get('blockid')!=t['blockid']
        or actual.get(kind)!=t['product_id'] or actual.get('offer_id')!=t['offer_id_mp'] or len(cards)!=1):return False
    card=cards[0];seller=card.get('vendorCode' if t['marketplace']=='wb' else 'offer_id')
    if type(card.get('blockid_id')) is not int or type(card.get(kind)) is not int:return False
    if (card.get('blockid_id')!=t['blockid'] or card.get(kind)!=t['product_id'] or seller!=t['offer_id_mp']
        or card.get('id') not in actual.get('card_ids',[])):return False
    if t['marketplace']=='wb' and (str(t['product_id'])!=source['sku'] or type(card.get('chrtID')) is not int):return False
    return True


def select(source,job):
    if (not source or job.get('target')!=source['target'] or job.get('attempt',0)!=0
        or job.get('inflight') or job.get('control') or job.get('kind') not in ('discover','stock')):return None
    e=source['evidence'];purpose='same_signal_discovery'
    if job['kind']=='discover':
        data=e.get('raw',{}).get('fbs_discovery')
    else:
        purpose='same_signal_addressed_stock'
        rows=[r for r in e.get('warehouse_scan',{}).get('rows',[]) if r.get('warehouse_id')==job['warehouse_id']]
        if len(rows)!=1:return None
        row=rows[0]
        if (row.get('verified') is not True or row.get('assumed_zero') or row.get('accounted',{}).get('assumed_zero')):return None
        primary=e.get('actual',{}).get('fbs',{}).get('warehouse_id')==job['warehouse_id']
        data=e.get('raw',{}).get('fbs') if primary else row.get('raw')
        if not valid(data,source):return None
        stock=data.get('live_stock')
        if not isinstance(stock,dict) or stock.get('warehouse_id')!=job['warehouse_id']:return None
        try:
            if base.quantity(stock.get('stock'))!=base.quantity(row.get('quantity')):return None
            if primary and base.quantity(e['actual']['fbs'].get('quantity'))!=base.quantity(stock.get('stock')):return None
        except (ValueError,TypeError):return None
        for observation in (e.get('raw',{}).get('fbs_discovery'),e.get('identity_resolution',{}).get('current_card')):
            if not isinstance(observation,dict) or observation.get('target')!=data['target']:continue
            other=observation.get('live_stock')
            if not isinstance(other,dict) or other.get('warehouse_id')!=job['warehouse_id'] or other.get('chrtID')!=stock.get('chrtID'):continue
            try:conflict=base.quantity(other.get('stock'))!=base.quantity(stock.get('stock'))
            except (ValueError,TypeError):continue
            if conflict:return None
        if source['target']['marketplace']=='wb':
            if stock.get('chrtID')!=job.get('chrtID') or data['cards'][0].get('chrtID')!=job.get('chrtID'):return None
        else:
            if str(stock.get('sku'))!=source['sku']:return None
            control=e.get('raw',{}).get('fbs_control') if primary else row.get('control')
            if not valid(control,source) or control.get('target')!=data['target'] or control['cards'][0].get('id')!=data['cards'][0].get('id'):return None
            cs=control.get('live_stock')
            if not isinstance(cs,dict) or cs.get('warehouse_id')!=job['warehouse_id'] or str(cs.get('sku'))!=source['sku']:return None
            try:
                if base.quantity(cs.get('stock'))!=base.quantity(stock.get('stock')):return None
            except (ValueError,TypeError):return None
    if not valid(data,source):return None
    return dict(data=copy.deepcopy(data),proof=dict(rule=RULE,purpose=purpose,source_signal_id=source['signal_id'],
        source_item_key=source['item_key'],observed_at=data.get('live_checked_at'),observed_timezone=data.get('timezone'),new_measurement=False,mcp_calls=0))

"""MSK daily result reuse; business history is never purged."""
import hashlib,json,re
from datetime import timedelta
from decimal import Decimal,InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo
try:
    from . import worker as base
except ImportError:
    import worker as base

RULE='SIG015_DAILY_IDENTICAL_RESULT_REUSE_V1_20261201'


def known(value):
    if isinstance(value,bool) or not isinstance(value,(int,float,Decimal)):return False
    try:return Decimal(str(value)).is_finite() and value>=0
    except (InvalidOperation,ValueError,TypeError):return False


def canonical(obj):
    """Normalize amounts only; literal card/warehouse identifiers stay intact."""
    if isinstance(obj,list):return [canonical(v) for v in obj]
    if not isinstance(obj,dict):return obj
    return {k:(format(Decimal(str(v)).normalize(),'f') if k in
        ('quantity','cached_quantity','allocated','company','difference') and isinstance(v,(int,float,Decimal))
        and not isinstance(v,bool) else canonical(v)) for k,v in obj.items()}


def signature(e):
    """Compare business facts, not observation dates, jobs or delivery IDs."""
    facts=set(e.get('facts',[]))
    if (e.get('daily_reuse') or e.get('rule_mode')!='LIVE'
        or e.get('outcome_status') not in ('already_equal','updated','pending')
        or e.get('result')=='read_error' or e.get('errors')
        or not facts or not facts<={'situation1','situation2','situation3','situation4','situation6','situation8'}
        or e.get('operation_request_key') or e.get('human_decision')
        or e.get('google_journal',{}).get('state')!='confirmed'):
        return None
    if e.get('outcome_status')=='pending' and not facts.intersection({'situation3','situation4','situation6'}):return None
    actual=e.get('actual',{})
    if not all(known(actual.get(k,{}).get('quantity')) for k in ('company','fbs','fbo')):return None
    if any(v.get('assumed_zero') or not known(v.get('quantity')) for v in e.get('accounted',{}).values()):return None
    balance=e.get('distribution_balance',{})
    if balance and (balance.get('state')!='complete' or balance.get('has_assumptions')
        or any(r.get('assumed_zero') or not known(r.get('quantity')) for r in balance.get('rows',[]))):return None
    if any(r.get('assumed_zero') or r.get('accounted',{}).get('assumed_zero')
        or not known(r.get('quantity')) for r in e.get('warehouse_scan',{}).get('rows',[])):return None
    def fields(obj,names):return {k:obj[k] for k in names if k in obj}
    data: dict[str,Any]=dict(facts=sorted(facts),rule=e.get('rule_id'),article=e.get('catalog',{}).get('internal_article'),
        actual={k:fields(v,('quantity','blockid','warehouse_id','chrtID','report_only')) for k,v in actual.items()},
        accounted={k:fields(v,('quantity','assumed_zero')) for k,v in e.get('accounted',{}).items()},
        exception=fields(e.get('exception_check',{}),('verified','active','reason')),
        override=fields(e.get('real_stocks_override',{}),('state','quantity','comment')),
        balance=fields(e.get('distribution_balance',{}),('rule','state','confirmed','allocated','company','difference')),
        sale=fields(e.get('sale_reason_assessment',{}),('state','raw')),
        action=re.sub(r'Проверка: \d{2}\.\d{2}\.\d{4} в \d{2}:\d{2} МСК\.', 'Проверка: <исходное время>.',e.get('final_action','')))
    rows=e.get('warehouse_scan',{}).get('rows',[])
    data['warehouses']=sorted([fields(r,('warehouse_id','chrtID','quantity','cached_quantity','verified','accounted')) for r in rows],key=base.js)
    data['balance']['targets']=sorted([fields(t,('marketplace','blockid','product_id','offer_id','offer_id_mp')) for t in balance.get('targets',[])],key=base.js)
    data['balance']['rows']=sorted([fields(r,('marketplace','blockid','product_id','sku','article','warehouse_id','chrtID','quantity','assumed_zero','source')) for r in balance.get('rows',[])],key=base.js)
    if not data['article'] or not data['action']:return None
    return hashlib.sha256(base.js(canonical(data)).encode()).hexdigest()


def day(value):
    return base.stamp(value).astimezone(ZoneInfo('Europe/Moscow')).date()


def initialize(w):
    w.db.execute('''CREATE TABLE IF NOT EXISTS sig015_daily_result_index(
        item_key TEXT PRIMARY KEY,signal_id INTEGER NOT NULL,source_day TEXT NOT NULL,
        marketplace TEXT NOT NULL,store TEXT NOT NULL,sku TEXT NOT NULL,
        signature TEXT,completed_at TEXT NOT NULL)''')
    refresh(w)


def refresh(w):
    today=day(w.clock());lower=(today-timedelta(days=2)).isoformat()
    start=(today-timedelta(days=2)).isoformat()+'T00:00:00+03:00'
    with w.db:
        w.db.execute('DELETE FROM sig015_daily_result_index WHERE source_day<?',(lower,))
        w.db.execute("DELETE FROM sig015_daily_result_index WHERE item_key NOT IN (SELECT item_key FROM sig015_test_items WHERE state='done')")
        for r in w.db.execute('''SELECT i.*,s.received_at FROM sig015_test_items i
            JOIN signals s ON s.id=i.signal_id WHERE i.state='done' AND s.type='SIG-015'
            AND s.chat_id=? AND s.historical=0 AND s.received_at>=?''',
            (str(base.CHANNEL),base.stamp(start).isoformat())).fetchall():
            source_day=day(r['received_at']).isoformat()
            if not lower<=source_day<=today.isoformat() or not r['completed_at']:continue
            e=json.loads(r['evidence_json'] or '{}')
            if e.get('daily_reuse'):
                w.db.execute('DELETE FROM sig015_daily_result_index WHERE item_key=?',(r['item_key'],))
                continue  # A copy is never a new observation or invalidation.
            w.db.execute('''INSERT INTO sig015_daily_result_index VALUES(?,?,?,?,?,?,?,?)
                ON CONFLICT(item_key) DO UPDATE SET signature=excluded.signature,completed_at=excluded.completed_at''',
                (r['item_key'],r['signal_id'],source_day,r['marketplace'],r['store'],r['sku'],signature(e),r['completed_at']))


def apply(w,item,source):
    """Only a not-yet-started later signal may reuse two completed exact cards."""
    if not w.settings.get('daily_result_reuse') or w.load_operation(item['item_key']):return False
    today=day(source['received_at'])
    if today!=day(w.clock()) or not item['sku'] or any(p.get('diagnostic') for p in json.loads(item['positions_json'])):return False
    initialize(w)
    signals=w.db.execute("SELECT id,received_at FROM signals WHERE type='SIG-015' AND chat_id=? AND historical=0",(str(base.CHANNEL),)).fetchall()
    mornings=sorted((r for r in signals if day(r['received_at'])==today),key=lambda r:(base.stamp(r['received_at']),r['id']))
    yesterday=sorted((r for r in signals if day(r['received_at'])==today-timedelta(days=1)),key=lambda r:(base.stamp(r['received_at']),r['id']))
    if not mornings or not yesterday:return False
    morning=mornings[0];previous=yesterday[-1]
    if base.stamp(source['received_at'])<=base.stamp(morning['received_at']):return False
    identity=(item['marketplace'],item['store'],item['sku'])
    def anchor(sid):
        return w.db.execute('''SELECT x.*,i.evidence_json,i.positions_json FROM sig015_daily_result_index x
            JOIN sig015_test_items i ON i.item_key=x.item_key
            WHERE i.state='done' AND x.signal_id=? AND x.marketplace=? AND x.store=? AND x.sku=?''',(sid,*identity)).fetchone()
    a,b=anchor(morning['id']),anchor(previous['id'])
    if not a or not b or not a['signature'] or a['signature']!=b['signature']:return False
    # Neither a new signal nor caching may bypass unfinished business/deliveries.
    if w.db.execute('''SELECT 1 FROM sig015_live_operations o JOIN sig015_test_items i USING(item_key)
        WHERE i.marketplace=? AND i.store=? AND i.sku=? AND o.state NOT IN ('finished')''',identity).fetchone():return False
    prior=w.db.execute('''SELECT i.*,s.received_at FROM sig015_test_items i JOIN signals s ON s.id=i.signal_id
        WHERE s.type='SIG-015' AND s.chat_id=? AND s.historical=0
        AND i.marketplace=? AND i.store=? AND i.sku=?''',(str(base.CHANNEL),*identity)).fetchall()
    for r in prior:
        at=base.stamp(r['received_at'])
        if not base.stamp(previous['received_at'])<=at<base.stamp(source['received_at']):continue
        if r['state']!='done':return False
        try:from .partial_batches import exists as staged, complete as stage_complete
        except ImportError:from partial_batches import exists as staged, complete as stage_complete
        if staged(w.db,r['signal_id']):
            if not stage_complete(w.db,r['signal_id']):return False
        else:
            deliveries=w.db.execute('SELECT destination,part,state,verified_at FROM sig015_test_outbox WHERE signal_id=?',(r['signal_id'],)).fetchall()
            if not deliveries or any(d['state']!='sent' or not d['verified_at'] for d in deliveries):return False
            owner=sorted(d['part'] for d in deliveries if d['destination']=='owner')
            discussion=sorted(d['part'] for d in deliveries if d['destination']=='discussion')
            if not owner or owner!=discussion or owner!=list(range(1,len(owner)+1)):return False
        observed=json.loads(r['evidence_json'] or '{}')
        if day(r['received_at'])==today and not observed.get('daily_reuse') and signature(observed)!=a['signature']:return False
    e=json.loads(a['evidence_json']);rendered=w.detail(dict(item),e)
    e['source']=source;e['original_positions']=json.loads(item['positions_json'])
    e['daily_reuse']=dict(rule=RULE,morning_signal_id=a['signal_id'],previous_signal_id=b['signal_id'],
        morning_item_key=a['item_key'],previous_item_key=b['item_key'],signature=a['signature'],
        morning_source_at=morning['received_at'],reused_at=w.clock(),new_measurement=False,
        detail=rendered,google_write=False,mcp_calls=0)
    obj=dict(final=e,daily_reuse=e['daily_reuse'])
    w.save(item,obj,'finished')
    with w.db:
        w.db.execute("UPDATE sig015_test_items SET state='done',evidence_json=?,completed_at=? WHERE item_key=?",
            (base.js(e),w.clock(),item['item_key']))
    return True

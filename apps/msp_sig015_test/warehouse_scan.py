"""Exact-card seller warehouse coverage; never adds different stocks together."""
from typing import Any
try:
    from . import worker as base
except ImportError:
    import worker as base
RULE='SIG015_ALL_SELLER_WAREHOUSES_V1_20261125'

def account_exhausted(e,proof,now):
    """Owner26.11: unknown OTHER warehouse after5 reads counts0 for S5 only.

    Real primary FBS0, fresh company>3, exact active sale exception and fresh
    pre-command reads remain mandatory. Unknown primary never authorizes S5.
    """
    rule='SIG015_OTHER_WAREHOUSE_UNKNOWN_ZERO_AFTER5_V1_20261126'
    scan=e.get('warehouse_scan',{});rows=scan.get('rows',[]);errors=e.get('errors',{})
    if not rows or scan.get('errors') or scan.get('known_positive') or 'identity' in errors:return e
    blocked=('403','401','access denied','permission','несовпад','неоднознач','не соответствует','не совпад','другому складу','forbidden','unauthorized')
    if any(t in str(errors).casefold() for t in blocked):return e
    try:
        main=e['actual']['fbs'];company=e['actual']['company'];check=e['exception_check']
        if main.get('report_only') or main['quantity']!=0 or 'company' in errors or company['quantity']<=3:return e
        if not -60<=(base.stamp(now)-base.stamp(main['checked_at'])).total_seconds()<=600:return e
        if not -60<=(base.stamp(now)-base.stamp(company['source_updated_at'],'Europe/Moscow')).total_seconds()<=1800:return e
        if not check.get('verified') or not check.get('active') or e.get('sale_reason_assessment',{}).get('state')!='fbo_sale' or e['accounted']['fbo']['quantity']!=0:return e
        if not -60<=(base.stamp(now)-base.stamp(check['read_at'])).total_seconds()<=600:return e
        primary=[r for r in rows if r['warehouse_id']==main['warehouse_id']]
        if len(primary)!=1 or not primary[0].get('verified') or primary[0].get('quantity')!=0:return e
        candidates=[]
        for row in rows:
            if (row.get('quantity') or 0)>0 or (not row.get('verified') and (row.get('cached_quantity') or 0)>0):return e
            if row.get('verified'):continue
            if row.get('quantity') is not None or any(t in str(row.get('error','')).casefold() for t in blocked):return e
            attempts=proof.get('warehouse_attempts',{}).get(str(row['warehouse_id']),0)
            if attempts<5:return e
            candidates.append((row,attempts))
        if not candidates:return e
    except (ValueError,TypeError,KeyError):return e
    for row,attempts in candidates:row['accounted']=dict(quantity=0,assumed_zero=True,attempts=attempts)
    e['warehouse_zero_assumptions']=dict(rule=rule,warehouses=[dict(warehouse_id=r['warehouse_id'],name=r['name'],attempts=n) for r,n in candidates],classified_at=now)
    scan['accounted_complete']=True
    e['assumed_warehouse_errors']=dict(errors)
    errors.pop('fbs',None)
    e['fbs_verification']=dict(state='confirmed',rule=rule,primary_measured=True,other_warehouses_assumed_zero=True)
    e.setdefault('facts',[]).append('situation5')
    e['result']='would_journal';e['rule_id']='SIG015_FBO_SOLD_REMOVE_EXCEPTION_V1_20261120'
    e['proposed_journal']=dict(row_required=True,action_column='J',action='FBO распродан. Требуется снять исключение и проверить появление FBS.')
    return e

def scan(worker,item,e,params,listing,discovery):
    warehouses=discovery.get('warehouses',[])
    if not isinstance(warehouses,list):warehouses=[]
    warehouses=[dict(r) for r in warehouses]
    listed={r.get('warehouse_id') for r in warehouses}
    for cached in discovery.get('cached_stocks',[]):
        if cached.get('warehouse_id') not in listed:
            warehouses.append(dict(warehouse_id=cached.get('warehouse_id'),name=cached.get('warehouse_name'),warehouse_type='seller_type_unknown',general=0))
            listed.add(cached.get('warehouse_id'))
    primary=e.get('actual',{}).get('fbs',{}).get('warehouse_id')
    if primary is None:
        main=[r for r in warehouses if r.get('general')==1 and r.get('warehouse_type')=='fbs']
        if len(main)==1:primary=main[0].get('warehouse_id')
    rows=[];seen=set();errors=[];positive=[];known=[]
    ids=[r.get('warehouse_id') for r in warehouses]
    if len(ids)!=len(set(ids)):
        e.setdefault('errors',{})['identity']='Неоднозначный список складов: повтор идентификатора'
        return
    for warehouse in warehouses:
        wid=warehouse.get('warehouse_id');kind=str(warehouse.get('warehouse_type') or '').casefold()
        # Names are labels, not classification. Only explicit marketplace FBO
        # inventory is excluded. Unknown seller types must still be checked.
        if kind in ('fbo','fbw','fbo_stock'):continue
        if type(wid) is not int or wid<=0:
            errors.append('Не установлен точный идентификатор склада');continue
        if wid in seen:continue
        seen.add(wid)
        row: Any=dict(warehouse_id=wid,name=warehouse.get('name') or str(wid),warehouse_type=kind,verified=False,quantity=None,cached_quantity=None)
        rows.append(row)
        cached=[r for r in discovery.get('cached_stocks',[]) if r.get('warehouse_id')==wid]
        if len(cached)==1:
            try:
                value=cached[0].get('present',cached[0].get('amount'))
                row['cached_quantity']=base.quantity(value);row['cached_source']=cached[0]
                if row['cached_quantity']>0:known.append(row)
            except (ValueError,TypeError):pass
        if wid==primary:
            actual=e.get('actual',{}).get('fbs',{})
            if actual:
                row.update(quantity=actual['quantity'],checked_at=actual.get('checked_at'),verified='fbs' not in e.get('errors',{}),source='primary_read')
            else:row['error']=e.get('errors',{}).get('fbs','Количество основного склада не установлено')
        else:
            try:
                args=dict(params,warehouse_id=wid,refresh=True)
                response=worker.mcp('marketplaces_stock_get',args);row['raw']=response
                target=worker.target(response,item,listing)
                if 'product_id' in params and target.get('product_id')!=params['product_id']:raise base.StockIdentityError('Несовпадение product_id дополнительного склада')
                cards=response.get('cards',[])
                if len(cards)!=1 or cards[0].get('blockid_id')!=params['blockid'] or cards[0].get('offer_id',cards[0].get('vendorCode'))!=listing or cards[0].get('id') not in target.get('card_ids',[]):raise base.StockIdentityError('Не соответствует точной карточке дополнительный склад')
                if item['marketplace']=='wb' and str(cards[0].get('nmID'))!=item['sku']:raise base.StockIdentityError('Несовпадение WB nmID дополнительного склада')
                stock=response.get('live_stock')
                if not isinstance(stock,dict):raise ValueError('Количество дополнительного склада не получено')
                if stock.get('warehouse_id')!=wid:raise base.StockIdentityError('Несовпадение дополнительного склада')
                if item['marketplace']=='oz' and str(stock.get('sku'))!=item['sku']:raise base.StockIdentityError('Несовпадение Ozon SKU дополнительного склада')
                if item['marketplace']=='wb' and stock.get('chrtID')!=cards[0].get('chrtID'):raise base.StockIdentityError('Несовпадение размера дополнительного склада')
                q=base.quantity(stock.get('stock'));row['quantity']=q
                try:from .available_stock_policy import observation_time
                except ImportError:from available_stock_policy import observation_time
                available=worker.settings.get('available_stock_policy') is True
                checked=observation_time(response.get('live_checked_at'),response.get('timezone'),available);row['checked_at']=checked.isoformat() if checked else None
                if 'live_error' not in response or response['live_error'] is not None:raise ValueError('Ошибка живого чтения дополнительного склада')
                if not available and (checked is None or abs((base.stamp(worker.clock())-checked).total_seconds())>worker.settings.get('max_live_age_seconds',600)):raise ValueError('Устаревшее живое чтение дополнительного склада')
                if item['marketplace']=='oz':
                    control=worker.mcp('marketplaces_stock_get',dict(marketplace='ozon',blockid=params['blockid'],product_id=params['product_id'],warehouse_id=wid,refresh=True));row['control']=control
                    ct=worker.target(control,item,listing);cs=control.get('live_stock');cc=control.get('cards',[])
                    if ct!=target or len(cc)!=1 or cc[0].get('id')!=cards[0].get('id') or not isinstance(cs,dict) or cs.get('warehouse_id')!=wid or str(cs.get('sku'))!=item['sku']:raise base.StockIdentityError('Несовпадение контрольной карточки/SKU/склада')
                    cq=base.quantity(cs.get('stock'));row['quantity']=cq
                    when=observation_time(control.get('live_checked_at'),control.get('timezone'),available);row['checked_at']=when.isoformat() if when else None
                    if control.get('live_error') is not None or 'live_error' not in control or cq!=q or (not available and (when is None or checked is None or when<checked or abs((base.stamp(worker.clock())-when).total_seconds())>worker.settings.get('max_live_age_seconds',600))):raise ValueError('Дополнительный склад не прошёл независимую сверку')
                row['verified']=True
            except Exception as exc:
                row['error']=str(exc)
                if isinstance(exc,base.StockIdentityError):e.setdefault('errors',{})['identity']=str(exc)
                if isinstance(exc,PermissionError) or any(t in str(exc).casefold() for t in ('http403','http401','http 403','http 401','access denied','forbidden','unauthorized')):
                    e.setdefault('errors',{})['fbs']=str(exc)
        if row['quantity'] is not None and row['quantity']>0:
            known.append(row)
            if row['verified']:positive.append(row)
    if not rows:errors.append('Не получен список складов продавца')
    known=[r for r in rows if (r.get('quantity') is not None and r['quantity']>0) or (not r['verified'] and (r.get('cached_quantity') or 0)>0)]
    pending=[r['warehouse_id'] for r in rows if not r['verified']]
    e['warehouse_scan']=dict(rule=RULE,rows=rows,pending=pending,errors=errors,complete=bool(rows) and not pending and not errors,known_positive=bool(known),verified_positive=bool(positive))
    if 'identity' in e.get('errors',{}):return
    if positive:
        selected=next((r for r in positive if r['warehouse_id']==primary),positive[0])
        if selected['warehouse_id']!=primary:
            e['primary_fbs_observation']=e['actual'].get('fbs')
            e['primary_fbs_error']=e['errors'].pop('fbs',None)
            e['actual']['fbs']=dict(quantity=selected['quantity'],warehouse_id=selected['warehouse_id'],warehouse_name=selected['name'],warehouse_type=selected['warehouse_type'],checked_at=selected['checked_at'],coverage='Один отдельно подтверждённый склад продавца; склады не суммировались',source='all_seller_warehouses')
        e['fbs_verification']=dict(state='confirmed',rule=RULE)
    elif known or pending or errors:
        e.setdefault('errors',{}).setdefault('fbs','Не завершена проверка всех складов продавца'+('; в сохранённых данных есть положительный остаток' if known else ''))
        age_only=e['errors']['fbs']=='Время живого FBS вне допустимого окна свежести' and len(rows)==1
        if not age_only:e['fbs_verification']=dict(state='pending',rule=RULE)
        # Keep a numeric positive observation, even if its followup failed.
        numeric=next((r for r in known if r.get('quantity') is not None and r['quantity']>0),None)
        if numeric and e.get('actual',{}).get('fbs',{}).get('quantity',0)<=0:
            e['actual']['fbs']=dict(quantity=numeric['quantity'],warehouse_id=numeric['warehouse_id'],checked_at=numeric.get('checked_at'),warehouse_name=numeric['name'],coverage='Известное число дополнительного склада; проверка не завершена',report_only=True)

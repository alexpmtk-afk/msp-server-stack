"""Deterministic, active-only advertising conclusions and one daily delivery."""
from datetime import date,datetime,timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo
import math
import json,fcntl
from pathlib import Path
import re
import sqlite3,subprocess,sys
import hashlib,importlib.util

MSK=ZoneInfo('Europe/Moscow')
CHAT='-1002485321031';THREAD=758
ACTIVE=('активна','активна, без ФБО')
CABINETS={'LM':'Лазер-мастер','НМБ':'ИП Новокшенов','UW':'ИП Дмитриева'}
# Display-only proximity, NOT a change to the strict existing pause predicates.
NEAR_RATIO=.9
RULES=((.1,3000),(.25,1000))
STORES={'LM':'laser','НМБ':'novok','UW':'ultra'}
MONTHS=('янв','фев','мар','апр','май','июн','июл','авг','сент','окт','нояб','дек')
DRR_BASIS='operational-sku-cost/campaign-orders-x0.7'

def number(x):return type(x) in (int,float) and math.isfinite(x) and x>=0

def canonical_sku(value):
    if type(value) in (int,float) and number(value) and value>0 and int(value)==value:return str(int(value))
    if isinstance(value,str) and re.fullmatch(r'[1-9][0-9]*',value):return value
    return None

def product_label(row):
    def short(value,limit):
        text=' '.join(value.split()) if isinstance(value,str) else ''
        return text if len(text)<=limit else text[:limit-1]+'…'
    name=short(row.get('product_name'),90) or 'Название товара не установлено'
    article=short(row.get('article'),60)
    sku=canonical_sku(row.get('sku'))
    parts=[name]
    if article:parts.append(article)
    parts.append('SKU '+(sku or 'не установлен'))
    raw=row.get('imported_skus',[])
    members={canonical_sku(value) for value in raw} if isinstance(raw,(list,tuple)) else set()
    members.discard(None)
    if len(members)>1:parts.append('представитель; в импорте '+str(len(members))+' SKU')
    return ' · '.join(parts)

def enrich_products(items,*,mapping_db=Path('/opt/mcp/data/msp/msp_data.sqlite3')):
    result: list[dict]=[dict(item,product_name=None,product_name_source=None) for item in items]
    try:connection=sqlite3.connect(Path(mapping_db).resolve().as_uri()+'?mode=ro',uri=True)
    except sqlite3.Error:return result
    try:
        connection.execute('PRAGMA query_only=ON')
        for item in result:
            sku=canonical_sku(item.get('sku'));store=STORES.get(str(item.get('cabinet') or ''))
            if sku is None or store is None:continue
            rows=connection.execute('SELECT product_name,internal_article FROM product_listing WHERE marketplace=? AND store=? AND marketplace_sku=?',('wb',store,sku)).fetchall()
            if len(rows)!=1:continue
            name,article=rows[0]
            if isinstance(name,str) and name.strip():
                item['product_name']=name;item['product_name_source']='product_listing:wb/'+store+'/'+sku
            if isinstance(article,str) and article.strip():item['article']=article
    except sqlite3.Error:pass
    finally:connection.close()
    return result

def query_catalog(article,root):
    run=subprocess.run([sys.executable,'/home/hermes/.local/share/msp-defects-feedback/sync.py','query','--root',str(root),'--article',article],check=True,capture_output=True,text=True,timeout=20)
    return json.loads(run.stdout)

def quality_note(records):
    latest=max(records,key=lambda r:str(r.get('received_date') or ''))
    try:received=date.fromisoformat(latest['received_date']).strftime('%d.%m.%Y')
    except (ValueError,TypeError,KeyError):received='дата не установлена'
    category=' '.join(str(latest.get('category') or latest.get('category_raw') or 'категория не указана').split())[:48]
    status=' '.join(str(latest.get('effective_status') or 'статус неизвестен').split())[:48]
    complaint=' '.join(str(latest.get('complaint') or '').split())[:120]
    comment=' '.join(str(latest.get('effective_comment') or '').split())[:100]
    sku=canonical_sku(latest.get('mapped_sku'))
    return ('Каталог жалоб: '+received+', '+category+(' · SKU '+sku if sku else '')+
            (' · «'+complaint+'»' if complaint else '')+' — записано «'+status+'».'+
            (' Комментарий: '+comment+'.' if comment else '')+' Связь с ДРР не установлена.')

def quality(items,day,*,mapping_db=Path('/opt/mcp/data/msp/msp_data.sqlite3'),catalog_root=Path('/opt/mcp/data/msp/defects-feedback'),query_article=None,stamp=None):
    result={'fresh':False,'campaigns':{},'issues':[]};stamp=stamp or datetime.now(MSK)
    local=stamp.astimezone(MSK);expected=local.replace(hour=8,minute=30,second=0,microsecond=0)
    if local<expected:expected-=timedelta(days=1)
    result['expected_update_at_msk']=expected.isoformat()
    try:
        meta=json.loads((catalog_root/'last-success.json').read_text());finished=datetime.fromisoformat(meta['finished_at'])
        result['catalog_finished_at']=meta['finished_at']
        result['fresh']=finished.tzinfo is not None and expected<=finished<=stamp
        if not result['fresh']:result['issues'].append('quality import older than last scheduled 08:30, or timestamp unconfirmed')
    except (OSError,ValueError,KeyError,TypeError):result['issues'].append('catalog freshness unconfirmed')
    try:
        attempt=json.loads((catalog_root/'last-attempt.json').read_text())
        result['last_attempt']={k:attempt.get(k) for k in ('status','finished_at','error_class')}
        if attempt.get('status')!='verified':result['issues'].append('latest quality import not verified')
    except (OSError,ValueError):result['issues'].append('latest quality import unavailable')
    reader=query_article or (lambda article:query_catalog(article,catalog_root))
    cache={}
    try:
        connection=sqlite3.connect(mapping_db.resolve().as_uri()+'?mode=ro',uri=True);connection.row_factory=sqlite3.Row
    except sqlite3.Error:
        result['issues'].append('product mapping unavailable');return result
    try:
        for item in items:
            if item.get('status') not in ACTIVE:continue
            ident=str(item['cabinet'])+':'+str(item['campaign_id'])
            info={'records':[],'mapping':[],'issues':[],'scope':'representative and imported campaign SKUs; not a live composition check'}
            result['campaigns'][ident]=info
            raw_members={canonical_sku(x) for x in item.get('imported_skus',[])}|{canonical_sku(item.get('sku'))}
            if None in raw_members:info['issues'].append('invalid/missing SKU')
            members={x for x in raw_members if x is not None}
            if not item.get('membership_complete'):info['issues'].append('full campaign membership unconfirmed')
            seen=set()
            for sku in sorted(members):
                rows=connection.execute('SELECT * FROM product_listing WHERE marketplace=? AND store=? AND marketplace_sku=?',('wb',STORES.get(item['cabinet']),sku)).fetchall()
                if len(rows)!=1 or not rows[0]['internal_article']:
                    info['issues'].append('exact product mapping missing: '+str(sku));continue
                mapped=dict(rows[0]);article=mapped['internal_article'];info['mapping'].append(mapped)
                try:
                    if article not in cache:cache[article]=reader(article)
                    label={'LM':'ВБ ЛМ','НМБ':'ВБ НМБ','UW':'ВБ UW'}.get(item['cabinet'])
                    for record in cache[article]['records']:
                        if str(record.get('marketplace_cabinet') or '').strip()!=label:continue
                        if record['source_row'] not in seen:info['records'].append(dict(record,mapped_sku=sku));seen.add(record['source_row'])
                except (OSError,ValueError,KeyError,subprocess.SubprocessError):info['issues'].append('quality query unavailable: '+str(sku))
    finally:connection.close()
    return result

def build(root,google,snapshots,stamp,core):
    day=stamp.astimezone(MSK).date().isoformat()
    if core.get('status')!='completed':return {'day':day,'unavailable':True,'core_status':core.get('status')}
    try:items,history,meta=context(root,google,snapshots,stamp)
    except Exception as exc:return {'day':day,'unavailable':True,'source_error_type':type(exc).__name__,'resume':core.get('resume',{})}
    report=analyse(items,history,day=day,month=meta['month']);report.update(source_context=meta,source_items=items)
    enrich_diagnostics(report)
    if core.get('resume'):report['resume']=core['resume']
    try:q=quality(items,day,stamp=stamp)
    except Exception as exc:q={'fresh':False,'issues':['quality unavailable: '+type(exc).__name__],'campaigns':{}}
    report['quality']=q
    partial=not q['fresh'] or bool(q['issues']) or any(x['issues'] for x in q['campaigns'].values())
    report['quality_summary']='Каталог жалоб: проверка неполная.' if partial else 'Каталог жалоб проверен.'
    if not q['fresh']:report['quality_summary']='Каталог жалоб: загрузка после плановых 08:30 не подтверждена.'
    for row in report['selected']:
        info=q['campaigns'].get(str(row['cabinet'])+':'+str(row['campaign_id']),{})
        records=info.get('records',[]);start=row.get('baseline_day',day)
        info['comparison_window']={'from':start,'to':day,'complaints_in_window':[r['source_row'] for r in records if r.get('received_date') and start<=r['received_date']<=day]}
        if records:row['quality_note']=quality_note(records)
    return report

def enrich_diagnostics(report):
    root=Path('/home/hermes/.local/share/msp/advertising/diagnostics')
    if not (root/'integration.json').exists():return report
    try:
        config=json.loads((root/'integration.json').read_text())
        if config.get('enabled') is not True:return report
        manifest=json.loads((root/'manifest.json').read_text());path=root/'protected_client.py'
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest()!=manifest['files']['protected_client.py']:raise ValueError('Protected client drift')
        spec=importlib.util.spec_from_file_location('advertising_protected_read_client',path)
        if spec is None or spec.loader is None:raise ImportError('Protected client unavailable')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        return module.enrich(report,module.configured(root))
    except Exception as error:
        report['diagnostic_reader']={'status':'UNAVAILABLE','error_type':type(error).__name__}
        for row in report.get('selected',[]):
            if row.get('diagnostic_request'):
                row['diagnostic_request']['state']='UNAVAILABLE'
                row['deep_note']='Диагностика WB не подтверждена: конфигурация защищённого читателя недоступна.'
        return report

def default_transport(expected_sha256):
    path=Path('/home/hermes/.local/share/msp/sig032-approval/flow.py')
    if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest()!=expected_sha256:raise ValueError('Approved Telegram transport drift')
    spec=importlib.util.spec_from_file_location('advertising_daily_telegram_transport',path)
    if spec is None or spec.loader is None:raise ImportError('Approved Telegram transport unavailable')
    module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
    return module.api

def table_items(table):
    header=table['headers'];out=[]
    def at(row,title):return row['values'][header.index(title)] if header.count(title)==1 else None
    for r in table['records']:
        value=dict(campaign_id=r['campaign_id'],cabinet=r['cabinet'],sku=r['sku'],
                   spend=at(r,'потратили (импорт)'),orders_sum=at(r,'заработали (импорт)'),drr=at(r,'ДРР'),
                   import_status=at(r,'контроль статуса'))
        out.append(value)
    return out

def context(root,google,snapshots,stamp):
    local=stamp.astimezone(MSK);day=local.date();previous=day-timedelta(days=1)
    target=(previous.year,previous.month);month=f'{target[0]:04d}-{target[1]:02d}'
    raw=google.fetch();google.verify(raw,target);google.expected=target;google.data=raw
    items=google.inventory();table=snapshots.normalise(raw,snapshots.PRIMARY,snapshots.MAIN)[0]
    rows={r['campaign_id']:r for r in table_items(table)}
    for item in items:item.update(sku=rows[item['campaign_id']]['sku'],import_status=rows[item['campaign_id']]['import_status'])
    archive=snapshots.Archive(Path(root)/'snapshots-30d');history=[];meta={'month':month,'history_gaps':[],'aggregation_available':False}
    for offset in range(1,15):
        old=(day-timedelta(days=offset)).isoformat()
        try:
            frame=archive.read(old);source=frame['sources']['operational']
            if source.get('analysis_period_verified') is not True:continue
            history.append({'day':old,'month':frame['analysis_month'],'period_verified':True,'items':table_items(source['tables'][0])})
        except (OSError,ValueError,KeyError,IndexError):meta['history_gaps'].append(old)
    try:
        agg=archive.read(day.isoformat())['sources']['aggregation']
        if agg.get('status')!='ok':raise ValueError('Aggregation unavailable')
        t=next(t for t in agg['tables'] if t['sheet_id']==401166776);headers=t['headers']
        tag=MONTHS[target[1]-1]+'.'+str(target[0])[-2:]
        def at(r,name):return r['values'][headers.index(name)] if headers.count(name)==1 else None
        for item in items:
            matches=[r for r in t['records'] if r['campaign_id']==item['campaign_id'] and r['cabinet']==STORES.get(item['cabinet'])]
            if len(matches)!=1:continue
            r=matches[0];item.update(ad_spend=at(r,'Затраты (руб) '+tag),ad_orders=at(r,'Заказ шт (ОпР) '+tag),ad_orders_sum=at(r,'Заказ руб (ОпР) '+tag))
            members=re.split(r'[,;\s]+',str(r.get('all_skus') or ''))
            item['imported_skus']=[x for x in members if canonical_sku(x) is not None]
            item['membership_complete']=bool(members) and all(canonical_sku(x) is not None for x in members)
            if r.get('sku')==item.get('sku'):item['article']=at(r,'артикул_наш_▼')
        meta['aggregation_available']=True
    except (OSError,ValueError,KeyError,IndexError,StopIteration):pass
    return enrich_products(items),history,meta

def key(day):return 'daily-mini-report:'+date.fromisoformat(day).isoformat()

def verify_delivery(store,day):
    rows=store.rows('SELECT * FROM advertising_effects WHERE key=? AND kind=?',(key(day),'daily_mini_report'))
    if len(rows)!=1 or rows[0]['state']!='verified':return False
    receipt=json.loads(rows[0]['receipt_json'])
    return receipt.get('status')=='SENT' and receipt.get('chat_id')==CHAT and receipt.get('thread_id')==THREAD and receipt.get('content_readback') is True

def publish(root,store,report,transport_factory,write):
    folder=Path(root)/'reports';folder.mkdir(parents=True,exist_ok=True,mode=0o700)
    day=report['day'];effect=key(day);path=folder/(day+'.json')
    with (folder/(day+'.lock')).open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        previous=store.rows('SELECT * FROM advertising_effects WHERE key=?',(effect,))
        if previous:
            return json.loads(previous[0]['receipt_json']) if previous[0]['receipt_json'] else {'status':'UNCERTAIN','reason':'previous sender claim; no replay'}
        text=render(report)
        record={'status':'PREPARED','day':day,'chat_id':CHAT,'thread_id':THREAD,'text':text,'analysis':report}
        write(path,record)
        if not store.claim(effect,'daily_mini_report'):return {'status':'UNCERTAIN','reason':'concurrent claim; no replay'}
        record['status']='SENDING'
        try:
            write(path,record)
            api=transport_factory()
            args={'chat_id':CHAT,'message_thread_id':THREAD,'text':text,'disable_notification':False,'disable_web_page_preview':True}
            sent=api('sendMessage',args)
            record.update(status='ACCEPTED',send=sent)
            store.receipt(effect,'sent',record);write(path,record)
            if str(sent.get('chat',{}).get('id'))!=CHAT or sent.get('message_thread_id')!=THREAD or sent.get('text')!=text or type(sent.get('message_id')) is not int:
                raise ValueError('Mini-report destination/content mismatch')
            try:
                checked=api('editMessageText',{'chat_id':CHAT,'message_id':sent['message_id'],'text':text})
                confirmed=(checked.get('text')==text and checked.get('message_id')==sent['message_id'] and str(checked.get('chat',{}).get('id'))==CHAT and checked.get('message_thread_id')==THREAD)
            except RuntimeError as exc:
                confirmed='message is not modified' in str(exc).lower()
            if not confirmed:raise ValueError('Mini-report readback unconfirmed')
            record.update(status='SENT',content_readback=True,message_id=sent['message_id'])
            store.receipt(effect,'verified',record)
            try:write(path,record)
            except OSError as exc:record['projection_warning_type']=type(exc).__name__
        except Exception as exc:
            record.update(status='UNCERTAIN',error_type=type(exc).__name__)
            store.receipt(effect,'unknown',record);write(path,record)
        return record

def analyse(items,history,*,day,month):
    selected=[];unknown=0;active=0;conflicts=0;known_spends=[];conflict_items=[]
    today=date.fromisoformat(day)
    frames=sorted([f for f in history if f.get('period_verified') is True and f.get('month')==month and
                   today-timedelta(days=14)<=date.fromisoformat(f['day'])<today],key=lambda f:f['day'])
    for original in items:
        if original.get('status') not in ACTIVE:continue
        control=str(original.get('import_status') or '').strip().casefold()
        if control and any(x in control for x in ('пауз','заверш','отключ')):
            conflicts+=1;conflict_items.append(dict(original));continue
        active+=1;row=dict(original);spend,drr=row.get('spend'),row.get('drr')
        if number(spend):known_spends.append(spend)
        no_orders=(number(row.get('ad_spend')) and row['ad_spend']>=NEAR_RATIO*min(s for _,s in RULES) and
                   number(row.get('ad_orders')) and row['ad_orders']==0 and number(row.get('ad_orders_sum')) and row['ad_orders_sum']==0)
        if no_orders:row.update(reason='no_orders',score=2,detail='По рекламному импорту заказано 0 шт. Проверить поступление заказов; рассмотреть паузу, не меняя условий автоматики.')
        if not number(spend) or not number(drr):
            unknown+=1
            if no_orders:selected.append(row)
            continue
        assert isinstance(spend,(int,float)) and isinstance(drr,(int,float))
        prior=[]
        for frame in frames:
            if row.get('drr_basis',DRR_BASIS)!=DRR_BASIS:continue
            if sum(other['day']==frame['day'] for other in frames)!=1:continue
            matches=[p for p in frame['items'] if canonical_sku(row.get('sku')) is not None and (p.get('campaign_id'),p.get('cabinet'),canonical_sku(p.get('sku')))==(row.get('campaign_id'),row.get('cabinet'),canonical_sku(row.get('sku'))) and p.get('drr_basis',DRR_BASIS)==row.get('drr_basis',DRR_BASIS) and number(p.get('drr'))]
            if len(matches)==1:prior.append((frame['day'],matches[0]))
        if prior and round(drr*100,1)>round(prior[0][1]['drr']*100,1):
            old_day,old=prior[0];row.update(baseline_day=old_day,baseline_drr=old['drr'])
            if not no_orders and prior[0][1]['drr']<max(d for d,_ in RULES)<=drr:
                row.update(reason='drr_up',score=1,comparison_kind='multiday_risk_crossing',detail='Рост вывел ДРР к действующему высокому уровню; требуется углублённая проверка, причина не установлена.')
        adjacent=[(old_day,old) for old_day,old in prior if old_day==(today-timedelta(days=1)).isoformat()]
        if len(adjacent)==1:
            old_day,old=adjacent[0];delta=Decimal(str(drr))-Decimal(str(old['drr']))
            row['last_daily_delta_pp']=str(delta*100)
            if delta>Decimal('.05') and not no_orders:
                row.update(reason='drr_up',score=2,baseline_day=old_day,baseline_drr=old['drr'],comparison_kind='adjacent_observations',
                           detail='Рост между соседними утренними срезами строго более 5 п.п.; нужны статистика WB и поисковые кластеры. Причина не установлена.')
            elif delta<0 and row.get('comparison_kind')=='multiday_risk_crossing':
                row.pop('reason',None)
            if not no_orders and old['drr']>max(d for d,_ in RULES)>drr and round(old['drr']*100,1)>round(drr*100,1):
                row.update(reason='drr_down',score=1,baseline_day=old_day,baseline_drr=old['drr'],comparison_kind='adjacent_risk_recovery',
                           detail='ДРР снизился через прежний высокий уровень; это не подтверждение прибыли и не разрешение на возобновление.')
        if row.get('reason')=='drr_up':
            row['diagnostic_request']={'state':'PROTECTED_TRANSPORT_NOT_CONNECTED','campaign_id':row['campaign_id'],
                'cabinet':{'LM':'wb_laser_master','НМБ':'wb_novokshenov','UW':'wb_dmitrieva'}.get(row['cabinet']),
                'start':(today-timedelta(days=7)).isoformat(),'end':(today-timedelta(days=1)).isoformat(),
                'collector':'apps/msp_advertising/diagnostics.py:collect','operations':['campaign','statistics','clusters','costs'],
                'mutations_allowed':False,'automatic_model_calls':False}
        hit=any(drr>d and spend>s for d,s in RULES)
        near=any(drr>=d*NEAR_RATIO and spend>=s*NEAR_RATIO for d,s in RULES)
        if hit or near:
            row.update(reason='triggered' if hit else 'near_pause',score=4 if hit else 3,
                       detail='Условие автопаузы достигнуто; проверить результат обработки.' if hit else 'Близко к действующим условиям паузы; следить за поступлением заказов.')
            selected.append(row)
        elif row.get('reason') in ('drr_up','drr_down','no_orders'):selected.append(row)
    selected.sort(key=lambda r:(-r['score'],-(r['spend'] if number(r.get('spend')) else r.get('ad_spend',0)),str(r['cabinet']),r['campaign_id']))
    frame_days={f['day'] for f in frames};span=0
    for offset in range(1,15):
        if (today-timedelta(days=offset)).isoformat() not in frame_days:break
        span=offset
    return {'day':day,'month':month,'active_count':active,'unknown_count':unknown,
            'selected':selected[:5],'other_attention':max(0,len(selected)-5),'history_days':span,'status_conflicts':conflicts,
            'status_conflict_items':conflict_items,
            'all_known_low_spend':bool(active) and len(known_spends)==active and max(known_spends)<NEAR_RATIO*min(s for _,s in RULES)}

def recovery_lines(recovery,items=()):
    lines=[]
    outcomes=[r for r in recovery.get('items',[]) if r.get('status') not in ('held','observed')]
    for row in outcomes[:3]:
        matches=[item for item in items if (item.get('campaign_id'),item.get('cabinet'))==(row.get('campaign_id'),row.get('cabinet'))]
        context=matches[0] if len(matches)==1 else row
        label=str(CABINETS.get(row['cabinet'],row['cabinet']))+' · РК '+str(row['campaign_id'])+' · '+product_label(context)
        if row['status']=='resumed':
            text='Возобновлена: '+label+f"; ДРР {row['before_drr']*100:.1f}% → {row['drr']*100:.1f}%."
            if not row.get('google_verified'):text+=' Статус таблицы не подтверждён.'
        elif row['status']=='already_active':text='Уже активна в WB: '+label+'; повторного запуска не было.'
        elif row['status']=='unknown':text='Исход запуска неизвестен: '+label+'; автоматического повтора нет.'
        else:text='Запуск не подтверждён: '+label+'; причина сохранена в журнале.'
        lines.append(text)
    if len(outcomes)>3:lines.append('Остальные результаты возобновления — в журнале: '+str(len(outcomes)-3)+'.')
    return lines

def render(report):
    title='Реклама · '+date.fromisoformat(report['day']).strftime('%d.%m.%Y')
    if report.get('unavailable'):return '\n'.join([title,'Не удалось подтвердить данные для анализа. Выводов по эффективности нет; автоматические правила не изменены.',*recovery_lines(report.get('resume',{}),report.get('source_items',[]))])
    lines=[title]
    if not report['selected'] and report['all_known_low_spend']:lines.append('По проверенным расходам условия паузы пока не достигнуты; наблюдаем поступление заказов.')
    for row in report['selected']:
        label=product_label(row)
        metrics=(f"Затраты РК {row['ad_spend']:.2f} ₽ · заказано 0 шт. по импорту." if row['reason']=='no_orders' else
                 f"ДРР {row['drr']*100:.1f}% · расход по таблице {row['spend']:.2f} ₽.")
        if 'baseline_drr' in row:
            metrics=f"ДРР {row['baseline_drr']*100:.1f}% → {row['drr']*100:.1f}% ("+date.fromisoformat(row['baseline_day']).strftime('%d.%m')+'–'+date.fromisoformat(report['day']).strftime('%d.%m')+f"); расход по таблице {row['spend']:.2f} ₽."
        if number(row.get('orders_sum')):metrics+=f" Денежная база ДРР {row['orders_sum']:.2f} ₽ (методика таблицы с коэф. 0,7)."
        if all(number(row.get(field)) for field in ('ad_spend','ad_orders','ad_orders_sum')) and int(row['ad_orders'])==row['ad_orders']:
            metrics+=f"\nРекламный импорт: расход {row['ad_spend']:.2f} ₽; заказано {int(row['ad_orders'])} шт. на {row['ad_orders_sum']:.2f} ₽."
        icon='🟢 ' if row['reason']=='drr_down' else '🟠 '
        lines.extend(['',icon+str(CABINETS.get(row['cabinet'],row['cabinet']))+' · РК '+str(row['campaign_id'])+' · '+label,metrics,row['detail']])
        if row.get('deep_note'):lines.append(row['deep_note'])
        if row.get('quality_note'):lines.append(row['quality_note'])
    if report['other_attention']:lines.append('\nЕщё '+str(report['other_attention'])+' РК требуют внимания; показано приоритетных: '+str(len(report['selected']))+'.')
    if not report['selected']:
        if not report['active_count'] and not report['status_conflicts']:lines.append('Активных РК по таблице нет.')
        elif report['unknown_count']:lines.append('Оценка неполна: у '+str(report['unknown_count'])+' активных РК ДРР не рассчитан.')
        elif not report['status_conflicts'] and not report['other_attention']:lines.append('По активным кампаниям существенных ухудшений не выявлено.')
    elif report['unknown_count']:lines.append('\nУ '+str(report['unknown_count'])+' активных РК ДРР не рассчитан.')
    if report['status_conflicts']:
        conflicts=report.get('status_conflict_items',[])
        lines.append('Расхождение статусов — '+str(report['status_conflicts'])+' РК (спорный статус):')
        for row in conflicts[:3]:
            lines.append(str(CABINETS.get(row['cabinet'],row['cabinet']))+' · РК '+str(row['campaign_id'])+' · '+product_label(row))
            status=' '.join(str(row.get('status') or 'не установлен').split())[:80]
            control=' '.join(str(row.get('import_status') or 'не установлен').split())[:80]
            lines.append('В таблице «'+status+'», в импортном контроле «'+control+'».')
        if report['status_conflicts']>len(conflicts[:3]):lines.append('Остальные расхождения — в журнале: '+str(report['status_conflicts']-len(conflicts[:3]))+'.')
        lines.append('В подборку активных РК не включены; причина расхождения не подтверждена.')
    if report['history_days']<14:lines.append('Сопоставимая история за 14 дней ещё не накоплена.')
    if report.get('quality_summary'):lines.append(report['quality_summary'])
    lines.extend(recovery_lines(report.get('resume',{}),report.get('source_items',[])))
    source_note='Граница обновления импорта не подтверждена; прямые данные WB указаны отдельно по РК.' if any(row.get('deep_note') for row in report['selected']) else 'Граница обновления импорта и прямые данные WB не подтверждены.'
    lines.append('Месячные накопительные показатели '+report['month'][5:]+'.'+report['month'][:4]+'; статусы по таблице. '+source_note)
    text='\n'.join(lines)
    if len(text)>3900:
        if report['selected']:
            return render(dict(report,selected=report['selected'][:-1],other_attention=report['other_attention']+1))
        raise ValueError('Mini-report exceeds one Telegram message')
    return text

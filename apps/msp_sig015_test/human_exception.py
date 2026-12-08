"""SIG015 non-FBO exception: durable, exact-message, owner-only human choice.

Runs on the existing worker and Telegram bot. No model, poller, stock write or
implicit approval. All decisions, receipts and events live in the shared DB.
"""
import json,secrets
from typing import Any
try:
    from . import worker as base
except ImportError:
    import worker as base

RULE='SIG015_OTHER_EXCEPTION_HUMAN_CHOICE_V1_20261126'
PREFIX='sig015choice:'
DDL='''CREATE TABLE IF NOT EXISTS sig015_exception_decisions(
 token TEXT PRIMARY KEY,item_key TEXT UNIQUE NOT NULL,signal_id INTEGER NOT NULL,
 marketplace TEXT NOT NULL,store TEXT NOT NULL,sku TEXT NOT NULL,owner_id INTEGER NOT NULL,
 chat_id INTEGER NOT NULL,thread_id INTEGER NOT NULL,message_id INTEGER,
 reason TEXT NOT NULL,question TEXT NOT NULL,markup_json TEXT NOT NULL,
 state TEXT NOT NULL,answer TEXT,actor_id INTEGER,actor_name TEXT,answered_at TEXT,
 created_at TEXT NOT NULL,updated_at TEXT NOT NULL,receipt_json TEXT,readback_json TEXT,
 buttons_hidden INTEGER NOT NULL DEFAULT 0,followup_required INTEGER NOT NULL DEFAULT 0,
 error TEXT);
 CREATE TABLE IF NOT EXISTS sig015_exception_events(
 id INTEGER PRIMARY KEY,token TEXT NOT NULL,kind TEXT NOT NULL,at TEXT NOT NULL,payload_json TEXT NOT NULL);
'''

def initialize(db):db.executescript(DDL)

def get(db,key) -> Any:
    row=db.execute('SELECT * FROM sig015_exception_decisions WHERE item_key=?',(key,)).fetchone()
    return dict(row) if row else None

def event(db,token,kind,at,payload):
    db.execute('INSERT INTO sig015_exception_events(token,kind,at,payload_json) VALUES(?,?,?,?)',(token,kind,at,base.js(payload)))

def accept(db,*,data,actor,name,is_bot,chat,thread,message,at):
    import re
    match=re.fullmatch(r'sig015choice:([0-9a-f]{24}):([yn])',data or '')
    if not match or is_bot or type(actor) is not int:return False
    token,answer=match.groups()
    with db:
        changed=db.execute('''UPDATE sig015_exception_decisions SET state='decided',answer=?,actor_id=?,actor_name=?,answered_at=?,updated_at=?
            WHERE token=? AND owner_id=? AND chat_id=? AND thread_id=? AND message_id=? AND state='waiting' AND answer IS NULL''',
            (answer,actor,' '.join(str(name).split())[:150],at,at,token,actor,chat,thread,message)).rowcount
        if changed:event(db,token,'human_answer',at,dict(answer=answer,actor_id=actor,name=name,chat_id=chat,thread_id=thread,message_id=message))
    return bool(changed)

def hide_buttons(worker,row):
    if row['buttons_hidden']:return True
    try:
        response=worker.api('editMessageReplyMarkup',dict(chat_id=row['chat_id'],message_id=row['message_id'],reply_markup=base.js(dict(inline_keyboard=[]))))
        if response.get('message_id')!=row['message_id'] or response.get('chat',{}).get('id')!=row['chat_id'] or response.get('reply_markup',{}).get('inline_keyboard'):raise ValueError('Buttons not hidden')
    except RuntimeError as exc:
        if 'message is not modified' not in str(exc).lower():return False
    except Exception:return False
    with worker.db:
        worker.db.execute('UPDATE sig015_exception_decisions SET buttons_hidden=1 WHERE token=?',(row['token'],))
        event(worker.db,row['token'],'buttons_hidden',worker.clock(),dict(message_id=row['message_id']))
    return True

def decision_text(row):
    answer='Удалить из исключений' if row['answer']=='y' else 'Оставить в исключениях'
    when=base.stamp(row['answered_at']).astimezone(__import__('zoneinfo').ZoneInfo('Europe/Moscow')).strftime('%d.%m.%Y в %H:%M МСК')
    return 'Причина исключения: «'+row['reason']+'». Решение принял человек — '+row['actor_name']+' (ID '+str(row['actor_id'])+', '+when+'): «'+answer+'». '

def finalize(worker,item):
    e=json.loads(item['evidence_json'] or '{}');proof=e.get('human_decision',{})
    if not proof:return
    row=get(worker.db,item['item_key'])
    if not row or row['token']!=proof.get('token') or row['answer'] is None:return
    # Crash after finish() checkpoint cannot lose the final notice or re-arm a choice.
    with worker.db:
        worker.db.execute("UPDATE sig015_exception_decisions SET state='done' WHERE token=?",(row['token'],))
        # Partial stages own residual coverage even when this decision was
        # created before the first stage existed. Never queue a legacy duplicate.
        try:from .partial_batches import exists
        except ImportError:from partial_batches import exists
        if exists(worker.db,item['signal_id']):return
        if not row['followup_required']:return
        if worker.db.execute('SELECT 1 FROM sig015_test_outbox WHERE outbox_key=?',('sig015-human:'+row['token']+':owner',)).fetchone():return
        chunks=worker.report_chunks([worker.detail(item,e)],item['signal_id'])
        next_part=worker.db.execute('SELECT COALESCE(MAX(part),0)+1 FROM sig015_test_outbox WHERE signal_id=?',(item['signal_id'],)).fetchone()[0]
        for destination in ('owner','discussion'):
            for number,text in enumerate(chunks):
                key='sig015-human:'+row['token']+':'+destination+(':'+str(number) if number else '')
                worker.db.execute('INSERT INTO sig015_test_outbox(outbox_key,signal_id,destination,part,text,state) VALUES(?,?,?,?,?,?)',
                    (key,item['signal_id'],destination,next_part+number,text,'pending'))
        event(worker.db,row['token'],'followup_queued',worker.clock(),dict(source=item['signal_id'],parts=len(chunks),original_outbox_preserved=True))

def candidate(e,proof):
    check=e.get('exception_check',{});retry=e.get('read_retry',proof)
    if (e.get('identity_resolution',{}).get('state')!='confirmed' or 'identity' in e.get('errors',{})
        or not check.get('verified') or check.get('active') is not True
        or e.get('sale_reason_assessment',{}).get('state')=='fbo_sale'
        or retry.get('pending') or retry.get('blocked') or 'situation1' in e.get('facts',[]) or 'situation2' in e.get('facts',[])):return False
    for key in ('company','fbs','fbo'):
        value=e.get('accounted',{}).get(key,{})
        if 'quantity' not in value:return False
        if key in ('fbs','fbo') and value['quantity']!=0:return False
        if value.get('assumed_zero') and proof.get('attempts',{}).get(key,0)<5:return False
    scan=e.get('warehouse_scan',{})
    if not scan.get('rows') or scan.get('errors') or scan.get('known_positive'):return False
    blocked=('403','401','access denied','permission','forbidden','unauthorized','несовпад','неоднознач','не соответствует','не совпад','другому складу')
    if any(t in str(e.get('errors',{})).casefold() for t in blocked):return False
    assumptions=[]
    for row in scan['rows']:
        if (row.get('quantity') or 0)>0 or (not row.get('verified') and (row.get('cached_quantity') or 0)>0):return False
        if row.get('quantity') is not None:continue
        n=proof.get('warehouse_attempts',{}).get(str(row['warehouse_id']),0)
        if n<5 or any(t in str(row.get('error','')).casefold() for t in blocked):return False
        assumptions.append((row,n))
    for row,n in assumptions:row['accounted']=dict(quantity=0,assumed_zero=True,attempts=n)
    if assumptions:
        e['warehouse_zero_assumptions']=dict(rule=RULE,warehouses=[dict(warehouse_id=r['warehouse_id'],name=r['name'],attempts=n) for r,n in assumptions],report_only=True)
        scan['accounted_complete']=True
    return True

def question(worker,item,e):
    market={'oz':'Ozon','wb':'Wildberries'}[item['marketplace']]
    store={'laser':'Лазер-мастер','novok':'ИП Новокшенов','ultra':'ИП Дмитриева (ULTRA)'}[item['store']]
    cat=e.get('catalog',{});reason=e['exception_check'].get('reason') or ''
    lines=['Сигнал: Карточки с обнуленными остатками',market,store,
        f"{item['sku']} · {cat.get('internal_article') or 'артикул не установлен'} · {cat.get('product_name') or ''}",
        worker.stock_line(e)]
    for row in e.get('warehouse_scan',{}).get('rows',[]):
        if row.get('warehouse_id')==e.get('actual',{}).get('fbs',{}).get('warehouse_id'):continue
        q=row.get('quantity');assumed=q is None
        lines.append('Склад «'+row['name']+'» — '+str(0 if assumed else q)+' шт.'+(' — принято после 5 проверок, источник не подтвердил количество.' if assumed else '.'))
    lines+=['Товар находится в исключениях.','Причина: «'+reason+'».' if reason else 'Причина в исключении не указана.',
        'Причина не подтверждена как распродажа FBO. Решение принимает человек.',
        'Удалить товар из исключений?','Да — удалить. Нет — оставить. Без вашего ответа ничего не меняю.']
    text='\n'.join(lines)
    if base.utf16len(text)>3900:raise ValueError('Reason too long for a single exact decision card')
    return text

def approved_removal(worker,item,e,obj):
    choice=obj.get('human_decision',{})
    if choice.get('answer')!='y':return False
    row=get(worker.db,item['item_key'])
    if not row or row['state']!='decided' or row['answer']!='y' or row['token']!=choice.get('token') or not row['buttons_hidden']:return False
    check=e.get('exception_check',{})
    if (check.get('reason') or '')!=row['reason'] or not candidate(e,obj.get('read_retry',{})):return False
    if worker.settings.get('available_stock_policy') is True:
        return (e.get('accounted',{}).get('fbs',{}).get('quantity')==0
            and e.get('accounted',{}).get('company',{}).get('quantity',0)>3 and 'company' not in e.get('errors',{}))
    try:
        main=e['actual']['fbs'];company=e['actual']['company'];now=base.stamp(worker.clock())
        if main.get('report_only') or main['quantity']!=0 or company['quantity']<=3 or 'company' in e['errors']:return False
        if not -60<=(now-base.stamp(main['checked_at'])).total_seconds()<=600:return False
        if not -60<=(now-base.stamp(company['source_updated_at'],'Europe/Moscow')).total_seconds()<=1800:return False
        if not -60<=(now-base.stamp(check['read_at'])).total_seconds()<=600:return False
        primary=[r for r in e['warehouse_scan']['rows'] if r['warehouse_id']==main['warehouse_id']]
        if len(primary)!=1 or not primary[0]['verified'] or primary[0]['quantity']!=0:return False
        return True
    except (ValueError,TypeError,KeyError):return False

def ensure(worker,item,e):
    saved=get(worker.db,item['item_key'])
    if saved:return saved
    token=secrets.token_hex(12);text=question(worker,item,e)
    markup=dict(inline_keyboard=[[dict(text='Да — удалить из исключений',callback_data=PREFIX+token+':y')],
        [dict(text='Нет — оставить в исключениях',callback_data=PREFIX+token+':n')]])
    followup=worker.db.execute('SELECT 1 FROM sig015_test_outbox WHERE signal_id=?',(item['signal_id'],)).fetchone() is not None
    owner=worker.settings.get('human_exception_owner_id')
    if type(owner) is not int or owner<=0:raise ValueError('Verified owner ID required')
    with worker.db:
        worker.db.execute('''INSERT INTO sig015_exception_decisions(token,item_key,signal_id,marketplace,store,sku,owner_id,chat_id,thread_id,reason,question,markup_json,state,created_at,updated_at,followup_required)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',(token,item['item_key'],item['signal_id'],item['marketplace'],item['store'],item['sku'],owner,base.OWNER,base.TOPIC,e['exception_check'].get('reason') or '',text,base.js(markup),'planned',worker.clock(),worker.clock(),int(followup)))
        event(worker.db,token,'created',worker.clock(),dict(rule=RULE,source=item['signal_id'],sku=item['sku'],reason=e['exception_check'].get('reason'),evidence=e))
    return get(worker.db,item['item_key'])

def deliver(worker,item,row):
    if row['state']!='planned':return
    args=dict(chat_id=row['chat_id'],message_thread_id=row['thread_id'],text=row['question'],reply_markup=row['markup_json'],disable_web_page_preview='true')
    with worker.db:
        claimed=worker.db.execute("UPDATE sig015_exception_decisions SET state='sending',updated_at=? WHERE token=? AND state='planned'",(worker.clock(),row['token'])).rowcount
    if not claimed:return
    try:
        response=worker.api('sendMessage',args)
        with worker.db:worker.db.execute('UPDATE sig015_exception_decisions SET receipt_json=?,message_id=? WHERE token=?',(base.js(response),response.get('message_id'),row['token']))
        mid=worker.validate_message(response,args,sending=True)
        if response.get('reply_markup')!=json.loads(row['markup_json']):raise ValueError('Decision keyboard not confirmed')
        try:
            readback=worker.api('editMessageText',dict(args,message_id=mid))
            worker.validate_message(readback,args,mid)
            if readback.get('reply_markup')!=json.loads(row['markup_json']):raise ValueError('Readback keyboard mismatch')
        except RuntimeError as exc:
            if 'message is not modified' not in str(exc).lower():raise
            readback=dict(same_text_and_markup_not_modified=True,message_id=mid)
        with worker.db:
            worker.db.execute("UPDATE sig015_exception_decisions SET state='waiting',readback_json=?,updated_at=? WHERE token=?",(base.js(readback),worker.clock(),row['token']))
            event(worker.db,row['token'],'delivered',worker.clock(),dict(message_id=mid,response=response,readback=readback))
            worker.registry.add_link(worker.db,str(row['chat_id']),mid,item['signal_id'],'sig015_human_decision')
    except Exception as exc:
        with worker.db:
            worker.db.execute("UPDATE sig015_exception_decisions SET state='uncertain',error=?,updated_at=? WHERE token=?",(type(exc).__name__,worker.clock(),row['token']))
            event(worker.db,row['token'],'delivery_uncertain',worker.clock(),dict(error=type(exc).__name__))

"""Live SIG-015 orchestrator; same registry and preserved historical queues.

Only exception_remove is a business write. Stock/price writes never occur.
All external writes have durable intent; uncertain remove is never replayed.
"""
import hashlib,json,sqlite3
from contextlib import closing
from typing import Any
from datetime import timedelta
from zoneinfo import ZoneInfo
try:
    from . import msp_diag as diagnostics
    from . import worker as base
    from .read_retry import measure as retry_measure
    from . import human_exception as human
    from .real_stocks import allows_distribution
except ImportError:
    import msp_diag as diagnostics
    import worker as base
    from read_retry import measure as retry_measure
    import human_exception as human
    from real_stocks import allows_distribution

RULE='SIG015_LIVE_AUTOMATION_V1_20261120'
DISTRIBUTION='Программа «Маркетплейсы» не распределила остаток по карточке.'

class LiveWorker(base.Worker):
    def __init__(self,*args,journal,real_stocks=None,mapping_reader=None,**kwargs):
        super().__init__(*args,**kwargs)
        self.journal=journal
        self.real_stocks=real_stocks
        self.mapping_reader=mapping_reader
        self._sheet_snapshots={}
        human.initialize(self.db)
        self.live_cutoff=base.stamp(self.settings['live_cutoff'])
        if not self.settings.get('live_authorization'):
            raise ValueError('Explicit production authorization required')
        if self.settings.get('test_mode') is not False or self.settings.get('live_mode') is not True:
            raise ValueError('Explicit LIVE mode required')
        self.db.executescript('''CREATE TABLE IF NOT EXISTS sig015_live_operations(
            item_key TEXT PRIMARY KEY,signal_id INTEGER NOT NULL,state TEXT NOT NULL,
            payload_json TEXT NOT NULL,updated_at TEXT NOT NULL);
        ''')
        # No automatically resumed mutation after a crash in the send boundary.
        with self.db:
            self.db.execute("UPDATE sig015_live_operations SET state='uncertain' WHERE state='submitting'")
        if self.settings.get('shared_distribution_balance'):
            try:from .distribution_balance import schema as balance_schema
            except ImportError:from distribution_balance import schema as balance_schema
            balance_schema(self.db)
        if self.settings.get('daily_result_reuse'):
            try:from .daily_reuse import initialize
            except ImportError:from daily_reuse import initialize
            initialize(self)

    def eligible(self,source):
        return super().eligible(source) and base.stamp(source['received_at'])>=self.live_cutoff

    @diagnostics.traced('sig015','inspect_item')
    def inspect(self,item,source):
        snapshot=self._sheet_snapshots.get(item['item_key'])
        if snapshot is None:
            saved=self.load_operation(item['item_key'])
            snapshot=saved.get('sheet_snapshot') if saved else None
        identity=[item['marketplace'],item['store'],item['sku']]
        resolution=dict(rule='SIG015_CURRENT_CARD_MAPPING_PREFLIGHT_V1_20261125',source='exact_google_source_row',snapshot=snapshot)
        try:
            if not isinstance(snapshot,dict) or snapshot.get('identity')!=identity or snapshot.get('spreadsheet_id')!='1NhhwgWeIKx-A7WAXwBS39PBZzoS2w3MpsKoyb1yoIMo' or snapshot.get('sheet_id')!=1707372995:
                raise ValueError('Нет однозначной исходной строки для сверки SKU и артикула')
            values=snapshot.get('values')
            partial=(snapshot.get('state')=='matched' and isinstance(values,list) and values[:3]==identity and (len(values)<5 or not values[3]))
            if snapshot.get('state')!='matched' or partial:
                reason=str(snapshot.get('reason') or '')
                if not partial and (snapshot.get('state')!='unknown' or (reason!='Source exact-match count: 0' and not reason.startswith('Source read unavailable:'))):
                    raise ValueError('Неоднозначная или противоречивая исходная строка; резервный поиск не обходит конфликт')
                if self.mapping_reader is None:raise ValueError('Резервный справочник сопоставления недоступен')
                mapping=self.mapping_reader.lookup(item)
                resolution.update(rule='SIG015_SIGNAL_ITEM_REQUIRED_V1_20261127',source='full_master',master_mapping=mapping,source_row_missing=True)
                if (mapping.get('state')!='matched' or mapping.get('identity')!=identity
                    or mapping.get('book')!='102UCSV0KZ4zlA-D1siATWfnL_Jgf4XFMV1rO9ChqFGQ' or mapping.get('title')!='импорт цен'
                    or not isinstance(mapping.get('internal_article'),str) or not mapping['internal_article']):
                    raise ValueError('Не удалось однозначно сопоставить SKU в полном справочнике: '+str(mapping.get('reason') or mapping.get('state')))
                # Working mapping only, NOT an invented row or source stock snapshot.
                values=[*identity,mapping['internal_article'],mapping.get('product_name') or '']
            if not isinstance(values,list) or len(values)<5 or values[:3]!=identity or not isinstance(values[3],str) or not values[3]:
                raise ValueError('Идентификаторы исходной строки не совпадают с сигналом')
            aliases=('oz','ozon') if item['marketplace']=='oz' else ('wb','wb')
            rows=[dict(r) for r in self.catalog.execute('SELECT * FROM product_listing WHERE marketplace IN (?,?) AND store=? AND marketplace_sku=?',(*aliases,item['store'],item['sku']))]
            if len(rows)>1:raise ValueError('Неоднозначное сопоставление SKU в каталоге')
            cached=rows[0] if rows else {}
            resolution['catalog_before']=cached
            article=values[3]
            # Only case-equivalence is allowed; never strip suffixes or repair digits.
            if isinstance(cached.get('internal_article'),str) and cached['internal_article'].casefold()==article.casefold():
                article=cached['internal_article']
            listing=cached.get('marketplace_article',cached.get('internal_article')) if cached else article
            if not isinstance(listing,str) or not listing:raise ValueError('Не установлен точный артикул продавца')
            if item['marketplace']=='wb':
                # Discover by immutable marketplace identity, never a cached article.
                fresh=self.mcp('marketplaces_stock_get',dict(marketplace='wb',blockid=base.BLOCKS[item['store']],nmID=int(item['sku']),refresh=True))
                resolution['current_card']=fresh
                target=fresh.get('target',{});cards=fresh.get('cards',[])
                if target.get('marketplace')!='wb' or target.get('blockid')!=base.BLOCKS[item['store']] or str(target.get('nmID'))!=item['sku'] or len(cards)!=1:
                    raise ValueError('Текущая карточка не подтверждает исходные SKU/кабинет')
                card=cards[0];seller=card.get('vendorCode',card.get('offer_id'))
                if card.get('blockid_id')!=base.BLOCKS[item['store']] or str(card.get('nmID'))!=item['sku'] or not isinstance(seller,str) or not seller or target.get('offer_id')!=seller or card.get('id') not in target.get('card_ids',[]):
                    raise ValueError('Не подтверждено соответствие текущего артикула и карточки WB')
                if cached.get('internal_article')!=article or listing!=seller:
                    if article.casefold()!=seller.casefold():
                        raise ValueError('Расхождение таблицы, каталога и карточки: внутренний артикул не подтверждён')
                    article=seller
                listing=seller
            elif cached and cached.get('internal_article')!=article:
                raise ValueError('Расхождение артикула в исходной таблице и каталоге Ozon; требуется актуальное сопоставление, запрос старого артикула запрещён')
            resolution.update(query_article=article,listing_article=listing,original_article=values[3],live_sku_validation_required=True,state='confirmed')
        except Exception as exc:
            diagnostics.record_error('sig015','mapping_verify',exc,item)
            key='fbs' if isinstance(exc,(RuntimeError,TimeoutError,OSError)) else 'identity'
            return dict(source=source,original_positions=json.loads(item['positions_json']),checked_at=self.clock(),actual={},raw={},facts=[],source_snapshot=dict(text=source['text']),errors={key:str(exc)},result='read_error',identity_resolution=dict(resolution,state='unavailable' if key=='fbs' else 'conflict'))
        # This per-observation mapping does not silently overwrite the shared catalog.
        original=self.catalog
        original_read=self.mcp;reused=[]
        expected=dict(marketplace='wb',blockid=base.BLOCKS[item['store']],nmID=int(item['sku']),offer_id=listing,refresh=True) if item['marketplace']=='wb' else None
        def discovery_read(name,args):
            response=resolution.get('current_card')
            if (self.settings.get('initial_read_reuse') is True and not reused and expected is not None
                and name=='marketplaces_stock_get' and args==expected and isinstance(response,dict)):
                reused.append(dict(rule='SIG015_INITIAL_READ_REUSE_V1_20261203',purpose='same_inspection_wb_metadata',
                    source_signal_id=source['id'],source_item_key=item['item_key'],observed_at=response.get('live_checked_at'),
                    reused_at=self.clock(),new_measurement=False,mcp_calls=0))
                return json.loads(base.js(response))
            return original_read(name,args)
        with closing(sqlite3.connect(':memory:')) as overlay:
            overlay.row_factory=sqlite3.Row
            overlay.execute('CREATE TABLE product_listing(marketplace,store,marketplace_sku,internal_article,product_name,marketplace_article)')
            overlay.execute('INSERT INTO product_listing VALUES(?,?,?,?,?,?)',(item['marketplace'],item['store'],item['sku'],article,values[4],listing))
            try:
                self.catalog=overlay
                self.mcp=discovery_read
                result=super().inspect(item,source)
            finally:self.catalog=original;self.mcp=original_read
        if reused:result['initial_read_reuse']=reused
        result['identity_resolution']=resolution
        saved=self.load_operation(item['item_key'])
        if saved and saved.get('read_retry'):
            try:
                from .warehouse_scan import account_exhausted
            except ImportError:
                from warehouse_scan import account_exhausted
            account_exhausted(result,saved['read_retry'],self.clock())
        if item['marketplace']=='wb' and 'fbs' not in result['actual']:
            # Preflight may already contain a real number. A subsequent failed
            # read blocks actions, but cannot erase that exact-card observation.
            fresh: Any=resolution['current_card'];stock: Any=fresh.get('live_stock')
            warehouses=[r for r in fresh.get('warehouses',[]) if r.get('general')==1 and r.get('warehouse_type')=='fbs']
            try:
                if fresh.get('live_error') or not isinstance(stock,dict) or len(warehouses)!=1 or stock.get('warehouse_id')!=warehouses[0]['warehouse_id'] or stock.get('chrtID')!=fresh['cards'][0].get('chrtID'):
                    raise ValueError('Unconfirmed preflight stock identity')
                q=base.quantity(stock.get('stock'));checked=base.stamp(fresh['live_checked_at'],fresh.get('timezone'))
                result['actual']['fbs']=dict(quantity=q,warehouse_id=stock['warehouse_id'],chrtID=stock['chrtID'],checked_at=checked.isoformat(),coverage='Основной general FBS-склад, размер точной карточки',source='current_card_mapping_preflight',report_only=True)
                result.setdefault('accounted',{})['fbs']=dict(quantity=q,assumed_zero=False,reason=result['errors'].get('fbs'))
            except (ValueError,TypeError,KeyError):pass
        try:from .available_stock_policy import apply
        except ImportError:from available_stock_policy import apply
        apply(result,saved.get('read_retry',{}) if saved else {},self.settings.get('available_stock_policy') is True)
        return result

    def load_operation(self,key) -> Any:
        row=self.db.execute('SELECT * FROM sig015_live_operations WHERE item_key=?',(key,)).fetchone()
        if not row:return None
        obj=json.loads(row['payload_json']);obj['state']=row['state'];return obj

    def save(self,item,obj,state):
        obj['state']=state
        with self.db:
            self.db.execute('INSERT INTO sig015_live_operations VALUES(?,?,?,?,?) ON CONFLICT(item_key) DO UPDATE SET state=excluded.state,payload_json=excluded.payload_json,updated_at=excluded.updated_at',
                (item['item_key'],item['signal_id'],state,base.js(obj),self.clock()))
            if state not in ('finished','finished_uncertain') and obj.get('before'):
                e=obj['before'];article=e.get('catalog',{}).get('internal_article') or item['sku'] or 'unknown-position'
                self.registry.record_action(self.db,item['signal_id'],item['item_key'],article,
                    item['marketplace'] or 'unknown',item['store'],'unknown' if state=='uncertain' else 'pending',
                    'Обработка SIG-015: '+state,dict(mode='LIVE',stage=state,operation=obj),self.clock())

    def due(self,seconds):return (base.stamp(self.clock())+timedelta(seconds=seconds)).isoformat()

    def action(self,e):
        if 'situation8' in e['facts']:
            try:from .distribution_balance import MESSAGE
            except ImportError:from distribution_balance import MESSAGE
            return MESSAGE
        if e.get('distribution_balance',{}).get('state')=='unknown':
            return 'Проверка не завершена: не удалось однозначно сопоставить распределение остатка по связанным карточкам.'
        if 'situation6' in e['facts']:
            override=e['real_stocks_override'];history=override.get('cell_edit_history',{})
            attribution='автор и время изменения не установлены'
            if (history.get('state')=='verified' and history.get('source')=='google_cell_edit_history'
                and history.get('article')==override.get('article') and history.get('cell')==override.get('cell')
                and override.get('cell') and type(history.get('quantity')) in (int,float) and history['quantity']==0
                and history.get('author') and history.get('edited_at')):
                try:
                    edited=base.stamp(history['edited_at']).astimezone(ZoneInfo('Europe/Moscow'))
                    attribution=str(history['author'])+', '+edited.strftime('%d.%m.%y в %H:%M МСК')
                except (ValueError,TypeError):pass
            return 'Товар обнулён с помощью таблицы «Реальные остатки». ('+attribution+')\n'+override['url']
        if ('real_stocks' in e.get('errors',{})
            or e.get('real_stocks_override',{}).get('state') in ('unknown','ambiguous')):
            return 'Проверка не завершена: не удалось однозначно проверить таблицу «Реальные остатки».'
        if 'situation4' in e['facts']:return DISTRIBUTION
        if e['result']=='unagreed':
            if e.get('sale_reason_assessment',{}).get('state')=='ambiguous' and e.get('exception_check',{}).get('active'):
                reason=' '.join(str(e['exception_check'].get('reason') or '').split())[:200]
                return 'Требуется уточнить причину действующего исключения: «'+reason+'». Автоматическое снятие не выполнено.'
            return base.UNAGREED
        if e['result'] in ('read_error','unknown_diagnostic'):
            positives=[r for r in e.get('warehouse_scan',{}).get('rows',[]) if not r.get('verified') and (r.get('quantity') or r.get('cached_quantity') or 0)>0]
            if positives:
                text='; '.join('«'+r['name']+'»: '+str(r.get('quantity') if r.get('quantity') is not None else r['cached_quantity'])+' шт.' for r in positives)
                return 'Проверка не завершена: есть известные положительные остатки на складах продавца — '+text+'. Живой остаток не подтверждён; вывод о нераспределении не сделан.'
            if 'identity' in e['errors'] and e.get('identity_resolution',{}).get('rule')=='SIG015_CURRENT_CARD_MAPPING_PREFLIGHT_V1_20261125':
                return 'Проверка не завершена: '+e['errors']['identity']+'. Остатки другого артикула не подставлены; команды не выполнены.'
            return 'Проверка не завершена: ' + ('не найдено однозначное соответствие SKU.' if 'identity' in e['errors'] else 'не удалось получить пригодные данные MCP QRsite.')
        return e.get('proposed_journal',{}).get('action',base.UNAGREED)

    def known_company_for_report(self,item,e):
        # Company stock belongs to block+article, not marketplace SKU. A failed
        # later read must not erase a fresh observation from this same signal.
        # Reuse is report-only: never repair the failed live checks or authorize
        # a business command using this reference.
        if e.get('actual',{}).get('company') is not None:return
        article=e.get('catalog',{}).get('internal_article')
        block=2 if item['store']=='laser' else 13 if item['store'] in ('ultra','novok') else None
        if not article or block is None:return
        candidates=[]
        for row in self.db.execute('SELECT item_key,store,evidence_json FROM sig015_test_items WHERE signal_id=? AND item_key<>? AND state=?',(item['signal_id'],item['item_key'],'done')):
            peer=json.loads(row['evidence_json'] or '{}');stock=peer.get('actual',{}).get('company')
            if (not stock or peer.get('catalog',{}).get('internal_article')!=article or stock.get('blockid')!=block
                or (2 if row['store']=='laser' else 13 if row['store'] in ('ultra','novok') else None)!=block):continue
            try:
                q=base.quantity(stock.get('quantity'));updated=base.stamp(stock['source_updated_at'],'Europe/Moscow')
                if not 0 <= (base.stamp(self.clock())-updated).total_seconds() <= 1800:continue
            except (ValueError,TypeError,KeyError):continue
            candidates.append((updated,row['item_key'],stock,q))
        if not candidates:return
        latest=max(r[0] for r in candidates);latest_rows=[r for r in candidates if r[0]==latest]
        if len({r[3] for r in latest_rows})!=1:return
        _,key,stock,q=latest_rows[0]
        e['company_reference']=dict(report_only=True,source_item_key=key,internal_article=article,**stock)
        e.setdefault('accounted',{})['company']=dict(quantity=q,assumed_zero=False,reason=None,source='same_signal_company_reference')

    @diagnostics.traced('sig015','finalize_item_and_journal')
    def finish(self,item,obj,e,action,status):
        e=json.loads(base.js(e))
        decision=human.get(self.db,item['item_key']) if obj.get('human_decision') else None
        if decision:
            action=human.decision_text(decision)+action
            e['human_decision']={k:decision[k] for k in ('token','reason','answer','actor_id','actor_name','answered_at','message_id','chat_id','thread_id')}
            e['human_decision']['rule']=human.RULE
            e['observed_matrix_facts']=list(e.get('facts',[]))
            e['facts']=['situation7']
            e['rule_id']=human.RULE
        if not obj.get('request_key'):
            self.known_company_for_report(item,e)
        e['rule_mode']='LIVE';e['live_rule_id']=RULE;e['live_authorization']=self.settings['live_authorization']
        e['final_action']=action;e['outcome_status']=status
        if 'situation1' in e['facts'] and not obj.get('request_key') and not decision:
            e['message_format']='SIG015_S1_UNIFIED_SHORT_MESSAGE_V1_20261123'
        e['source_snapshot']['sheet_snapshot']=obj.get('sheet_snapshot')
        if obj.get('before'):e['before_action']=obj['before']
        if obj.get('job'):e['operation_job']=obj['job']
        if obj.get('request_key'):e['operation_request_key']=obj['request_key']
        # Adapter owns durable claim and readonly reconciliation for unknown append.
        try:
            journal_item=dict(item)
            if obj.get('available_stock_policy_recovery',{}).get('rule')=='SIG015_AVAILABLE_NUMBERS_ALL_WAREHOUSES_AFTER5_V1_20261127':
                journal_item['item_key']=item['item_key']+':available-stock-20261127'
            if obj.get('mapping_recovery',{}).get('rule')=='SIG015_SIGNAL_ITEM_REQUIRED_V1_20261127':
                journal_item['item_key']=item['item_key']+':signal-item-required-20261127'
            if decision:
                journal_item['item_key']=item['item_key']+':human:'+decision['token']
            if obj.get('owner_resume',{}).get('rule')=='SIG015_OTHER_WAREHOUSE_UNKNOWN_ZERO_AFTER5_V1_20261126':
                # New authorized action, same current daily row; preserve the
                # previous confirmed claim and never bypass uncertain writes.
                journal_item['item_key']=item['item_key']+':owner-resume-20261126'
            receipt=self.journal.append(journal_item,e,action)
        except Exception as exc:
            receipt=dict(state='uncertain',error=type(exc).__name__)
        e['google_journal']=receipt
        if receipt.get('state')!='confirmed':e['outcome_status']='unknown'
        obj['final']=e
        self.save(item,obj,'finished_uncertain' if status=='unknown' and obj.get('request_key') else 'finished')
        with self.db:
            self.db.execute("UPDATE sig015_test_items SET state='done',evidence_json=?,completed_at=? WHERE item_key=?",(base.js(e),self.clock(),item['item_key']))
            if decision:
                self.db.execute("UPDATE sig015_exception_decisions SET state='done',updated_at=? WHERE token=?",(self.clock(),decision['token']))
                human.event(self.db,decision['token'],'finished',self.clock(),dict(action=action,status=e['outcome_status'],evidence=e))

    @diagnostics.traced('sig015','advance_item')
    def advance(self,item,source):
        obj=self.load_operation(item['item_key'])
        if obj and obj['state'] in ('finished','finished_uncertain'):
            with self.db:
                self.db.execute("UPDATE sig015_test_items SET state='done',evidence_json=?,completed_at=? WHERE item_key=?",(base.js(obj['final']),self.clock(),item['item_key']))
            return
        if not obj:
            if self.settings.get('daily_result_reuse'):
                try:from .daily_reuse import apply as reuse_result
                except ImportError:from daily_reuse import apply as reuse_result
                if reuse_result(self,item,source):return
            try:snapshot=self.journal.source_snapshot(item)
            except Exception as exc:snapshot=dict(state='unknown',error=type(exc).__name__)
            self._sheet_snapshots[item['item_key']]=snapshot
            obj=dict(sheet_snapshot=snapshot)
            if self.settings.get('stock_read_retry'):
                before=retry_measure(self,item,source,obj)
                if before is None:return
            else:before=self.inspect(item,source)
            obj['before']=before
            self.save(item,obj,'checked')
        elif obj['state']=='reading':
            before=retry_measure(self,item,source,obj)
            if before is None:return
            obj['before']=before
            self.save(item,obj,'checked')
        if obj['state']=='awaiting_human':
            decision=human.get(self.db,item['item_key'])
            human.deliver(self,item,decision)
            if not decision or decision['state']!='decided':return
            if not human.hide_buttons(self,decision):return
            obj['human_decision']=dict(token=decision['token'],answer=decision['answer'])
            e=self.inspect(item,source);obj['before']=e
            if decision['answer']=='n':
                check=e.get('exception_check',{})
                action='Исключение сохранено. Остатки и настройки не изменялись.' if check.get('verified') and check.get('active') else 'Изменения не выполнялись; текущее включённое исключение не подтверждено.'
                self.finish(item,obj,e,action,'already_equal' if check.get('verified') and check.get('active') else 'unknown')
                return
            self.save(item,obj,'checked')
        if obj['state']=='checked':
            e: Any=obj['before']
            if (self.settings.get('human_exception_decisions') is True
                and not obj.get('human_decision')
                and human.candidate(e,obj.get('read_retry',{}))):
                decision=human.ensure(self,item,e)
                obj['human_token']=decision['token']
                self.save(item,obj,'awaiting_human')
                human.deliver(self,item,decision)
                return
            if e.get('diagnostic_fbs_zero') and not self.real_stocks:
                e['facts']=[s for s in e['facts'] if s!='situation4']
                e['real_stocks_override']=dict(state='unknown',reason='Required table reader unavailable')
                e['result']='read_error'
            if self.real_stocks and 'situation4' in e['facts'] and (e.get('accounted',{}).get('fbo',{}).get('quantity')==0 or self.settings.get('shared_distribution_balance')) and 'real_stocks_override' not in e:
                try:override=self.real_stocks(item,e)
                except Exception as exc:override=dict(state='unknown',error=type(exc).__name__)
                if not isinstance(override,dict):override=dict(state='unknown',reason='Invalid table response')
                e['real_stocks_override']=override
                if override.get('state')=='zero':
                    e['facts'].remove('situation4');e['facts'].append('situation6')
                    e['result']='real_stocks_zero'
                elif not allows_distribution(item,override):
                    e['facts'].remove('situation4');e['result']='read_error'
                    e['errors']['real_stocks']='Override table not reliably checked'
                self.save(item,obj,'checked')
            if self.settings.get('shared_distribution_balance') and 'situation4' in e['facts'] and 'distribution_balance' not in e:
                override=e.get('real_stocks_override',{})
                if not allows_distribution(item,override):
                    e['facts'].remove('situation4');e['result']='read_error'
                    e['real_stocks_override']=dict(override,state='unknown')
                    e['errors']['real_stocks']='Override table not reliably checked'
                else:
                    try:from .distribution_balance import step,RULE as balance_rule
                    except ImportError:from distribution_balance import step,RULE as balance_rule
                    assessment=step(self,item,source,e)
                    if assessment is None:return
                    e['distribution_balance']=assessment
                    if assessment['confirmed']:
                        e['facts'].append('situation8');e['rule_id']=balance_rule;e['message_format']=balance_rule
                    elif assessment.get('state')=='unknown':
                        e['facts'].remove('situation4');e['result']='read_error';e['errors']['distribution_balance']=assessment.get('reason')
                self.save(item,obj,'checked')
            allowed=human.approved_removal(self,item,e,obj) if obj.get('human_decision') else 'situation5' in e['facts']
            if not allowed:
                status='already_equal' if any(s in e['facts'] for s in ('situation1','situation2','situation8')) else 'failed' if e['result']=='read_error' else 'pending'
                action='Снятие не выполнено: условия изменились или свежие адресные проверки не подтвердили безопасность. Требуется новое решение.' if obj.get('human_decision') else self.action(e)
                self.finish(item,obj,e,action,status);return
            active=self.db.execute('''SELECT o.item_key FROM sig015_live_operations o JOIN sig015_test_items i ON i.item_key=o.item_key
                WHERE i.marketplace=? AND i.store=? AND i.sku=? AND o.item_key<>? AND o.state IN ('submitting','submitted','waiting','uncertain','finished_uncertain')''',
                (item['marketplace'],item['store'],item['sku'],item['item_key'])).fetchone()
            if active:
                self.finish(item,obj,e,'Есть незавершённый запрос снятия исключения по этой карточке. Повторная команда не отправлена.','unknown');return
            # Fresh measured FBS/company and exception identity immediately before write.
            e=self.inspect(item,source);obj['before']=e
            allowed=human.approved_removal(self,item,e,obj) if obj.get('human_decision') else 'situation5' in e['facts']
            if not allowed:
                action='Снятие не выполнено: условия изменились при повторной адресной проверке. Требуется новое решение.' if obj.get('human_decision') else self.action(e)
                self.finish(item,obj,e,action,'pending');return
            target=e['raw']['fbs']['target']
            key='sig015-remove-'+hashlib.sha256(item['item_key'].encode()).hexdigest()[:40]
            params=dict(marketplace='ozon' if item['marketplace']=='oz' else 'wb',blockid=base.BLOCKS[item['store']],
                offer_id=target['offer_id'],request_key=key)
            if item['marketplace']=='oz':params['product_id']=target['product_id']
            else:params['nmID']=int(item['sku'])
            obj.update(request_key=key,params=params,submitted_at=self.clock(),deadline=self.due(3600))
            self.save(item,obj,'submitting')
            try:
                response=self.mcp('marketplaces_stock_exception_remove',params)
                obj['response']=response
                job_id=response.get('job_id')
                if not isinstance(job_id,str) or not job_id:raise ValueError('No job id returned')
                obj['job_id']=job_id;self.save(item,obj,'submitted')
            except Exception as exc:
                obj['error']=type(exc).__name__;obj['next_at']=self.due(self.settings.get('poll_seconds',60))
                self.save(item,obj,'uncertain');return
        if obj.get('next_at') and base.stamp(self.clock())<base.stamp(obj['next_at']):return
        expired=base.stamp(self.clock())>=base.stamp(obj['deadline'])
        if obj['state']=='uncertain':
            if not expired:
                obj['next_at']=self.due(self.settings.get('poll_seconds',60));self.save(item,obj,'uncertain');return
            after=self.inspect(item,source)
            self.finish(item,obj,after,'Результат запроса снятия исключения не подтверждён за 1 час. Повторная команда не отправлена.','unknown');return
        try:
            job=self.mcp('marketplaces_stock_job_status',dict(job_id=obj['job_id'],refresh=True));obj['job']=job
            if job.get('job_id')!=obj['job_id']:raise ValueError('Job identity mismatch')
            if job.get('request_key')!=obj['request_key']:raise ValueError('Job request key mismatch')
            self.target(job,item,obj['params']['offer_id'])
            if job.get('status') in ('failed','error','cancelled'):
                after=self.inspect(item,source)
                self.finish(item,obj,after,'Снять исключение не удалось: сервер вернул ошибку.','failed');return
            if job.get('status')=='completed':
                after=self.completion_evidence(item,obj['before'],job);obj['after']=after
                c=after['completed_operation']
                if c['exception_removed'] and c['fbs_appeared']:
                    zero_assumed=obj['before']['accounted']['fbo']['assumed_zero']
                    action=('' if obj.get('human_decision') else 'FBO принят за 0 по правилу. ' if zero_assumed else 'FBO распродан. ')+'Исключение удалено, появление FBS подтверждено.'
                    self.finish(item,obj,after,action,'updated');return
                if expired:
                    action=('Исключение удалено. ' if c['exception_removed'] else 'Снятие исключения не подтверждено. ')+'FBS не появился за 1 час.'
                    self.finish(item,obj,after,action,'failed' if c['exception_removed'] else 'unknown');return
            elif expired:
                after=self.inspect(item,source)
                self.finish(item,obj,after,'Снятие исключения не подтверждено за 1 час: задание сервера не завершено.','unknown');return
        except Exception as exc:
            obj['read_error']=type(exc).__name__
            if expired:
                after=self.inspect(item,source)
                self.finish(item,obj,after,'Контроль после снятия исключения не подтверждён за 1 час: ошибка чтения. Повторная команда не отправлена.','unknown');return
        obj['next_at']=self.due(self.settings.get('poll_seconds',60));self.save(item,obj,'waiting')

    def stock_line(self,evidence) -> str:
        blocked=evidence.get('read_retry',{}).get('blocked',[])
        text=super().stock_line(evidence)
        labels={'company':'1С','fbs':'FBS','fbo':'FBO'}
        for key in blocked:
            if evidence.get('accounted',{}).get(key,{}).get('assumed_zero',True):
                old=labels[key]+' — 0 шт. — принято по правилу, источник не подтвердил количество'
                text=text.replace(old,labels[key]+' — количество не подтверждено (ошибка доступа/сопоставления)')
        return text

    def detail(self,item,evidence):
        e=evidence
        if e.get('daily_reuse'):
            proof=e['daily_reuse'];at=base.stamp(proof['morning_source_at']).astimezone(ZoneInfo('Europe/Moscow'))
            text=proof['detail']
            if e.get('message_format') in ('SIG015_SHARED_FBS_DISTRIBUTION_BALANCE_V1_20261130','SIG015_SHARED_FBS_DISTRIBUTION_BALANCE_V2_20261130'):
                original=dict(e);original.pop('daily_reuse')
                text=self.detail(item,original)
            return text+'\nИспользован результат утреннего сигнала от '+at.strftime('%d.%m.%Y в %H:%M')+' МСК; повторная проверка не выполнялась.'
        if e.get('message_format') in ('SIG015_SHARED_FBS_DISTRIBUTION_BALANCE_V1_20261130','SIG015_SHARED_FBS_DISTRIBUTION_BALANCE_V2_20261130'):
            cat=e.get('catalog',{});positions=e.get('original_positions') or [{}]
            name=cat.get('product_name') or positions[0].get('name') or ''
            article=cat.get('internal_article')
            if article:
                subject=' · '.join(v for v in (name,article) if v)
            else:
                market={'wb':'Wildberries','oz':'Ozon'}.get(item['marketplace'],item['marketplace'] or '?')
                store={'ultra':'ИП Дмитриева (ULTRA)','laser':'Лазер-мастер','novok':'ИП Новокшенов'}.get(item['store'],item['store'] or '?')
                subject=' · '.join(v for v in (name,market,store,item['sku'] or 'SKU не установлен') if v)
            text=subject+'\n'+e['final_action']
            if e.get('google_journal',{}).get('state')!='confirmed':text+='\nЗапись в журнал не подтверждена.'
            return text
        # Persisted final outcome must not be reclassified as the old pre-action case.
        market={'wb':'Wildberries','oz':'Ozon'}.get(item['marketplace'],item['marketplace'] or '?')
        store={'ultra':'ИП Дмитриева (ULTRA)','laser':'Лазер-мастер','novok':'ИП Новокшенов'}.get(item['store'],item['store'] or '?')
        cat=e.get('catalog',{});name=cat.get('product_name') or e['original_positions'][0].get('name') or ''
        lines=[market,store,f"{item['sku']} · {cat.get('internal_article') or 'артикул не установлен'} · {name}",e['final_action']]
        if e.get('message_format')=='SIG015_S1_UNIFIED_SHORT_MESSAGE_V1_20261123':
            return '\n'.join(lines)
        lines.append(self.stock_line(e))
        check=e.get('exception_check',{})
        active=('да' if check.get('active') else 'нет') if check.get('verified') else 'не подтверждено'
        lines.append('В исключениях: '+active+'.')
        exhausted=e.get('read_retry',{}).get('exhausted',[])
        if exhausted:
            labels={'company':'1С','fbs':'FBS','fbo':'FBO'}
            lines.append('После 5 попыток количество не подтверждено: '+', '.join(labels[k] for k in exhausted)+'.')
        if e.get('company_reference'):
            lines.append('1С — ранее подтверждённый остаток того же склада и артикула в этой обработке; повторное чтение не удалось.')
        if e.get('google_journal',{}).get('state')=='confirmed':
            operation=e['google_journal'].get('operation')
            lines.append('Запись в журнале уже есть, без изменений.' if operation=='unchanged' else 'Запись в журнале обновлена.' if operation=='update' else 'Запись в журнал сделана.')
        else:lines.append('Запись в журнал не подтверждена; требуется проверка, повторная запись не отправлялась.')
        if any(v.get('assumed_zero') for v in e.get('accounted',{}).values()) or not all(k in e['actual'] for k in ('company','fbs','fbo')):
            lines.append('Источник остатков: MCP QRsite; отмеченный 0 принят из-за отсутствия пригодных данных.')
        return '\n'.join(lines)

    def project(self,item):
        e=json.loads(item['evidence_json']);cat=e.get('catalog',{});structured=dict(sku=item['sku'],unit='шт.') if item['sku'] else dict(unit='шт.')
        if cat.get('product_name'):structured['product_name']=cat['product_name']
        if e.get('operation_job',{}).get('job_id'):structured['external_job_id']=e['operation_job']['job_id']
        for key in ('before_action',):
            if e.get(key,{}).get('actual',{}).get('fbs'):structured['stock_before']=e[key]['actual']['fbs']['quantity']
        if e['actual'].get('fbs'):
            f=e['actual']['fbs'];structured.update(stock_after=f['quantity'],warehouse_id=f['warehouse_id'],verification_at=f['checked_at'])
        with self.db:
            self.registry.record_action(self.db,item['signal_id'],item['item_key'],cat.get('internal_article') or item['sku'] or 'unknown-position',
                item['marketplace'] or 'unknown',item['store'],e['outcome_status'],self.detail(item,e),e,item['completed_at'],structured=structured)
            self.db.execute('UPDATE sig015_test_items SET projected=1 WHERE item_key=?',(item['item_key'],))

    def report_chunks(self,blocks,signal_id):
        try:from .distribution_balance import MESSAGE
        except ImportError:from distribution_balance import MESSAGE
        seen=set();filtered=[]
        for text in blocks:
            if MESSAGE in text.splitlines():
                if text in seen:continue
                seen.add(text)
            filtered.append(text)
        return [text.replace('ТЕСТ SIG-015','SIG-015',1) for text in base.chunks(filtered,signal_id)]

    def discussion_independent(self,source):
        if self.settings.get('shared_distribution_balance'):
            for row in self.db.execute("SELECT evidence_json FROM sig015_test_items WHERE signal_id=? AND state='done'",(source['id'],)):
                if json.loads(row[0] or '{}').get('message_format') in ('SIG015_SHARED_FBS_DISTRIBUTION_BALANCE_V1_20261130','SIG015_SHARED_FBS_DISTRIBUTION_BALANCE_V2_20261130'):return True
        if not self.settings.get('mcp_failure_retry'):return False
        try:
            from .connection_retry import get
        except ImportError:
            from connection_retry import get
        row=get(self,source['id'])
        return bool(row and row['state']=='exhausted')

    def process_source(self,source):
        for row in self.db.execute('SELECT * FROM sig015_test_items WHERE signal_id=? ORDER BY rowid',(source['id'],)).fetchall():
            item=dict(row)
            if item['state']=='pending':self.advance(item,source)
            item=self.db.execute('SELECT * FROM sig015_test_items WHERE item_key=?',(item['item_key'],)).fetchone()
            if item['state']=='done':
                human.finalize(self,item)
                if not item['projected']:self.project(item)
        try:from . import partial_batches as batches
        except ImportError:import partial_batches as batches
        if batches.exists(self.db,source['id']) or batches.active(self,source):
            batches.plan(self,source)
            if batches.exists(self.db,source['id']):
                batches.deliver(self,source)
                return
        self.plan_report(source);self.deliver(source)

    def cycle(self) -> Any:
        if self.settings.get('live_mode') is not True or self.settings.get('test_mode') is not False or self.settings.get('enabled') is not True:return dict(guard='disabled')
        for row in self.db.execute("SELECT * FROM signals WHERE type='SIG-015' AND chat_id=? AND historical=0 ORDER BY id",(str(base.CHANNEL),)).fetchall():
            source=dict(row)
            if self.eligible(source):self.ingest(source)
        for row in self.db.execute('SELECT source_json FROM sig015_test_sources ORDER BY signal_id').fetchall():
            source=json.loads(row['source_json'])
            if not self.eligible(source):continue
            if self.settings.get('mcp_failure_retry'):
                try:
                    from .connection_retry import run
                except ImportError:
                    from connection_retry import run
                run(self,source,lambda:self.process_source(source))
            else:self.process_source(source)
        return dict(mode='LIVE',items=self.db.execute('SELECT COUNT(*) FROM sig015_test_items').fetchone()[0],outbox=dict(self.db.execute('SELECT state,COUNT(*) FROM sig015_test_outbox GROUP BY state')))

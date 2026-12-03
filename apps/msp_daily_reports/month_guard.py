"""Durable current-month selector guard; no arbitrary sheet edits or report sends."""
from datetime import date,datetime,timedelta
import fcntl,hashlib,json,os
from pathlib import Path
from zoneinfo import ZoneInfo
try:from .period_value import month
except ImportError:from period_value import month

RULE='MSP_REPORT_MONTH_PREFLIGHT_V1_20261202'
MSK=ZoneInfo('Europe/Moscow')
SETTLE_SECONDS=60
STABLE_SECONDS=5

class WriteRejected(Exception):pass

def atomic(path,value):
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    temp=path.with_suffix('.tmp')
    with temp.open('w') as stream:
        os.fchmod(stream.fileno(),0o600)
        json.dump(value,stream,ensure_ascii=False,sort_keys=True,allow_nan=False)
        stream.flush();os.fsync(stream.fileno())
    os.replace(temp,path)
    fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)

def serial_day(value):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or value!=int(value) or not 1<=value<=100000:
        raise ValueError('Selector is not a date serial')
    return date(1899,12,30)+timedelta(days=int(value))

def norm(value):return ''.join(str(value).split())

def choose(values,target,*,locale=None):
    candidates=[]
    for value in values:
        try:
            if month(value,locale=locale)==target and value not in candidates:candidates.append(value)
        except (ValueError,TypeError,OverflowError):continue
    if len(candidates)!=1:raise ValueError('Current month is not a unique dropdown choice')
    return candidates[0]

class MonthGuard:
    def __init__(self,root,client,notify):
        self.root=Path(root)/'preflight'/'month'
        self.client=client;self.notify=notify

    def step(self,instant,payload=None,allow_write=True):
        if instant.tzinfo is None:raise ValueError('Aware business time required')
        local=instant.astimezone(MSK);day=local.date();target=(day-timedelta(days=1)).replace(day=1)
        self.root.mkdir(mode=0o700,parents=True,exist_ok=True)
        with (self.root/'month.lock').open('a') as lock:
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:return {'status':'BUSY','rule':RULE}
            path=self.root/(day.isoformat()+'.json')
            state=json.loads(path.read_text()) if path.exists() else {'rule':RULE,'business_day':day.isoformat(),'notifications':{},'writes':[]}
            if not state.get('observed_month') and state.get('observed_cell'):
                try:state['observed_month']=month(state['observed_cell']['serial']).strftime('%Y-%m')
                except (KeyError,ValueError,TypeError):pass
            if state.get('status')=='READ_UNAVAILABLE' and not state.get('read_error'):
                state.setdefault('read_error_history',[]).append({'stage':'unknown_legacy','code':'LEGACY_CLASS_ONLY','error_class':state.get('safe_error_class','unknown'),'observed_at':state.get('checked_at')})
            def save():atomic(path,state)
            def notice(key,text):
                if key in state['notifications']:return
                state['notifications'][key]={'status':'sending','text':text};save()
                try:
                    response=self.notify(text)
                    if not isinstance(response,dict) or not isinstance(response.get('message_id'),int):raise ValueError()
                    state['notifications'][key].update(status='sent',message_id=response['message_id'])
                except Exception:state['notifications'][key]['status']='uncertain'
                save()
            def done(status,reason=None):
                state.update(status=status,checked_at=local.isoformat(),target_month=target.isoformat(),reason=reason)
                save();return dict(status=status,reason=reason,rule=RULE,state_path=str(path))
            def blocked(status,description):
                known=state.get('observed_month')
                if selector_confirmed:
                    label=f'В K1 подтверждён {known}; нужен {target:%Y-%m}.'
                elif known:
                    label=f'Сейчас повторное чтение K1 не подтверждено. Последнее подтверждение: {known}, {state.get("selector_checked_at","время не записано")}.'
                else:
                    label=f'Текущее значение K1 прочитать не удалось; нужен {target:%Y-%m}.'
                notice('issue:'+status,f'⚠️ Проверка месяца финансового отчёта. {label} {description} Финансовый отчёт ожидает подтверждённого свежего чтения данных.')
                return done(status,state.get('read_error',{}).get('code') if status=='READ_UNAVAILABLE' else None)
            selector_confirmed=False;stage='selector_read'
            try:
                cell=self.client.read_cell();observed=month(cell['serial'])
                state['observed_cell']=cell
                state.update(observed_month=observed.strftime('%Y-%m'),selector_checked_at=local.isoformat())
                selector_confirmed=True;save()
                if observed!=target:
                    state.setdefault('original_month',observed.strftime('%Y-%m'))
                    state['mismatch_detected']=True
                    if day.day==1:
                        return blocked('PERIOD_CONFLICT','Сегодня первое число: K1 не переключаем. Для вчерашнего отчёта нужен прошлый месяц; выбран другой период.')
                    if state.get('write',{}).get('status') in ('sending','uncertain'):
                        return blocked('WRITE_UNCERTAIN','Исход прежней записи неизвестен; повторная запись не выполняется.')
                    if not allow_write:return blocked('MONTH_CHANGED_DURING_REPORT','Месяц изменён во время формирования; требуется новый снимок.')
                    if not self.client.can_edit():return blocked('BLOCKED_PERMISSION','У серверной учётной записи нет права редактора; автоматически переключить месяц невозможно.')
                    try:selected=choose(self.client.allowed_values(cell),target,locale=cell.get('locale'))
                    except ValueError:return blocked('DROPDOWN_TARGET_MISSING','В выпадающем списке нет однозначного текущего месяца; список и форматы не изменялись.')
                    intent={'status':'sending','old':cell,'target_serial':selected,'created_at':local.isoformat()}
                    state['write']=intent;state['writes'].append(dict(intent));save()
                    try:self.client.set_month(selected,cell)
                    except WriteRejected:
                        state['write']['status']='rejected'
                        return blocked('WRITE_REJECTED','Google отклонил запись месяца; изменение не подтверждено.')
                    except Exception:state['write']['status']='uncertain';save()
                    after=self.client.read_cell()
                    if month(after['serial'])!=target or after['validation']!=cell['validation'] or after['format']!=cell['format']:
                        state['write']['status']='uncertain'
                        return blocked('WRITE_UNCERTAIN','Проверка результата записи не пройдена; повтор вслепую запрещён.')
                    state['write'].update(status='confirmed',readback=after)
                    state['settle_after']=local.timestamp()+SETTLE_SECONDS
                    state.pop('candidate',None);save();cell=after
                    state.update(observed_cell=after,observed_month=month(after['serial']).strftime('%Y-%m'),selector_checked_at=local.isoformat());save()
                elif state.get('write',{}).get('status') in ('sending','uncertain'):
                    before=state['write']['old']
                    if cell['validation']!=before['validation'] or cell['format']!=before['format']:
                        return blocked('WRITE_UNCERTAIN','Структура K1 изменилась после неизвестного результата записи.')
                    state['write'].update(status='confirmed_by_readback',readback=cell)
                    state['settle_after']=local.timestamp()+SETTLE_SECONDS
                    state.pop('candidate',None);save()
                if state.get('mismatch_detected'):
                    notice('month_selected',f'⚠️ В K1 финансового отчёта был выбран {state["original_month"]}, а для отчёта нужен {target:%Y-%m}. Сейчас нужный месяц подтверждён чтением. Проверяю обновление расчётов; фотография будет отправлена только после свежего снимка и проверки себестоимости всех кабинетов.')
                stage='report_snapshot'
                capture=self.client.capture()
                atomic(self.root/(day.isoformat()+'.pending.json'),{'rule':RULE,'read_at':local.isoformat(),'status':'UNVERIFIED','month':target.isoformat(),'capture':capture})
                if month(capture['selector']['serial'])!=target:return done('MONTH_CHANGED_DURING_READ')
                if capture['selector']['validation']!=cell['validation'] or capture['selector']['format']!=cell['format']:
                    return blocked('SELECTOR_STRUCTURE_CHANGED','В ходе чтения изменились выпадающий список или формат K1.')
                plan=capture['plan_cells']
                if norm(plan.get('B1',''))!=(day-timedelta(days=1)).strftime('%d.%m.%Y'):
                    return done('WAITING_SOURCE_DATE')
                source_text=json.dumps(capture,ensure_ascii=False)
                if any(marker in source_text for marker in ('#REF!','#N/A','#VALUE!','#DIV/0!','#ERROR!','Загрузка…','Loading…')):
                    return done('WAITING_FORMULAS')
                if payload is not None and (payload.get('date')!=(day-timedelta(days=1)).isoformat() or any(norm(value)!=norm(plan.get(key,'')) for key,value in payload.get('cells',{}).items())):
                    return done('PAYLOAD_CHANGED')
                if local.timestamp()<state.get('settle_after',0):return done('WAITING_RECALC')
                fingerprint=hashlib.sha256(json.dumps(capture,ensure_ascii=False,sort_keys=True,allow_nan=False).encode()).hexdigest()
                candidate=state.get('candidate',{})
                if candidate.get('sha256')!=fingerprint:
                    state['candidate']={'sha256':fingerprint,'observed_at':local.timestamp()}
                    return done('WAITING_STABILITY')
                if local.timestamp()-candidate['observed_at']<STABLE_SECONDS:return done('WAITING_STABILITY')
                snap=self.root/(day.isoformat()+'.snapshot.json')
                atomic(snap,{'rule':RULE,'read_at':local.isoformat(),'month':target.isoformat(),'capture':capture})
                state['snapshot_path']=str(snap)
                if state.get('mismatch_detected'):
                    notice('restored',f'Месяц финансового отчёта в K1 подтверждён: {target:%Y-%m} вместо {state["original_month"]}. Получены свежие согласованные чтения таблицы. Далее выполняется отдельная проверка себестоимости всех кабинетов; это ещё не отправка отчёта.')
                state.pop('safe_error_class',None)
                return done('READY')
            except Exception as exc:
                state['safe_error_class']=type(exc).__name__
                code=getattr(exc,'safe_code','READ_ERROR')
                state['read_error']={'stage':stage,'code':code,'error_class':type(exc).__name__,'observed_at':local.isoformat()}
                state.setdefault('read_error_history',[]).append(dict(state['read_error']))
                description=('Месяц распознан. Не удалось повторно прочитать расчёты отчёта.' if selector_confirmed and stage=='report_snapshot' else 'Не удалось повторно прочитать K1 или подтвердить её структуру.')
                return blocked('READ_UNAVAILABLE',description+' Причина: '+code+'.')

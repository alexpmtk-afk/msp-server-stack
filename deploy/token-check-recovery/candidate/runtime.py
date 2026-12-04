"""Privilege-separated root collector and Hermes notifier; fixed endpoints only."""
import argparse
from datetime import datetime, timedelta
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pwd
import sqlite3
import stat
import sys
import tempfile
import time
import socket
import ssl
from typing import Any
import urllib.error
import urllib.request
sys.path.insert(0, str(Path(__file__).resolve().parent))
from token_checks import CABINETS, RULE, MSK, RETRYABLE, ProbeFailure, probe, render, unique

STATE = Path('/var/lib/msp-cabinet-token-checks')
USER_STATE = Path('/home/hermes/.local/share/msp/cabinet-token-checks')
CREDENTIALS = Path('/etc/msp-marketplace-reports/cabinets.json')
CONFIG = Path('/usr/local/lib/msp-cabinet-token-checks/transport.json')
CHAT, THREAD = -1002485321031, 1214

def atomic(path, value, mode=0o600):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.tokens-')
    try:
        with os.fdopen(fd, 'w') as f:
            os.fchmod(f.fileno(), mode)
            json.dump(value,f,ensure_ascii=False,allow_nan=False)
            f.write('\n');f.flush();os.fsync(f.fileno())
        os.replace(name,path)
        fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:
        if os.path.exists(name):os.unlink(name)

def trusted(path, *, uid=0, private=False):
    path=Path(path)
    for p in path.parents:
        s=p.lstat()
        if s.st_uid!=uid or not stat.S_ISDIR(s.st_mode) or s.st_mode&0o022:raise ValueError('Unsafe parent')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        s=os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid!=uid or s.st_mode&0o022 or s.st_nlink!=1 or s.st_size>262144:raise ValueError('Unsafe file')
        if private and stat.S_IMODE(s.st_mode)!=0o600:raise ValueError('Unsafe private mode')
        raw=os.read(fd,262145)
        if len(raw)>262144:raise ValueError('File limit')
        return json.loads(raw,object_pairs_hook=unique)
    finally:os.close(fd)

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):raise ValueError('Redirect blocked')

def request(market, cred):
    if market=='wb' and set(cred)=={'token'}:
        url='https://common-api.wildberries.ru/ping';data=None
        headers={'Authorization':cred['token'],'Accept':'application/json'}
    elif market=='ozon' and set(cred)=={'client_id','api_key'}:
        url='https://api-seller.ozon.ru/v1/roles';data=b'{}'
        headers={'Client-Id':cred['client_id'],'Api-Key':cred['api_key'],'Content-Type':'application/json','Accept':'application/json'}
    else:raise ValueError('Endpoint scope denied')
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    req=urllib.request.Request(url,data=data,headers=headers,method='GET' if market=='wb' else 'POST')
    try:
        with opener.open(req,timeout=15) as f:
            raw=f.read(262145)
            if len(raw)>262144:raise ValueError('Response limit')
            try:body=json.loads(raw,object_pairs_hook=unique)
            except (ValueError,UnicodeError):raise ProbeFailure('BAD_RESPONSE') from None
            return f.status,body,{'retry_after':f.headers.get('Retry-After')}
    except urllib.error.HTTPError as e:
        code=e.code;pause=e.headers.get('Retry-After') if e.headers else None
        e.close();return code,None,{'retry_after':pause}
    except urllib.error.URLError as e:
        reason=e.reason
        code=('TLS_CERTIFICATE_ERROR' if isinstance(reason,ssl.SSLCertVerificationError) else
              'DNS_ERROR' if isinstance(reason,socket.gaierror) else
              'REQUEST_TIMEOUT' if isinstance(reason,TimeoutError) else 'CONNECTION_ERROR')
        raise ProbeFailure(code) from None
    except TimeoutError:raise ProbeFailure('REQUEST_TIMEOUT') from None
    except ssl.SSLCertVerificationError:raise ProbeFailure('TLS_CERTIFICATE_ERROR') from None
    except OSError:raise ProbeFailure('CONNECTION_ERROR') from None

def collect(root, load_credentials, now, send, *, sleep=None, clock=None):
    start=time.monotonic()
    clock=clock or (lambda:now+timedelta(seconds=time.monotonic()-start))
    sleep=sleep or time.sleep
    day=now.astimezone(MSK).date().isoformat()
    private=root/'private'/ (day+'.json')
    public=root/'public'/ (day+'.json')
    rows: list[dict[str, Any]]
    if private.exists():
        saved=json.loads(private.read_text(),object_pairs_hook=unique)
        if saved['rule']!=RULE or saved['day']!=day:raise ValueError('Run identity')
        rows=saved['items']
        if len(rows)!=6 or tuple(r['cabinet'] for r in rows)!=CABINETS:raise ValueError('Run coverage')
        if saved['stage']!='COMPLETE':
            for r in rows:
                if r['auth']=='NOT_CHECKED':r['code']='INTERRUPTED'
            saved['stage']='COMPLETE';atomic(private,saved)
    else:
        rows=[dict(cabinet=c,auth='NOT_CHECKED',code='INTERRUPTED',expires_at=None,expiry_source=None,http_status=None,checked_at=now.isoformat()) for c in CABINETS]
        saved={'rule':RULE,'day':day,'checked_at':now.isoformat(),'stage':'STARTED','items':rows}
        atomic(private,saved)
        try:
            credentials=load_credentials()
            if not isinstance(credentials,dict):raise ValueError('Credential object required')
        except Exception:
            credentials=None
            for r in rows:r['code']='CREDENTIAL_SOURCE_ERROR'
        if credentials is not None:
            # One bounded read-only recovery cycle. The existing 300s unit
            # deadline retains >45s for publication and the original sender.
            deadline=now+timedelta(seconds=240)
            due={i:now for i in range(len(CABINETS))}
            market_next={'wb':now,'ozon':now}
            attempts={i:0 for i in due}
            history={i:[] for i in due}
            saved['recovery_policy']='MSP_TOKEN_TECHNICAL_RECOVERY_V1_20261204'
            while due:
                def ready_at(i):return max(due[i],market_next['wb' if CABINETS[i].startswith('wb_') else 'ozon'])
                i=min(due,key=lambda j:(ready_at(j),attempts[j],j))
                target=ready_at(i)
                if max(clock(),target)+timedelta(seconds=16)>deadline:break
                delay=max(0,(target-clock()).total_seconds())
                if delay:sleep(delay)
                if clock()+timedelta(seconds=16)>deadline:break
                # Persist admission and exact counter before entering transport.
                c=CABINETS[i];market='wb' if c.startswith('wb_') else 'ozon'
                attempts[i]+=1
                history[i].append({'attempt':attempts[i],'started_at':clock().isoformat(),'state':'STARTED'})
                saved['in_flight_cabinet']=c
                rows[i]['attempt_count']=attempts[i];rows[i]['attempt_history']=list(history[i])
                atomic(private,saved)
                row=probe(c,credentials.get(c),clock(),send)
                history[i][-1].update(state='FINISHED',finished_at=clock().isoformat(),code=row['code'],http_status=row['http_status'])
                row.update(attempt_count=attempts[i],attempt_history=list(history[i]))
                rows[i]=row;saved.pop('in_flight_cabinet')
                market_next[market]=clock()+timedelta(seconds=1 if market=='wb' else 5)
                del due[i]
                if row['code'] in RETRYABLE:
                    pause=max(60 if row['code']=='HTTP_429' else 10*attempts[i],row.get('retry_after_seconds',0))
                    market_next[market]=max(market_next[market],clock()+timedelta(seconds=pause))
                    if attempts[i]<3:
                        due[i]=clock()+timedelta(seconds=pause)
                        row['next_check_at']=due[i].isoformat()
                atomic(private,saved)
            for i in due:
                rows[i].pop('next_check_at',None)
                rows[i]['recovery_exhausted']=True
                if rows[i]['auth']=='NOT_CHECKED':rows[i]['code']='BUDGET_EXHAUSTED'
            saved['finished_at']=clock().isoformat()
        saved['stage']='COMPLETE';atomic(private,saved)
    result={k:saved[k] for k in ('rule','day','checked_at','items')}
    atomic(public,result,0o644)
    return result

def fingerprint(doc):
    return hashlib.sha256(json.dumps(doc,sort_keys=True,ensure_ascii=False,allow_nan=False).encode()).hexdigest()

def deliver(root, doc, now, api):
    text=render(doc,now)
    path=root/(doc['day']+'.json')
    if path.exists():return json.loads(path.read_text())['status']
    entry={'day':doc['day'],'status':'SENDING','rule':RULE,'signature':fingerprint(doc),
           'text':text,'chat_id':CHAT,'thread_id':THREAD}
    atomic(path,entry)
    try:
        answer=api('sendMessage',dict(chat_id=CHAT,message_thread_id=THREAD,text=text,disable_web_page_preview=True,disable_notification=False))
        mid=answer.get('message_id')
        def matches(value):
            return (type(mid) is int and value.get('message_id')==mid and value.get('chat',{}).get('id')==CHAT
                    and value.get('message_thread_id')==THREAD and value.get('text')==text)
        if not matches(answer):raise ValueError('Delivery identity mismatch')
        entry.update(status='ACCEPTED',message_id=mid);atomic(path,entry)
        try:confirmed=matches(api('editMessageText',dict(chat_id=CHAT,message_id=mid,text=text)))
        except RuntimeError as exc:confirmed='message is not modified' in str(exc).lower()
        entry.update(status='SENT' if confirmed else 'UNCERTAIN',content_readback=confirmed)
    except Exception as exc:entry.update(status='UNCERTAIN',error_type=type(exc).__name__)
    atomic(path,entry)
    return entry['status']

def transport():
    cfg=trusted(CONFIG)
    if cfg['transport_path']!='/home/hermes/.local/share/msp/sig032-approval/flow.py':raise ValueError('Transport scope')
    path=Path(cfg['transport_path'])
    if hashlib.sha256(path.read_bytes()).hexdigest()!=cfg['transport_sha256']:raise ValueError('Transport drift')
    spec=importlib.util.spec_from_file_location('_token_check_telegram',path)
    if spec is None or spec.loader is None:raise ValueError('Transport unavailable')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module.api

def workload(state):
    with sqlite3.connect(STATE/'queue.sqlite3') as db:
        db.execute('CREATE TABLE IF NOT EXISTS work (id TEXT PRIMARY KEY, state TEXT NOT NULL)')
        db.execute('INSERT OR REPLACE INTO work VALUES (?,?)',('daily',state))
    os.chmod(STATE/'queue.sqlite3',0o644)

def main():
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=('collect','notify','verify','prepare','settle'));args=parser.parse_args()
    os.umask(0o077);now=datetime.now(MSK)
    if args.action=='settle':
        if os.geteuid()!=0:raise PermissionError('Root settlement required')
        workload('DONE');return
    if args.action=='prepare':
        if pwd.getpwuid(os.geteuid()).pw_name!='hermes':raise PermissionError('Hermes state required')
        USER_STATE.mkdir(mode=0o700,parents=True,exist_ok=True)
        info=USER_STATE.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.geteuid() or stat.S_IMODE(info.st_mode)!=0o700:raise ValueError('Unsafe notifier state')
        return
    if args.action=='collect':
        if os.geteuid()!=0:raise PermissionError('Root collector required')
        info=STATE.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022:raise ValueError('State trust')
        with (STATE/'collector.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            workload('COLLECTING')
            collect(STATE,lambda:trusted(CREDENTIALS,private=True),now,request)
            workload('READY_FOR_DELIVERY')
    else:
        if pwd.getpwuid(os.geteuid()).pw_name!='hermes':raise PermissionError('Hermes notifier required')
        doc=trusted(STATE/'public'/(now.date().isoformat()+'.json'))
        USER_STATE.mkdir(mode=0o700,parents=True,exist_ok=True)
        with (USER_STATE/'worker.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            if args.action=='verify':
                entry=json.loads((USER_STATE/(doc['day']+'.json')).read_text())
                if (entry['status']!='SENT' or not entry['content_readback'] or entry['signature']!=fingerprint(doc)
                        or entry['chat_id']!=CHAT or entry['thread_id']!=THREAD):raise ValueError('Delivery not verified')
                print(json.dumps({'verified':True,'message_id':entry['message_id'],'day':doc['day']}))
            else:
                result=deliver(USER_STATE,doc,now,transport())
                if result!='SENT':raise ValueError('Delivery incomplete; never replay automatically')

if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(json.dumps({'status':'BLOCKED','error_type':type(exc).__name__}));sys.exit(1)

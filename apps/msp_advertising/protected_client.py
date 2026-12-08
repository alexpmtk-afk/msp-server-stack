"""Unprivileged WB reader client. No credentials, URLs, sudo or vendor HTTP."""
import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import struct
from zoneinfo import ZoneInfo

SOCKET='/run/msp-wb-advertising-reader.sock'
MAX_WIRE=2*1024*1024

def validate_reply(value,request,release):
    if not isinstance(value,dict) or value.get('protocol')!=1 or value.get('release')!=release or value.get('source')!='WB_DIRECT' or value.get('source_verified_live') is not True or value.get('mutations')!=0:raise ValueError('Reader identity or protocol mismatch')
    if request['op']!='health' and value.get('scope')!=request:raise ValueError('Reader scope mismatch')
    return value

class Client:
    def __init__(self,release,timeout=200):
        if not isinstance(release,str) or not release:raise ValueError('Pinned reader release required')
        self.release=release;self.timeout=timeout
    def exchange(self,request):
        info=Path(SOCKET).lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid!=1001 or info.st_gid!=1001 or stat.S_IMODE(info.st_mode)!=0o600:raise PermissionError('Reader socket identity mismatch')
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as conn:
            conn.settimeout(self.timeout);conn.connect(SOCKET)
            if struct.unpack('3i',conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))[1]!=0:raise PermissionError('Reader must be root')
            raw=json.dumps(request,allow_nan=False).encode()
            if len(raw)>8192:raise ValueError('Request limit')
            conn.sendall(raw+b'\n');data=b''
            while b'\n' not in data:
                chunk=conn.recv(min(65536,MAX_WIRE+1-len(data)))
                if not chunk:raise ValueError('Truncated response')
                data+=chunk
                if len(data)>MAX_WIRE:raise ValueError('Response limit')
        return validate_reply(json.loads(data),request,self.release)
    def health(self):return self.exchange({'op':'health'})
    def read(self,cabinet,campaign_id,start,end,day,*,probe=False):
        return self.exchange(dict(op='probe' if probe else 'diagnose',cabinet=cabinet,campaign_id=campaign_id,start=start,end=end,day=day))

def installation():
    path=Path('/var/lib/msp-wb-advertising-reader-public/installation.json')
    if not path.exists():return None
    for parent in path.parents:
        info=parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022:raise PermissionError('Untrusted readiness parent')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_nlink!=1 or info.st_mode&0o022 or info.st_size>65536:raise PermissionError('Untrusted readiness receipt')
        raw=os.read(fd,65537)
        if len(raw)!=info.st_size:raise ValueError('Readiness receipt changed')
        return json.loads(raw)
    finally:os.close(fd)

def configured(root):
    path=root/'integration.json'
    if not path.exists():return None
    config=json.loads(path.read_text())
    if config.get('enabled') is not True:return None
    if config.get('protocol')!=1 or config.get('mutations_allowed') is not False:raise ValueError('Reader policy mismatch')
    ready=installation()
    if ready is None:return None
    if ready.get('status')!='PROTECTED_READER_READY' or ready.get('release')!=config['reader_release']:raise PermissionError('Protected runtime acceptance required')
    return Client(config['reader_release'])

def enrich(report,client,*,clock=None):
    """Only selected, scoped diagnostic intentions; never an action authority."""
    clock=clock or (lambda:datetime.now(ZoneInfo('Europe/Moscow')))
    aliases={'LM':'wb_laser_master','НМБ':'wb_novokshenov','UW':'wb_dmitrieva'}
    for row in report.get('selected',[]):
        intent=row.get('diagnostic_request')
        if not intent:continue
        if client is None:
            intent['state']='WAITING_ROOT_READER';row['deep_note']='Диагностика WB ожидает установки защищённого читателя; прямые данные не подтверждены.';continue
        try:
            if intent.get('mutations_allowed') is not False or intent.get('automatic_model_calls') is not False or intent.get('cabinet')!=aliases.get(row['cabinet']) or type(intent.get('campaign_id')) is not int or intent['campaign_id']!=row['campaign_id']:raise ValueError('Diagnostic identity denied')
            value=client.read(intent['cabinet'],intent['campaign_id'],intent['start'],intent['end'],report['day'])
            expected=dict(op='diagnose',day=report['day'],cabinet=intent['cabinet'],campaign_id=intent['campaign_id'],start=intent['start'],end=intent['end'])
            if value.get('scope')!=expected or value.get('source')!='WB_DIRECT' or value.get('source_verified_live') is not True or value.get('mutations')!=0:raise ValueError('Unverified diagnostic response')
            row['deep_diagnostics']=value;intent['state']=value['status']
            if value['status'] not in ('COMPLETE','PARTIAL'):
                row['deep_note']='Диагностика WB не подтверждена; причина сохранена, автоматического повтора нет.';continue
            observed=datetime.fromisoformat(value['observed_at']);now=clock()
            if observed.tzinfo is None or not -30<=(now-observed).total_seconds()<=1800:
                intent['state']='STALE';row['deep_note']='Диагностика WB: сохранённый ответ устарел; свежая оценка не подтверждена.';continue
            analysis=value['analysis'];members=analysis['campaign_skus']
            known={str(row.get('sku')),*(str(n) for n in row.get('imported_skus',[]))}
            if str(row.get('sku')) not in {str(n) for n in members} or not {str(n) for n in members}.issubset(known):
                intent['state']='MAPPING_HOLD';row['deep_note']='Состав WB отличается от табличного представителя; требуется сверка товара и жалоб.';continue
            if analysis.get('campaign_status')!=9:
                intent['state']='STATUS_CONFLICT';row['deep_note']='Прямой WB не подтвердил активный статус; оценка как действующей РК не подтверждена.';continue
            stats=analysis['statistics']
            if stats['status']=='NO_DATA':
                row['deep_note']='WB не вернул полную статистику; это не подтверждение нулевых расходов.';continue
            units=sum(group['shks'] for group in stats['conversion_types'].values())
            start=datetime.fromisoformat(intent['start']).strftime('%d.%m');end=datetime.fromisoformat(intent['end']).strftime('%d.%m')
            qualifier=' (частичные данные)' if value['status']=='PARTIAL' else ''
            stamp=observed.astimezone(ZoneInfo('Europe/Moscow')).strftime('%d.%m %H:%M МСК')
            note=f"WB {start}–{end}{qualifier}: расход {stats['spend']} {stats['currency']}; атрибуцировано {units} шт. на {stats['attributed_order_sum']} {stats['currency']}."
            ratio=stats.get('raw_attributed_drr_percent')
            if ratio is not None:note+=f' ДРР {ratio}% от полной суммы, без 0,7.'
            note+=' Чтение '+stamp+'.'
            findings=analysis.get('cluster_findings',[])
            if findings:
                first=findings[0];term=' '.join(str(first['cluster']).split())[:65]
                note+=f"\nКластер «{term}»: {first['spend']} {stats['currency']}, {first['clicks']} кликов без записанных заказов; причина не доказана."
            row['deep_note']=note
        except Exception as error:
            intent['state']='UNAVAILABLE';row['deep_diagnostics']={'status':'UNAVAILABLE','error_type':type(error).__name__}
            row['deep_note']='Диагностика WB не подтверждена: защищённое чтение недоступно; выводов по отсутствующим данным нет.'
    return report

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=('health','read','probe'))
    parser.add_argument('--release',required=True)
    parser.add_argument('--cabinet');parser.add_argument('--campaign-id',type=int)
    parser.add_argument('--from',dest='start');parser.add_argument('--to',dest='end')
    parser.add_argument('--day',default=datetime.now(ZoneInfo('Europe/Moscow')).date().isoformat())
    args=parser.parse_args(argv);client=Client(args.release)
    try:
        value=client.health() if args.mode=='health' else client.read(args.cabinet,args.campaign_id,args.start,args.end,args.day,probe=args.mode=='probe')
        print(json.dumps(value,ensure_ascii=False,allow_nan=False))
        return 0 if value.get('status') in ('READY','COMPLETE','PARTIAL') else 2
    except Exception as error:
        print(json.dumps(dict(status='UNAVAILABLE',error_type=type(error).__name__,automatic_retry=False)));return 2

if __name__=='__main__':raise SystemExit(main())

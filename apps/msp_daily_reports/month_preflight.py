"""09:20 deterministic preflight, also called by the existing 09:25 sender."""
import argparse,importlib,json,os,sys,time
from datetime import datetime,timedelta
from pathlib import Path
try:
    from .month_guard import MonthGuard,MSK
    from .month_transport import GoogleClient
except ImportError:
    from month_guard import MonthGuard,MSK
    from month_transport import GoogleClient


def notify(text):
    runner=importlib.import_module('runner')
    message=runner.telegram_send_text(text)
    if (message.get('chat',{}).get('id')!=runner.CHAT or message.get('message_thread_id')!=runner.THREAD
        or message.get('text')!=text or message.get('photo') or message.get('reply_markup')
        or not isinstance(message.get('message_id'),int)):
        raise ValueError('Month notification not confirmed')
    return message


def check(root,instant,payload=None,*,max_wait=80):
    daily=importlib.import_module('daily')
    approved=importlib.import_module('report_compare').BOOK
    if daily.SHEET_ID!=approved:raise ValueError('Configured workbook identity mismatch')
    started=time.monotonic()
    engine=MonthGuard(root,GoogleClient(daily.SHEET_ID),notify)
    while True:
        current=instant+timedelta(seconds=time.monotonic()-started)
        result=engine.step(current,payload=payload,allow_write=payload is None)
        if result['status'] not in ('WAITING_RECALC','WAITING_STABILITY','WAITING_SOURCE_DATE','WAITING_FORMULAS'):
            return result
        if time.monotonic()-started+5>max_wait:return result
        time.sleep(5)


def main():
    os.umask(0o077)
    root=Path(__file__).resolve().parent
    if str(root) not in sys.path:sys.path.insert(0,str(root))
    parser=argparse.ArgumentParser();parser.add_argument('--root',type=Path,default=root)
    args=parser.parse_args()
    now=datetime.now(MSK)
    if (now.hour,now.minute)<(9,20):print(json.dumps({'status':'not_due'}));return
    result=check(args.root,now)
    print(json.dumps(result,ensure_ascii=False))

if __name__=='__main__':main()

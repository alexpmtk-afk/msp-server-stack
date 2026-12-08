"""Fresh manual financial readiness; no Sheets writes, DB changes or Telegram sends."""
import argparse
from datetime import date,datetime,timedelta,timezone
from pathlib import Path
import importlib,json,uuid
try:
    from . import cost_guard,cost_returns
    from .month_guard import atomic,month,MSK
except ImportError:
    import cost_guard,cost_returns
    from month_guard import atomic,month,MSK


def assess(client,report_date,audit_root):
    day=date.fromisoformat(report_date)
    result={'status':'UNKNOWN','report_date':report_date,'report_sent':False,
            'invalid_cells':[],'audit_paths':[],'checks':[]}
    reference=None
    for stage in ('before_plan','after_plan','before_generation'):
        record={'report_date':report_date,'source_id':client.book,'stage':stage,
                'checked_at':datetime.now(timezone.utc).isoformat(),'status':'UNKNOWN'}
        path=Path(audit_root)/(uuid.uuid4().hex+'.json')
        proof={}
        try:
            captured=client.capture()
            if month(captured['selector']['serial'])!=day.replace(day=1):
                raise ValueError('PERIOD_CONFLICT')
            if datetime.strptime(captured['plan_cells']['B1'],'%d.%m.%Y').date()!=day:
                raise ValueError('SOURCE_DATE_MISMATCH')
            data=captured['summary']
            record['costs']={c:data[6][i] if len(data)>6 and len(data[6])>i else None for i,c in enumerate(cost_guard.CELLS,1)}
            proof=cost_returns.collect(data,report_date,client.book,client=client)
            record['negative_cost_evidence']=proof
            invalid=cost_guard.invalid_cost_cells(data,negative_evidence=proof,report_date=report_date,source_id=client.book)
            fingerprint={'costs':{k:cost_returns.norm(v).replace(',','.') for k,v in record['costs'].items()},
                         'raw':{k:str(cost_returns.number(v['raw'])) for k,v in proof.get('cells',{}).items()},
                         'selector':captured['selector'],'plan_cells':captured['plan_cells']}
            status='NOT_READY' if invalid else 'CHANGING' if reference is not None and reference!=fingerprint else 'READY'
            record.update(status=status,invalid_cells=invalid)
            reference=fingerprint if reference is None else reference
        except Exception as exc:
            record.update(status='UNKNOWN',error_class=type(exc).__name__)
        # Failure to persist a stage never permits a READY answer.
        atomic(path,record)
        result['audit_paths'].append(str(path))
        result['checks'].append({'stage':stage,'status':record['status'],'checked_at':record['checked_at']})
        result['costs']=record.get('costs',{})
        result['invalid_cells']=record.get('invalid_cells',[])
        if record['status']!='READY':
            result['status']=record['status'];return result
        result['verified_negative_costs']={cell:{'cabinet':v['header'],'displayed':v['displayed'],'raw':v['raw']} for cell,v in proof.get('cells',{}).items() if cost_returns.number(v['raw'])<0}
    result['status']='READY_FOR_REPORT_GENERATION'
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report-date',required=True)
    args=parser.parse_args()
    day=date.fromisoformat(args.report_date)
    if day>=datetime.now(MSK).date():raise ValueError('Only completed report dates')
    daily=importlib.import_module('daily');report_compare=importlib.import_module('report_compare')
    if daily.SHEET_ID!=report_compare.BOOK:raise ValueError('Configured workbook identity mismatch')
    try:from .month_transport import GoogleClient
    except ImportError:from month_transport import GoogleClient
    root=Path(__file__).resolve().parent
    result=assess(GoogleClient(daily.SHEET_ID),args.report_date,root/'preflight/manual-readiness'/args.report_date)
    print(json.dumps(result,ensure_ascii=False))
    return 0 if result['status']=='READY_FOR_REPORT_GENERATION' else 2


if __name__=='__main__':raise SystemExit(main())

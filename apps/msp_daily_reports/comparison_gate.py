"""Mandatory completeness gate; verified discrepancies remain informational.

Owner decision 2026-12-04 supersedes allowing UNKNOWN cabinet totals to send.
"""
from datetime import date
from decimal import Decimal,InvalidOperation
import json
from pathlib import Path

REQUIRED={'wb_dmitrieva','wb_novokshenov','ozon_dmitrieva','ozon_novokshenov','wb_laser_master','ozon_laser_master'}

def known(value):
    if value is None or isinstance(value,bool):return False
    try:return Decimal(str(value)).is_finite()
    except (InvalidOperation,ValueError,TypeError):return False

def assess(comparison,report_day):
    reasons=[]
    try:
        day=date.fromisoformat(report_day)
        if not isinstance(comparison,dict):raise ValueError()
        report=comparison.get('report',{})
        if any(comparison.get(k) for k in ('source_error','fallback_code','audit_persist_error')):reasons.append('COMPARISON_SOURCE_OR_AUDIT_FAILED')
        if report.get('schema')!=1 or report.get('report_date')!=report_day or report.get('period_to')!=report_day or report.get('period_from')!=day.replace(day=1).isoformat():reasons.append('COMPARISON_IDENTITY_MISMATCH')
        if report.get('reasons'):reasons.append('COMPARISON_GLOBAL_ERRORS')
        totals=report.get('totals',[])
        if len(totals)!=2 or {r['key'] for r in totals}!={'ultra','laser'}:reasons.append('REQUIRED_TOTALS_MISSING_OR_DUPLICATED')
        for row in totals:
            if row.get('status') not in ('OK','WARNING') or not known(row.get('api')) or not known(row.get('google')) or row.get('reasons'):reasons.append('TOTAL_NOT_VERIFIED_'+str(row.get('key')))
        rows=report.get('rows',[])
        if len(rows)!=6 or {r['key'] for r in rows}!=REQUIRED:reasons.append('REQUIRED_CABINETS_MISSING_OR_DUPLICATED')
        for row in rows:
            if not known(row.get('api')) or any(str(r).startswith('api_') for r in row.get('reasons',[])):reasons.append('CABINET_NOT_VERIFIED_'+str(row.get('key')))
    except (ValueError,TypeError,KeyError,AttributeError):reasons.append('COMPARISON_INVALID')
    return {'policy':'MSP_COMPLETE_COMPARISON_REQUIRED_V1_20261204','ready':not reasons,'status':'READY' if not reasons else 'WAITING_COMPARISON','report_date':report_day,'reasons':list(dict.fromkeys(reasons))}

def saved_ready(root,report_day,snapshot_id):
    try:
        value=json.loads((Path(root)/'preflight'/'comparison-ready'/(report_day+'.json')).read_text())
        return value.get('ready') is True and value.get('status')=='READY' and value.get('policy')=='MSP_COMPLETE_COMPARISON_REQUIRED_V1_20261204' and value.get('report_date')==report_day and value.get('snapshot_id')==snapshot_id and not value.get('reasons')
    except (OSError,ValueError,TypeError):return False

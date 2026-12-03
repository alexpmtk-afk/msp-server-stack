"""Locale-independent period parsing; never infer a missing year."""
from datetime import date,datetime,timedelta
import math,re,unicodedata

EPOCH=date(1899,12,30)
NAMES=(
 'январь января янв january jan','февраль февраля фев февр february feb',
 'март марта мар march mar','апрель апреля апр april apr','май мая may',
 'июнь июня июн june jun','июль июля июл july jul','август августа авг august aug',
 'сентябрь сентября сен сент september sep sept','октябрь октября окт october oct',
 'ноябрь ноября ноя нояб november nov','декабрь декабря дек december dec')
MONTHS={name:i for i,names in enumerate(NAMES,1) for name in names.split()}


def cell_month(cell,*,locale=None):
    effective=cell.get('effectiveValue',{})
    kinds=[k for k in ('numberValue','stringValue') if k in effective]
    if len(kinds)!=1:raise ValueError('K1_MISSING_EFFECTIVE_VALUE')
    return month(effective[kinds[0]],locale=locale)


def month(value,*,locale=None):
    if isinstance(value,datetime):value=value.date()
    if isinstance(value,date):return value.replace(day=1)
    if isinstance(value,bool):raise ValueError('K1_INVALID_VALUE')
    if isinstance(value,(int,float)):
        if not math.isfinite(value) or value!=int(value) or not 1<=value<=100000:
            raise ValueError('K1_INVALID_DATE_SERIAL')
        return (EPOCH+timedelta(days=int(value))).replace(day=1)
    if not isinstance(value,str):raise ValueError('K1_MISSING_PERIOD')
    text=unicodedata.normalize('NFKC',value).casefold().strip()
    text=re.sub(r'\s+',' ',text)
    text=re.sub(r'\s*(?:года|год|г\.)$','',text).strip()
    def result(year,number,day:int|str=1):return date(int(year),int(number),int(day)).replace(day=1)
    match=re.fullmatch(r'(\d{4})[-/.](\d{1,2})(?:[-/.](\d{1,2}))?',text)
    if match:return result(match[1],match[2],match[3] or 1)
    match=re.fullmatch(r'(\d{1,2})[./\- ](\d{4})',text)
    if match:return result(match[2],match[1])
    match=re.fullmatch(r'(\d{1,2})([./-])(\d{1,2})\2(\d{4})',text)
    if match:
        a,b,year=int(match[1]),int(match[3]),int(match[4])
        region=(locale or '').replace('-','_').casefold()
        if region in ('en_us','en_ph'):return result(year,a,b)
        if region or match[2]=='.':return result(year,b,a)
        choices=set()
        for number,day in ((a,b),(b,a)):
            try:choices.add(result(year,number,day))
            except ValueError:pass
        if len(choices)==1:return choices.pop()
        raise ValueError('K1_AMBIGUOUS_DATE')
    match=re.fullmatch(r'(?:(\d{1,2})[ .-]+)?([a-zа-яё]+)\.?[ ,./-]*(\d{2}|\d{4})',text)
    if match and match[2] in MONTHS:
        year=int(match[3]);year=year+2000 if len(match[3])==2 else year
        return result(year,MONTHS[match[2]],match[1] or 1)
    match=re.fullmatch(r'(\d{4})[ ./-]*([a-zа-яё]+)\.?',text)
    if match and match[2] in MONTHS:return result(match[1],MONTHS[match[2]])
    match=re.fullmatch(r'([a-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})',text)
    if match and match[1] in MONTHS:return result(match[3],MONTHS[match[1]],match[2])
    raise ValueError('K1_UNRECOGNIZED_PERIOD')

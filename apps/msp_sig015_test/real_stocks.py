"""Read-only fixed real-stock override table; never creates Google write tokens."""
import urllib.parse
from decimal import Decimal,InvalidOperation
from datetime import datetime,timezone
try:
    from .google_journal import ServiceAccountSheets
except ImportError:
    from google_journal import ServiceAccountSheets
BOOK='1WBgD78HTKO3ClOOhrRNnODa2Yis7n4WhHpLKTm0I2WI'
TITLE='Реальные остатки'
GID=2130057563
LINK='https://docs.google.com/spreadsheets/d/'+BOOK+'/edit#gid='+str(GID)

def allows_distribution(item,override):
    """Accept a scoped skip, never a failed or foreign-company table check."""
    if override.get('state') in ('not_found','positive'):return True
    return (override.get('state')=='not_applicable' and item.get('store')=='laser'
        and override.get('book')==BOOK and override.get('sheet_id')==GID
        and override.get('title')==TITLE)

def column_name(index):
    name=''
    while index>=0:
        index,rem=divmod(index,26);name=chr(65+rem)+name;index-=1
    return name

class RealStocksReader:
    def __init__(self,transport=None):self.transport=transport or ServiceAccountSheets()
    def lookup(self,item,evidence):
        result=dict(state='unknown',book=BOOK,sheet_id=GID,title=TITLE,url=LINK,checked_at=datetime.now(timezone.utc).isoformat(),can_edit=False,write_attempted=False,
            cell_edit_history=dict(state='unavailable',reason='Current readonly transport returns cell values, not cell edit history; do not infer author from file metadata'))
        # The named sheet is the Ultra/Novok company override, not Laser's tab.
        if item['store'] not in ('ultra','novok'):return dict(result,state='not_applicable')
        article=evidence.get('catalog',{}).get('internal_article')
        if not article:return dict(result,reason='Exact internal article unavailable')
        base='https://sheets.googleapis.com/v4/spreadsheets/'+BOOK
        try:
            metadata=self.transport._http(base+'?'+urllib.parse.urlencode(dict(fields='sheets(properties(sheetId,title))')),headers=self.transport._headers())
            if len([s for s in metadata['sheets'] if s['properties']['sheetId']==GID and s['properties']['title']==TITLE])!=1:
                return dict(result,reason='Sheet identity mismatch')
            # Read the whole named tab: article/quantity may move beyond A:E.
            area="'Реальные остатки'"
            data=self.transport._http(base+'/values/'+urllib.parse.quote(area,safe='')+'?valueRenderOption=UNFORMATTED_VALUE',headers=self.transport._headers())
            rows=data.get('values',[])
            headers=[]
            for n,row in enumerate(rows,1):
                names=[str(v).strip().casefold() for v in row]
                if 'артикул' in names and 'количество' in names:
                    if names.count('артикул')!=1 or names.count('количество')!=1:
                        return dict(result,reason='Duplicate required override header')
                    headers.append((n,names))
            if len(headers)!=1:return dict(result,reason='Missing or ambiguous override header row')
            header_row,names=headers[0];article_col=names.index('артикул');quantity_col=names.index('количество')
            matches=[(n,r) for n,r in enumerate(rows,1) if n>header_row and len(r)>article_col and isinstance(r[article_col],str) and r[article_col].strip().casefold()==article.casefold()]
            if not matches:return dict(result,state='not_found',article=article)
            if len(matches)!=1:return dict(result,state='ambiguous',article=article,matched_rows=[n for n,r in matches])
            n,row=matches[0];value=row[quantity_col] if len(row)>quantity_col else None
            location=dict(header_row=header_row,quantity_header='Количество',article_header='Артикул',
                quantity_column=quantity_col+1,article_column=article_col+1,
                cell=column_name(quantity_col)+str(n),article_cell=column_name(article_col)+str(n))
            if value is None or value=='':return dict(result,state='unknown',article=article,row=n,reason='Override quantity absent',raw_row=row)
            try:q=Decimal(str(value).replace(',','.').strip())
            except InvalidOperation:return dict(result,state='unknown',article=article,row=n,reason='Override quantity nonnumeric',raw_row=row)
            if not q.is_finite() or q<0:return dict(result,state='unknown',article=article,row=n,reason='Override quantity invalid',raw_row=row)
            comment_headers=('комментарий','комментарий (когда и почему выставлен такой остаток)')
            comment_cols=[i for i,name in enumerate(names) if name in comment_headers]
            comment_col=comment_cols[0] if len(comment_cols)==1 else None
            comment=row[comment_col] if comment_col is not None and len(row)>comment_col else ''
            return dict(result,state='zero' if q==0 else 'positive',article=article,row=n,quantity=float(q),raw_row=row,comment=comment,**location)
        except Exception as exc:return dict(result,reason='Readonly table access unavailable: '+type(exc).__name__)

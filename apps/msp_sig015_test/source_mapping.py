"""Read-only identity fallback to the FULL master, not filtered stock problems.

Only fixed book/title, named unique headers and literal SKU/cabinet matching.
The observed filtered source is never overwritten or turned into a fake row.
"""
import urllib.parse
from datetime import datetime,timezone
try:
    from .google_journal import ServiceAccountSheets
    from .real_stocks import column_name
except ImportError:
    from google_journal import ServiceAccountSheets
    from real_stocks import column_name
BOOK='102UCSV0KZ4zlA-D1siATWfnL_Jgf4XFMV1rO9ChqFGQ'
TITLE='импорт цен'
RULE='SIG015_SIGNAL_ITEM_REQUIRED_V1_20261127'

class MasterMappingReader:
    def __init__(self,*,transport=None,read=None,clock=None):
        self.transport=transport or ServiceAccountSheets()
        self.read=read or self._read
        self.clock=clock or (lambda:datetime.now(timezone.utc).isoformat())
    def _read(self,area):
        # No user-supplied URL, write token, arbitrary tab or whole wide table.
        if not area.startswith("'импорт цен'!"):raise ValueError('Read outside fixed master sheet')
        base='https://sheets.googleapis.com/v4/spreadsheets/'+BOOK
        return self.transport._http(base+'/values/'+urllib.parse.quote(area,safe='')+'?valueRenderOption=FORMATTED_VALUE',headers=self.transport._headers()).get('values',[])
    def lookup(self,item):
        identity=[item['marketplace'],item['store'],item['sku']]
        result=dict(rule=RULE,book=BOOK,title=TITLE,identity=identity,state='unknown',observed_at=self.clock(),read_only=True)
        try:
            heads=self.read("'импорт цен'!1:1")
            if len(heads)!=1:raise ValueError('Missing master header row')
            names=[str(v).strip().casefold() for v in heads[0]]
            required=('market_article','мп','магазин','артикул_наш_▼')
            columns={}
            for name in required:
                indices=[n for n,v in enumerate(names) if v==name]
                if len(indices)!=1:raise ValueError('Missing or duplicate master header: '+name)
                columns[name]=indices[0]
            namecol=[n for n,v in enumerate(names) if v=='наименование 1с']
            if len(namecol)>1:raise ValueError('Duplicate master product name header')
            column=column_name(columns['market_article'])
            keys=self.read("'импорт цен'!"+column+':'+column)
            # Rendered decimal identifier or actual integer only; never strip
            # suffixes/zeros/apostrophes, repair digits or accept scientific notation.
            candidates=[n for n,row in enumerate(keys,1) if n>1 and row and type(row[0]) in (str,int) and str(row[0])==item['sku']]
            matches=[]
            for n in candidates:
                data=self.read("'импорт цен'!A"+str(n)+':'+column_name(len(names)-1)+str(n))
                if len(data)!=1:raise ValueError('Master row changed while reading')
                row=data[0]
                def value(key):
                    i=columns[key];return row[i] if i<len(row) else None
                if str(value('market_article'))!=item['sku']:raise ValueError('Master SKU changed while reading')
                if value('мп')!=item['marketplace'] or value('магазин')!=item['store']:continue
                article=value('артикул_наш_▼')
                if not isinstance(article,str) or not article:raise ValueError('Master internal article missing')
                pname=row[namecol[0]] if namecol and namecol[0]<len(row) else ''
                matches.append(dict(row=n,raw_row=row,internal_article=article,product_name=pname,columns={k:column_name(v) for k,v in columns.items()}))
            if len(matches)!=1:return dict(result,state='ambiguous' if matches else 'not_found',reason='Master exact-match count: '+str(len(matches)),matched_rows=[r['row'] for r in matches])
            return dict(result,state='matched',**matches[0])
        except Exception as exc:
            # Preserve safe local structure errors, never credential-bearing HTTP details.
            return dict(result,reason=str(exc) if isinstance(exc,ValueError) else 'Master readonly read failed: '+type(exc).__name__)

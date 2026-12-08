"""Read-only, fail-closed proof of return-driven negative report COGS.

The observed chain is pinned by formula shape, not private workbook IDs.
Signed monthly quantities are net sales/returns, not gross sales statistics.
"""
from datetime import date,datetime,timedelta,timezone
from decimal import Decimal,InvalidOperation
import hashlib,importlib,json,re
try:from .period_value import cell_month
except ImportError:from period_value import cell_month

RULE='MSP_VERIFIED_RETURN_COGS_V1_20261202'
EPS=Decimal('0.000001')
TOTAL_PARTS=('C7','D7','F7','G7','H7','J7')
SOURCE_MAP={
 'C7':('WB Дмитриева','wb','ultra','себестоимось','Себестоимость'),
 'D7':('WB Новокшенов','wb','novok','себестоимось','Себестоимость'),
 'E7':('WB Лазер','wb','laser','себестоимось','Себестоимость'),
 'F7':('нов 1','wb','laser','cc новая','Себестоимость 2'),
 'G7':('OZ Дмитриева','oz','ultra','себестоимось','Себестоимость'),
 'H7':('OZ Новокшенов','oz','novok','себестоимось','Себестоимость'),
 'I7':('OZ Лазер','oz','laser','себестоимось','Себестоимость'),
 'J7':('нов 2','oz','laser','cc новая','Себестоимость 2')}
TOP_HASH={'Себестоимость':'2fb5eeacda3b17328e51193fa654cd075bb07bb451c20a44e094b2cfa1c3f55e','Себестоимость 2':'c20e8459e8093e82ec2e942913a922caa9d0a18b0aff9709666f2144b980f27b'}
MID_HASH={'себестоимось':'744cdbb528e8dc4eda63af2dcc294bf32f3c96739a7e2865cb70f1bbb2cbdcbb','cc новая':'9ab2b7a39a360c9014cfde4368fbe1abb28b681ff0b1684fb230511cf56f5a81'}
CALC='расчет литража и себестоимости 4'
ECON='сводная экономика'
UPSTREAM='продажи мп (количество, себест, литраж)'

def number(value):
 if value is None or isinstance(value,bool):raise ValueError('Missing numeric value')
 try:result=Decimal(''.join(str(value).split()).replace(',','.'))
 except InvalidOperation:raise ValueError('Non-numeric value') from None
 if not result.is_finite():raise ValueError('Non-finite value')
 return result

def norm(value):return ''.join(str(value).split()).casefold()
def digest(value):return hashlib.sha256(value.encode()).hexdigest()
def close(a,b):return abs(number(a)-number(b))<=EPS

def formula_hash(formula,kind):
 text=norm(formula)
 if kind=='top':
  text=re.sub(r'маркетплейс;"(?:wb|oz)"','маркетплейс;"market"',text)
  text=re.sub(r'магазин;"(?:ultra|novok|laser)"','магазин;"shop"',text)
 else:
  text=re.sub(r'\$c\d+','$crow',text);text=re.sub(r'\$d\d+','$drow',text)
  text=re.sub(r'[a-z]+\$1','monthcol$1',text)
 return digest(text)

def column(header,name):
 indexes=[i for i,v in enumerate(header) if norm(v)==norm(name)]
 if len(indexes)!=1:raise ValueError('Missing or duplicate header')
 return indexes[0]

def month_column(header,day):
 aliases=(('янв','января'),('фев','февр','февраля'),('мар','марта'),('апр','апреля'),('май','мая'),('июн','июня'),('июл','июля'),('авг','августа'),('сен','сент','сентября'),('окт','октября'),('ноя','нояб','ноября'),('дек','декабря'))
 allowed={norm('Продажи '+m+day.strftime('%y')).replace('.','') for m in aliases[day.month-1]}
 indexes=[i for i,v in enumerate(header) if norm(v).replace('.','') in allowed]
 if len(indexes)!=1:raise ValueError('Missing or duplicate month')
 return indexes[0]

def contributions(rows):
 if not rows:raise ValueError('No contributing scope')
 positive=Decimal(0);negative=Decimal(0);seen=set()
 for row in rows:
  key=str(row['sku']);q=number(row['quantity'])
  if not key.isdigit() or key in seen or q!=q.to_integral_value():raise ValueError('Bad or duplicate SKU/quantity')
  seen.add(key)
  if not q:continue
  cost=number(row['unit_cost'])
  if cost<=0:raise ValueError('Missing or nonpositive unit cost')
  amount=q*cost
  if amount>0:positive+=amount
  else:negative+=amount
 return positive,negative

def valid_negative(evidence,cell,value,header,report_date,source_id):
 try:
  if not source_id or not report_date or evidence.get('rule')!=RULE or evidence.get('source_id')!=source_id or evidence.get('report_date')!=report_date:return False
  entry=evidence['cells'][cell]
  if entry['header']!=header or entry['period_month']!=report_date[:7] or entry['chain_verified'] is not True or number(entry['displayed'])!=number(value):return False
  if number(entry['raw'])>=0:return False
  if cell=='B7':
   if set(entry['components'])!=set(TOTAL_PARTS):return False
   total=Decimal(0)
   for child in TOTAL_PARTS:
    record=evidence['cells'][child]
    if not valid_component(record,child,report_date):return False
    if not close(record['raw'],entry['components'][child]):return False
    total+=number(record['raw'])
   return close(total,entry['raw'])
  return valid_component(entry,cell,report_date,require_negative=True)
 except (KeyError,ValueError,TypeError,InvalidOperation):return False

def valid_component(entry,cell,report_date,require_negative=False):
 header,market,shop,basis,_=SOURCE_MAP[cell]
 if (entry['header'],entry['market'],entry['shop'],entry['basis'])!=(header,market,shop,basis):return False
 if entry['period_month']!=report_date[:7] or entry['chain_verified'] is not True:return False
 positive,negative=contributions(entry['rows']);net=positive+negative
 return close(net,entry['raw']) and (not require_negative or (negative<0 and net<0))

def values(client,ranges,mode='UNFORMATTED_VALUE'):
 data=client.get('/values:batchGet',{'ranges':ranges,'valueRenderOption':mode,'dateTimeRenderOption':'SERIAL_NUMBER'})
 if len(data.get('valueRanges',[]))!=len(ranges):raise ValueError('Incomplete batch')
 return [v.get('values',[]) for v in data['valueRanges']]

def area(sheet,region):return "'"+sheet.replace("'","''")+"'!"+region

def a1_column(index):
 if isinstance(index,bool) or not isinstance(index,int) or index<0:raise ValueError('Invalid column index')
 value=index+1;result=''
 while value:
  value,remainder=divmod(value-1,26);result=chr(65+remainder)+result
 return result

def collect(rows,report_date,source_id,client=None):
 """Fresh proof for this stage; never accepts a cached/manual exception file."""
 day=date.fromisoformat(report_date)
 if client is None:
  report_compare=importlib.import_module('report_compare')
  if source_id!=report_compare.BOOK:raise ValueError('Wrong source identity')
  try:from .month_transport import GoogleClient
  except ImportError:from month_transport import GoogleClient
  client=GoogleClient(source_id)
 if client.book!=source_id:raise ValueError('Wrong reader identity')
 wanted=[]
 for index in range(1,10):
  try:
   if number(rows[6][index])<0:wanted.append(chr(65+index)+'7')
  except (ValueError,IndexError):pass
 if not wanted:return {}
 leaves=set(wanted)-{'B7'}
 if 'B7' in wanted:leaves.update(TOTAL_PARTS)
 main=client.get(params={'ranges':area('сводная общая','A1:K8'),'includeGridData':'true','fields':'properties(locale),sheets(properties(sheetId,title),data(rowData(values(userEnteredValue,effectiveValue,formattedValue))))'})
 tabs=main['sheets']
 if len(tabs)!=1 or tabs[0]['properties']!={'sheetId':0,'title':'сводная общая'}:raise ValueError('Wrong summary tab')
 grid=tabs[0]['data'][0]['rowData'];cells=grid[6]['values']
 if cell_month(grid[0]['values'][10],locale=main.get('properties',{}).get('locale'))!=day.replace(day=1):raise ValueError('Wrong K1 month')
 econ,products,plan=values(client,[area(ECON,'A:AE'),area(CALC,'A:AC'),area('План-Факт','B1')])
 source_day=plan[0][0]
 if isinstance(source_day,(int,float)):source_day=(date(1899,12,30)+timedelta(days=int(source_day))).isoformat()
 else:
  source_day=datetime.strptime(str(source_day),'%d.%m.%Y').date().isoformat()
 if source_day!=report_date:raise ValueError('Wrong source date')
 eh=econ[0];ph=products[0];ec=month_column(eh,day);pc=month_column(ph,day)
 ei=[column(eh,n) for n in ('мп','производство','показатели')]
 pi={n:column(ph,n) for n in ('мп','магазин','market_article','себестоимось','cc новая')}
 targets={}
 for cell in sorted(leaves):
  header,market,shop,basis,metric=SOURCE_MAP[cell];idx=ord(cell[0])-65
  if grid[0]['values'][idx]['effectiveValue'].get('stringValue')!=header:raise ValueError('Wrong cabinet header')
  formula=cells[idx]['userEnteredValue'].get('formulaValue','')
  if formula_hash(formula,'top')!=TOP_HASH[metric] or not re.search(r'маркетплейс;\s*"'+market+'"',formula) or not re.search(r'магазин;\s*"'+shop+'"',formula):raise ValueError('Unverified summary formula')
  matches=[(i,r) for i,r in enumerate(econ[1:],2) if len(r)>max(ei) and [r[k] for k in ei]==[market,shop,metric]]
  # A changed/ambiguous aggregation contract is not permission to guess.
  if len(matches)!=1:raise ValueError('Ambiguous economics row')
  row_id,row=matches[0]
  targets[cell]=(row_id,row,idx,ec,basis)
 formula_ranges=[area(ECON,a1_column(ec)+str(targets[c][0])) for c in sorted(leaves)]+[area(CALC,'A1')]
 formulas=values(client,formula_ranges,'FORMULA')
 import_formula=formulas[-1][0][0]
 match=re.fullmatch(r'=IMPORTRANGE\("([A-Za-z0-9_-]{20,100})";\s*"'+re.escape(UPSTREAM)+r'!A:AC"\)',import_formula)
 if not match:raise ValueError('Unverified source import')
 try:from .month_transport import GoogleClient
 except ImportError:from month_transport import GoogleClient
 upstream=GoogleClient(match[1])
 metadata=upstream.get(params={'fields':'properties(title)'})
 if metadata['properties']['title']!='_01_Продажи (новая)':raise ValueError('Wrong upstream')
 source=values(upstream,[area(UPSTREAM,'A:AC')])[0]
 if source[0]!=ph:raise ValueError('Upstream structure changed')
 out={'rule':RULE,'report_date':report_date,'period_start':day.replace(day=1).isoformat(),'source_id':source_id,'read_at':datetime.now(timezone.utc).isoformat(),'cells':{},'source_import_formula':import_formula,'source_snapshot_sha256':digest(json.dumps([econ,products,source],ensure_ascii=False,sort_keys=True))}
 for order,cell in enumerate(sorted(leaves)):
  header,market,shop,basis,metric=SOURCE_MAP[cell];row_id,row,idx,_,_=targets[cell]
  middle=formulas[order][0][0]
  if formula_hash(middle,'mid')!=MID_HASH[basis]:raise ValueError('Unverified cost formula')
  for role,col in (('C',ei[0]),('D',ei[1])):
   refs=re.findall(r'\$'+role+r'(\d+)',middle)
   if not refs or any(econ[int(ref)-1][col]!=(market if role=='C' else shop) for ref in refs):raise ValueError('Wrong formula cabinet')
  def scoped(table):
   result=[]
   for record in table[1:]:
    if len(record)<=max(pi['мп'],pi['магазин']) or (record[pi['мп']],record[pi['магазин']])!=(market,shop):continue
    q=record[pc] if len(record)>pc else None
    cost=record[pi[basis]] if len(record)>pi[basis] else None
    result.append({'sku':str(record[pi['market_article']]),'quantity':str(q) if q is not None else None,'unit_cost':str(cost) if cost is not None else None})
   return result
  scoped_rows=scoped(products)
  if scoped_rows!=scoped(source):raise ValueError('Import is stale or mismatched')
  positive,negative=contributions(scoped_rows);net=positive+negative
  raw=cells[idx]['effectiveValue']['numberValue'];displayed=cells[idx]['formattedValue']
  if not close(net,raw) or not close(net,row[ec]):raise ValueError('Cost chain does not reconcile')
  if cell in wanted and number(rows[6][idx])!=number(displayed):raise ValueError('CSV does not match fresh API')
  out['cells'][cell]={'header':header,'market':market,'shop':shop,'basis':basis,'period_month':report_date[:7],'displayed':displayed,'raw':str(raw),'positive_net_contributions':str(positive),'negative_net_contributions':str(negative),'rows':scoped_rows,'chain_verified':True,'summary_formula':cells[idx]['userEnteredValue']['formulaValue'],'economics_formula':middle,'economics_row':row_id}
 if 'B7' in wanted:
  if norm(cells[1]['userEnteredValue'].get('formulaValue',''))!='=sum(c7;d7;f7;g7;h7;j7)':raise ValueError('Unknown total composition')
  out['cells']['B7']={'header':'ОБЩИЙ','period_month':report_date[:7],'chain_verified':True,'raw':str(cells[1]['effectiveValue']['numberValue']),'displayed':cells[1]['formattedValue'],'components':{c:out['cells'][c]['raw'] for c in TOTAL_PARTS}}
 return out

"""Discover the reviewed daily import sources without executing any importer."""
import ast
import hashlib
import json
import os
from pathlib import Path

PROJECT=Path('/opt/mcp/projects/msp-server-stack')
HOME=Path('/home/hermes/.local/share')

def constants(path):
    tree=ast.parse(path.read_text())
    out={}
    for node in tree.body:
        if isinstance(node,ast.Assign) and len(node.targets)==1 and isinstance(node.targets[0],ast.Name):
            try:out[node.targets[0].id]=ast.literal_eval(node.value)
            except (ValueError,TypeError):pass
    return tree,out

def inventory():
    cfgpath=PROJECT/'config/msp-data/sync.json'
    cfg=json.loads(cfgpath.read_text())
    tree,_=constants(PROJECT/'apps/msp_data_sync/sync.py')
    mappings={}
    for func in tree.body:
        if isinstance(func,ast.FunctionDef) and func.name in ('product','selfbuy'):
            for node in ast.walk(func):
                if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id=='cols':
                    mappings[func.name]=ast.literal_eval(node.args[1]);break
    items=[]
    def add(id,sid,tab,gid,headers,key,origin,**kw):
        items.append(dict(id=id,sid=sid,tab=tab,gid=int(gid),headers=headers,key=key,origin=origin,**kw))
    for source in ('product_catalog','self_purchase','price_journal_current','price_journal_archive'):
        s=cfg['sources'][source]
        if source=='product_catalog':m=mappings['product'];key=m['sku'];unit='msp-product-catalog.service'
        elif source=='self_purchase':m=mappings['selfbuy'];key=m['sku'];unit='msp-self-purchase.service'
        else:m=s['columns'];key=m['marketplace_sku'];unit='msp-price-history.service'
        add(source,cfg['spreadsheet_id'],s['sheet'],s['gid'],list(m.values()),key,unit,
            allow_empty=source=='price_journal_archive',empty_width=18 if source=='price_journal_archive' else None,date=m.get('event_date',[]))
    _,p=constants(HOME/'msp-production/sync.py')
    for key,s in p['SOURCES'].items():
        add('production_'+key,os.environ.get(s['sheet_env'],''),s['sheet'],s['gid'],[[h] for h in s['headers'] if h],['Артикул'],'msp-production-'+key+'.service',projection=list(range(len(s['headers']))))
    _,d=constants(HOME/'msp/sig032-dimensions/msp_sig032_dimensions_catalog.py')
    add('dimensions',d['SPREADSHEET_ID'],d['SOURCE_SHEET'],d['GID'],list(d['SOURCE_FIELDS'].values()),['Артикул'],'msp-sig032-dimensions.service',projection=list(range(14)))
    _,d=constants(HOME/'msp-defects-feedback/sync.py')
    for key,(tab,gid) in d['TABS'].items():
        add('defects_'+key,d['SHEET'],tab,gid,[[h] for h in d['HEADERS'][key] if h],['Артикул'],'msp-defects-feedback.service',projection=list(range(len(d['HEADERS'][key]))))
    _,c=constants(HOME/'msp-product-cost/sync.py')
    for key,(env,tab,variant,cols) in c['SPECS'].items():
        projection=[4,5,37] if key=='laser_new' else [0,1,2,3]
        add('cost_'+key,os.environ.get(env,''),tab,c['CSV_SOURCE_GIDS'][key],[[h] for h in c['SOURCE_HEADERS'][key]],list(c['SOURCE_HEADERS'][key][:1]),'msp-product-cost.service',projection=projection)
    coverage_path=PROJECT/'config/msp-data/semantics/google_catalog_source_checks.json'
    reviewed=json.loads(coverage_path.read_text())['source_ids']
    if len(reviewed)!=len(set(reviewed)) or len({x['id'] for x in items})!=len(items) or {x['id'] for x in items}!=set(reviewed):
        raise ValueError('Reviewed source coverage changed')
    # Preserve provenance, not credentials or table contents.
    paths=[cfgpath,coverage_path,PROJECT/'apps/msp_data_sync/sync.py',HOME/'msp-production/sync.py',HOME/'msp-product-cost/sync.py',HOME/'msp-defects-feedback/sync.py',HOME/'msp/sig032-dimensions/msp_sig032_dimensions_catalog.py']
    hashes={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    for item in items:item['contract_hashes']=hashes
    return items

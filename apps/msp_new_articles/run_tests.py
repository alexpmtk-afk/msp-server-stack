"""Hermetic checkout tests; no live service, database, credential or API access."""
from pathlib import Path
import os
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[2]
SCRIPT=r'''
import json,pathlib,sys,unittest,urllib.request
root=pathlib.Path(sys.argv[1]).resolve();app=root/'apps/msp_new_articles';deps=root/'apps/msp_signal_registry'
sys.path.insert(0,str(app))
def denied(*args,**kwargs):raise AssertionError('Network prohibited in new-articles checkout tests')
urllib.request.OpenerDirector.open=denied
handler=unittest.TestLoader().discover(str(app),pattern='test*.py')
registry=unittest.TestLoader().discover(str(deps),pattern='test*.py')
assert handler.countTestCases()==24 and registry.countTestCases()==39
suite=unittest.TestSuite([handler,registry]);expected=suite.countTestCases()
result=unittest.TextTestRunner(verbosity=2).run(suite)
assert result.wasSuccessful() and result.testsRun==expected
for name in ('engine','integrations','nomenclature','release','msp_new_articles_engine','msp_new_articles_nomenclature','msp_new_articles_registry','new_articles_journal_candidate'):
 assert pathlib.Path(sys.modules[name].__file__).resolve().is_relative_to(root),(name,sys.modules[name].__file__)
import engine,nomenclature
sem=json.loads((root/'config/msp-data/semantics/new_articles.json').read_text())
assert sem['source']['spreadsheet_id']==engine.SOURCE_BOOK
assert sem['duplicates']['spreadsheet_id']==engine.DUP_BOOK
assert sem['nomenclature']['sheet_id']==nomenclature.SHEET and sem['nomenclature']['sheet']==nomenclature.TAB
assert sem['nomenclature']['mapping']=={'id_market':'МП','id_shop':'Магазин','market_article':'Артикул МП','our_article':'Артикул наш'}
assert sem['approval_flow']['buttons_are_independent'] and not sem['approval_flow']['write_before_click']
assert sem['approval_flow']['nomenclature_success_comment']['template'].replace('N','2')==nomenclature.import_comment({'verified':True,'added':[{},{}]})
for name in ('new-articles.md','new-articles-mapping.md','new-articles-duplicates.md'):
 assert (root/'apps/hermes/msp_signals_skill/references'/name).is_file()
assert (root/'docs/signals/NEW_ARTICLES_WORKFLOW.md').is_file()
print(json.dumps({'handler_tests':24,'registry_tests':39,'total':result.testsRun,'checkout_imports_verified':True,'semantics_contract':True,'network_allowed':False}))
'''

if __name__=='__main__':
    env=dict(os.environ,NEW_ARTICLES_TEST_DEPS=str(ROOT/'apps/msp_signal_registry'),NEW_ARTICLES_TEST_JOURNAL=str(ROOT/'apps/msp_signal_registry/journal.py'))
    raise SystemExit(subprocess.run([sys.executable,'-c',SCRIPT,str(ROOT)],env=env).returncode)

"""Real-stock table branch tests; all external transports are simulated."""
import json,unittest
from apps.msp_sig015_test import test_live as fixtures
from apps.msp_sig015_test.live import LiveWorker
from apps.msp_sig015_test.real_stocks import RealStocksReader,BOOK,GID,LINK

class Transport:
    def __init__(self,rows,headers=None,prefix=None):self.rows=rows;self.calls=[];self.headers=headers or ['Артикул','Название','Количество','Комментарий'];self.prefix=prefix or []
    def _headers(self,write=False):assert not write;return {}
    def _http(self,url,**kwargs):
        self.calls.append(url);assert not kwargs.get('data') and kwargs.get('method','GET')=='GET'
        if '/values/' in url:return dict(values=self.prefix+[self.headers]+self.rows)
        return dict(sheets=[dict(properties=dict(sheetId=GID,title='Реальные остатки'))])

class ReaderTests(unittest.TestCase):
    def test_reordered_columns_and_moved_row_are_resolved_by_names(self):
        t=Transport([[10,'OTHER','x'],[0,'DON.0231','прошлое событие']],headers=['Количество','Артикул','Комментарий'],prefix=[['Техническая строка'],[]])
        r=RealStocksReader(t).lookup(dict(store='novok'),dict(catalog=dict(internal_article='DON.0231')))
        self.assertEqual(r['state'],'zero');self.assertEqual(r['cell'],'A5');self.assertEqual(r['header_row'],3)
        self.assertEqual(r['article_cell'],'B5');self.assertEqual(r['comment'],'прошлое событие')
    def test_quantity_beyond_old_fixed_range_is_read(self):
        headers=['Артикул']+['Лишний '+str(n) for n in range(26)]+['Количество']
        row=['DON.0231']+['']*26+[0];t=Transport([row],headers=headers)
        r=RealStocksReader(t).lookup(dict(store='novok'),dict(catalog=dict(internal_article='DON.0231')))
        self.assertEqual(r['state'],'zero');self.assertEqual(r['cell'],'AB2')
        self.assertNotIn('A%3AE',t.calls[-1])
    def test_actual_long_comment_header_is_resolved_by_name(self):
        t=Transport([['Передан остаток в Розницу.',0,'DON.0231']],headers=['Комментарий (когда и почему выставлен такой остаток)','Количество','Артикул'])
        r=RealStocksReader(t).lookup(dict(store='novok'),dict(catalog=dict(internal_article='DON.0231')))
        self.assertEqual(r['comment'],'Передан остаток в Розницу.')
    def test_duplicate_or_missing_required_header_never_proves_zero(self):
        for headers in [['Артикул','Количество','Количество'],['Артикул','Другое']]:
            with self.subTest(headers=headers):
                r=RealStocksReader(Transport([['DON.0231',0,0]],headers=headers)).lookup(dict(store='novok'),dict(catalog=dict(internal_article='DON.0231')))
                self.assertEqual(r['state'],'unknown')
    def test_exact_zero_row_and_only_reads(self):
        t=Transport([['DON.0231','ДРЕВОЧ',0,'старое событие']]);r=RealStocksReader(t).lookup(dict(store='novok'),dict(catalog=dict(internal_article='DON.0231')))
        self.assertEqual(r['state'],'zero');self.assertEqual(r['cell'],'C2');self.assertEqual(r['url'],LINK);self.assertFalse(r['write_attempted']);self.assertEqual(len(t.calls),2)
    def test_duplicate_is_not_a_proven_zero(self):
        r=RealStocksReader(Transport([['DON.0231','n',0],['DON.0231','n',9]])).lookup(dict(store='novok'),dict(catalog=dict(internal_article='DON.0231')))
        self.assertEqual(r['state'],'ambiguous')
    def test_no_match_or_empty_not_zero(self):
        for rows,state in [([['DON.02310','n',0]],'not_found'),([['DON.0231','n','']],'unknown'),([['DON.0231','n',8]],'positive')]:
            with self.subTest(state=state):self.assertEqual(RealStocksReader(Transport(rows)).lookup(dict(store='novok'),dict(catalog=dict(internal_article='DON.0231')))['state'],state)
    def test_wrong_company_tab_is_not_used(self):
        t=Transport([]);r=RealStocksReader(t).lookup(dict(store='laser'),dict(catalog=dict(internal_article='DON.0231')))
        self.assertEqual(r['state'],'not_applicable');self.assertEqual(t.calls,[])

class BranchTests(unittest.TestCase):
    def setUp(self):self.f=fixtures.LiveTests();self.f.setUp();self.f.removed=True;self.f.positive_after=False;self.reads=[]
    def tearDown(self):self.f.tearDown()
    def make(self,state):
        def lookup(item,e):
            self.reads.append(item['sku']);return dict(state=state,book=BOOK,sheet_id=GID,url=LINK,row=19,quantity=0,article='EXACT.01',write_attempted=False)
        return LiveWorker(self.f.f.db,self.f.f.catalog,self.f.settings,self.f.rpc,self.f.f.telegram,lambda _:500,self.f.f.worker.registry,journal=self.f.journal,real_stocks=lookup,clock=lambda:self.f.clock)
    def test_zero_table_precedes_distribution_diagnosis_and_is_journaled(self):
        w=self.make('zero');w.cycle();self.assertEqual(self.reads,['123'])
        e=self.f.evidence();self.assertIn('situation6',e['facts']);self.assertNotIn('situation4',e['facts'])
        self.assertIn('Товар обнулён с помощью таблицы «Реальные остатки».',self.f.f.sent[0]['text'])
        self.assertIn(LINK,self.f.f.sent[0]['text']);self.assertNotIn('не распределила',self.f.f.sent[0]['text'])
        self.assertIn(LINK,self.f.journal.rows[0]['action']);self.assertEqual(self.f.removes,[])
        w.cycle();self.assertEqual(self.reads,['123'])
    def test_no_zero_keeps_distribution_branch(self):
        self.make('not_found').cycle();self.assertIn('не распределила',self.f.f.sent[0]['text'])
    def test_table_error_is_not_proof_of_absent_override(self):
        self.make('unknown').cycle();self.assertNotIn('не распределила',self.f.f.sent[0]['text']);self.assertIn('Проверка не завершена',self.f.f.sent[0]['text'])
    def test_active_exception_prevents_table_branch(self):
        self.f.removed=False;w=self.make('zero');w.cycle();self.assertEqual(self.reads,[])

if __name__=='__main__':unittest.main()

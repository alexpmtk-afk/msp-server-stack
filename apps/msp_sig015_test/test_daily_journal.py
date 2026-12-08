"""Daily journal dedup/update tests: no credentials, network or real DB."""
import sqlite3,unittest
from typing import Any
from datetime import datetime,timezone
from apps.msp_sig015_test import test_google_journal as fixtures
from apps.msp_sig015_test.daily_journal import DailyGoogleJournal

class Sheets(fixtures.MemorySheets):
    def __init__(self):super().__init__();self.modern=True;self.updates=0;self.lose_update=False
    def update(self,area,row):
        self.updates+=1;n=int(area.split('!A')[1].split(':')[0]);self.rows[n-2]=row[:]
        if self.lose_update:raise TimeoutError('lost update reply')
        return dict(updatedRows=1,updatedRange=area)

class DailyTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:');self.addCleanup(self.db.close);self.s=Sheets()
        self.now=datetime(2026,11,20,10,tzinfo=timezone.utc)
        self.j=DailyGoogleJournal(self.db,transport=self.s,clock=lambda:self.now,action_column='J')
        self.item=dict(item_key='source1:oz:ultra:000123',marketplace='oz',store='ultra',sku='000123')
        self.e: dict[str,Any]=dict(catalog=dict(internal_article='a',product_name='name'),actual=dict(company=dict(quantity=9),fbs=dict(quantity=0),fbo=dict(quantity=2)))
    def test_same_day_same_content_does_not_append_or_update(self):
        first=self.j.append(self.item,self.e,'text');self.assertEqual(first['state'],'confirmed')
        second=self.j.append(dict(self.item,item_key='source2:oz:ultra:000123'),self.e,'text')
        self.assertEqual(second['state'],'confirmed');self.assertEqual(second['operation'],'unchanged')
        self.assertEqual(self.s.calls,1);self.assertEqual(self.s.updates,0);self.assertEqual(len(self.s.rows),1)
        self.assertEqual(self.s.rows[0][0],'20.11.26')

    def test_confirmed_shared_distribution_result_is_written_once(self):
        from apps.msp_sig015_test.distribution_balance import MESSAGE,RULE
        self.e['facts']=['situation4','situation8']
        self.e['distribution_balance']=dict(state='complete',confirmed=True,rule=RULE)
        r=self.j.append(self.item,self.e,MESSAGE)
        self.assertEqual(r['state'],'confirmed')
        self.assertEqual(self.s.rows[0][9],MESSAGE)
        r=self.j.append(dict(self.item,item_key='next-signal'),self.e,MESSAGE)
        self.assertEqual(r['operation'],'unchanged');self.assertEqual(self.s.calls,1)

    def test_unconfirmed_distribution_does_not_bypass_case4_guard(self):
        from apps.msp_sig015_test.distribution_balance import MESSAGE,RULE
        self.e['facts']=['situation4','situation8']
        self.e['distribution_balance']=dict(state='complete',confirmed=False,rule=RULE)
        self.assertEqual(self.j.append(self.item,self.e,MESSAGE)['state'],'failed')
        self.assertEqual(self.s.calls,0)

    def test_every_card_gets_its_own_daily_row_even_with_one_shared_article(self):
        from apps.msp_sig015_test.distribution_balance import MESSAGE,RULE
        self.e['facts']=['situation4','situation8'];self.e['distribution_balance']=dict(state='complete',confirmed=True,rule=RULE)
        cards=[('oz','ultra','1393248095'),('wb','novok','191491241'),('wb','ultra','171459287'),('wb','ultra','197606277')]
        for signal in ('morning','noon'):
            for market,store,sku in cards:
                item=dict(item_key=signal+':'+market+':'+store+':'+sku,marketplace=market,store=store,sku=sku)
                self.assertEqual(self.j.append(item,self.e,MESSAGE)['state'],'confirmed')
        self.assertEqual(len(self.s.rows),4);self.assertEqual(self.s.calls,4);self.assertEqual(self.s.updates,0)
        self.assertEqual({tuple(r[1:4]) for r in self.s.rows},set(cards))

    def test_legacy_journal_also_accepts_confirmed_distribution(self):
        from apps.msp_sig015_test.google_journal import GoogleJournal
        from apps.msp_sig015_test.distribution_balance import MESSAGE,RULE
        self.e['facts']=['situation4','situation8'];self.e['distribution_balance']=dict(state='complete',confirmed=True,rule=RULE)
        journal=GoogleJournal(self.db,transport=self.s,clock=lambda:self.now,action_column='J')
        self.assertEqual(journal.append(self.item,self.e,MESSAGE)['state'],'confirmed')
    def test_changed_text_replaces_today_row_and_uses_final_facts(self):
        self.j.append(self.item,self.e,'old')
        self.e['actual']['fbs']['quantity']=3
        r=self.j.append(dict(self.item,item_key='source2'),self.e,'new')
        self.assertEqual(r['state'],'confirmed');self.assertEqual(r['operation'],'update')
        self.assertEqual(self.s.rows[0][6:],[9,3,2,'new']);self.assertEqual(self.s.calls,1);self.assertEqual(self.s.updates,1)
    def test_changed_numbers_update_even_when_text_unchanged(self):
        self.j.append(self.item,self.e,'same');self.e['actual']['company']['quantity']=8
        self.j.append(dict(self.item,item_key='source2'),self.e,'same')
        self.assertEqual(self.s.updates,1);self.assertEqual(self.s.rows[0][6],8)
    def test_other_day_or_other_cabinet_does_not_merge(self):
        self.j.append(self.item,self.e,'same');self.now=datetime(2026,11,21,10,tzinfo=timezone.utc)
        self.j.append(dict(self.item,item_key='nextday'),self.e,'same')
        self.j.append(dict(self.item,item_key='othercab',store='novok'),self.e,'same')
        self.assertEqual(self.s.calls,3);self.assertEqual(self.s.updates,0)
    def test_existing_long_year_uses_latest_today_row_without_deleting_old_duplicates(self):
        self.s.rows=[['20.11.2026','oz','ultra','000123','a','name','9','0','2','old1'],['20.11.26','oz','ultra','000123','a','name','9','0','2','old2']]
        r=self.j.append(self.item,self.e,'new')
        self.assertEqual(r['target_range'],"'журнал'!A3:J3");self.assertEqual(self.s.rows[0][-1],'old1');self.assertEqual(self.s.rows[1][-1],'new');self.assertEqual(self.s.calls,0)
    def test_lost_update_response_is_reconciled_without_repeat(self):
        self.j.append(self.item,self.e,'old');self.s.lose_update=True;item=dict(self.item,item_key='newsource')
        self.assertEqual(self.j.append(item,self.e,'new')['state'],'uncertain')
        restart=DailyGoogleJournal(self.db,transport=self.s,clock=lambda:self.now,action_column='J')
        self.assertEqual(restart.append(item,self.e,'new')['state'],'confirmed');self.assertEqual(self.s.updates,1)
    def test_exact_identity_prevents_leading_zero_alias(self):
        self.j.append(self.item,self.e,'same');self.j.append(dict(self.item,item_key='nozero',sku='123'),self.e,'same')
        self.assertEqual(self.s.calls,2)

    def test_missing_update_never_gets_blind_retry(self):
        self.j.append(self.item,self.e,'old')
        def lost_before_write(area,row):self.s.updates+=1;raise TimeoutError('unobserved write')
        self.s.update=lost_before_write;item=dict(self.item,item_key='lost')
        self.assertEqual(self.j.append(item,self.e,'new')['state'],'uncertain')
        self.assertEqual(self.j.append(item,self.e,'new')['state'],'uncertain')
        self.assertEqual(self.j.append(dict(item,item_key='another-source'),self.e,'new')['state'],'uncertain')
        self.assertEqual(self.s.updates,1);self.assertEqual(self.s.rows[0][-1],'old')

    def test_update_does_not_overwrite_another_article(self):
        self.j.append(self.item,self.e,'old')
        original=self.s.rows[0][:]
        self.j.append(dict(self.item,item_key='other',sku='777'),self.e,'other')
        self.j.append(dict(self.item,item_key='new'),self.e,'new')
        self.assertEqual(self.s.rows[0][-1],'new');self.assertEqual(self.s.rows[1][3],'777');self.assertEqual(self.s.rows[1][-1],'other')

    def test_unknown_final_does_not_restore_original_quantity(self):
        self.e['accounted']={'company':dict(quantity=0,assumed_zero=True),'fbs':dict(quantity=0,assumed_zero=True),'fbo':dict(quantity=1,assumed_zero=False)}
        self.j.append(self.item,self.e,'unknown')
        self.assertEqual(self.s.rows[0][6:9],[0,0,1])

    def test_absent_final_never_uses_preaction_source_stocks(self):
        snapshot=self.j.source_snapshot(self.item)
        self.j.append(self.item,dict(source_snapshot=dict(sheet_snapshot=snapshot)),'Проверка не завершена')
        self.assertEqual(self.s.rows[0][6:9],[0,0,0])

if __name__=='__main__':unittest.main()

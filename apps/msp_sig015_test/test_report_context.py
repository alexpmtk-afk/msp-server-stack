"""Compact conclusions retain product identity, including daily reuse."""
import copy
import unittest
from typing import Any
from apps.msp_sig015_test import test_live as fixtures
from apps.msp_sig015_test.distribution_balance import MESSAGE, RULE


class ReportContextTests(unittest.TestCase):
    def setUp(self):
        self.fx=fixtures.LiveTests();self.fx.setUp();self.w=self.fx.worker
        self.item=dict(marketplace='oz',store='ultra',sku='1393248095')
        self.e: dict[str,Any]=dict(message_format=RULE,final_action=MESSAGE,
            catalog=dict(product_name='Будка малая',internal_article='UW-2787М'),
            original_positions=[dict(name='Будка малая')],google_journal=dict(state='confirmed'))

    def tearDown(self):self.fx.tearDown()

    def test_compact_conclusion_starts_with_product_and_literal_article(self):
        self.assertEqual(self.w.detail(self.item,self.e),'Будка малая · UW-2787М\n'+MESSAGE)

    def test_shared_product_is_once_but_other_articles_are_never_collapsed(self):
        same=self.w.detail(dict(self.item,marketplace='wb',store='novok',sku='191491241'),self.e)
        other=copy.deepcopy(self.e);other['catalog']['internal_article']='UW-2788XL'
        blocks=['Вайперхуд Грязный снег · DON.0202\nФактически 4 шт.',
            self.w.detail(self.item,self.e),same,self.w.detail(self.item,other)]
        text='\n'.join(self.w.report_chunks(blocks,1))
        self.assertEqual(text.count(MESSAGE),2)
        self.assertEqual(text.count('Будка малая · UW-2787М\n'+MESSAGE),1)
        self.assertIn('Будка малая · UW-2788XL\n'+MESSAGE,text)

    def test_daily_reuse_of_old_anonymous_detail_gets_product_context(self):
        self.e['daily_reuse']=dict(detail=MESSAGE,morning_source_at='2026-12-08T05:00:00+00:00')
        text=self.w.detail(self.item,self.e)
        self.assertTrue(text.startswith('Будка малая · UW-2787М\n'+MESSAGE))
        self.assertIn('08.12.2026 в 08:00 МСК; повторная проверка не выполнялась.',text)
        self.assertEqual(self.e['daily_reuse']['detail'],MESSAGE)

    def test_missing_name_uses_original_position_without_inventing_metadata(self):
        del self.e['catalog']['product_name']
        self.assertEqual(self.w.detail(self.item,self.e),'Будка малая · UW-2787М\n'+MESSAGE)

    def test_missing_catalog_never_produces_anonymous_or_cross_card_group(self):
        self.e['catalog']={};self.e['original_positions']=[]
        text=self.w.detail(self.item,self.e)
        other=self.w.detail(dict(self.item,sku='999'),self.e)
        self.assertIn('1393248095',text);self.assertIn('Ozon',text)
        self.assertIn('ИП Дмитриева (ULTRA)',text)
        self.assertNotEqual(text,other)

    def test_journal_warning_is_retained_and_not_merged_with_confirmed_result(self):
        other=copy.deepcopy(self.e);other['google_journal']['state']='uncertain'
        blocks=[self.w.detail(self.item,self.e),self.w.detail(self.item,other)]
        text='\n'.join(self.w.report_chunks(blocks,1))
        self.assertEqual(text.count(MESSAGE),2)
        self.assertIn('Запись в журнал не подтверждена.',text)
        self.assertEqual(text.count('Будка малая · UW-2787М'),2)


if __name__=='__main__':unittest.main()

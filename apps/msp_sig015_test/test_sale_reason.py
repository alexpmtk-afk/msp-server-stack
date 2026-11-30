"""Semantic sale reason regression: hermetic, never uses live transports."""
import unittest
from typing import Any
from apps.msp_sig015_test.test_live import LiveTests

class SaleReasonTests(unittest.TestCase):
    def setUp(self):
        self.f: Any=LiveTests();self.f.setUp();self.reason='обнулен для бо';self.original=self.f.f.mutate_response
        def mutate(name,r):
            r=self.original(name,r)
            if name=='marketplaces_stock_get':r['cards'][0]['comment']=self.reason
            return r
        self.f.f.mutate_response=mutate
    def tearDown(self):self.f.tearDown()
    def test_owner_confirmed_typo_removes_once_after_exact_checks(self):
        self.f.worker.cycle()
        self.assertEqual(len(self.f.removes),1)
        self.assertIn('Исключение удалено',self.f.evidence()['final_action'])
        self.assertEqual(self.f.evidence()['before_action']['sale_reason_assessment']['state'],'fbo_sale')
        self.f.worker.cycle();self.assertEqual(len(self.f.removes),1)
    def test_obvious_variants_normalize_without_requiring_exact_literal(self):
        from apps.msp_sig015_test.worker import fbo_sale_reason
        for text in ('распродажа ФБО','Обнулён для ФБО','обнулен для бо','  ОБНУЛЁН   ДЛЯ  ФБO! ',
                     'обнулено под FBO','распроджа ФБО','распродажа фоб',
                     'SIG-016 FBO sale; permanent FBS zero; source 123'):
            self.assertEqual(fbo_sale_reason(text)['state'],'fbo_sale',text)
    def test_conflicting_or_other_reasons_never_authorize_removal(self):
        from apps.msp_sig015_test.worker import fbo_sale_reason
        for text in ('','бо','обнулен','брак','распродажа ФБС','не распродажа ФБО',
                     'распродажа ФБО отменена','обнулен для бо, брак','не снимать, обнулен для фбо'):
            self.assertNotEqual(fbo_sale_reason(text)['state'],'fbo_sale',text)
    def test_positive_fbo_still_waits_and_never_removes_for_typo(self):
        self.f.f.fbo=1;self.f.worker.cycle()
        self.assertEqual(self.f.removes,[])
        self.assertIn('На FBO ещё 1 шт.',self.f.evidence()['final_action'])
    def test_ambiguous_reason_keeps_exception_even_when_fbo_zero(self):
        self.reason='не снимать, обнулен для бо';self.f.worker.cycle()
        self.assertEqual(self.f.removes,[])
        self.assertEqual(self.f.evidence()['sale_reason_assessment']['state'],'ambiguous')
    def test_abbreviations_word_forms_and_word_order_use_concepts_not_phrases(self):
        from apps.msp_sig015_test.worker import fbo_sale_reason
        for sale in ('расп','распр.','распрод','распродажи','допродажи','продажи'):
            for text in (sale+' фбо','ФБО: '+sale,'фбс в ноль до '+sale+' на FBO'):
                with self.subTest(text=text):
                    result=fbo_sale_reason(text)
                    self.assertEqual(result['state'],'fbo_sale')
                    self.assertIn('fbo',result['concepts'])
                    self.assertIn('sale',result['concepts'])
        for text in ('ФБС откл. до продажи на ФБО','до полной распродажи FBO обнулены остатки FBS',
                     'обнулено до окончания на фбо','обнул. под фбо'):
            self.assertEqual(fbo_sale_reason(text)['state'],'fbo_sale',text)
    def test_every_single_letter_omission_in_sale_word_is_recognized_without_new_alias(self):
        from apps.msp_sig015_test.worker import fbo_sale_reason
        word='распродажа'
        for i in range(len(word)):
            text=word[:i]+word[i+1:]+' ФБО'
            self.assertEqual(fbo_sale_reason(text)['state'],'fbo_sale',text)
    def test_abbreviation_does_not_override_other_purpose_or_negation(self):
        from apps.msp_sig015_test.worker import fbo_sale_reason
        for text in ('расп ФБС','распределение ФБО','расп ФБО, не снимать',
                     'расп фбо и брак','расп фбо отменена','рем. фбо','рас фбо'):
            self.assertNotEqual(fbo_sale_reason(text)['state'],'fbo_sale',text)

    def test_real_ambiguity_reports_concrete_question_not_unagreed_logic(self):
        self.reason='расп ФБО, запрет снятия';self.f.worker.cycle()
        self.assertEqual(self.f.removes,[])
        self.assertIn('Требуется уточнить причину',self.f.evidence()['final_action'])
        self.assertNotIn('Логика поведения не отработана',self.f.evidence()['final_action'])

if __name__=='__main__':unittest.main()

"""Owner27.11: available numbers; unknown quantities zero after five reads."""
import copy,json,unittest
from types import SimpleNamespace
from typing import Any
from apps.msp_sig015_test import test_live as fixtures
RULE='SIG015_AVAILABLE_NUMBERS_ALL_WAREHOUSES_AFTER5_V1_20261127'

class AvailablePolicyTests(unittest.TestCase):
    def evidence(self) -> Any:
        return dict(actual=dict(fbs=dict(quantity=0,warehouse_id=9,checked_at='2020-01-01T00:00:00Z'),company=dict(quantity=6,source_updated_at='2020-01-01T00:00:00'),fbo=dict(quantity=0)),
            errors=dict(fbs='Не завершена проверка всех складов продавца',company='Данные1С устарели или датированы будущим; свежая проверка не подтверждена'),
            facts=[],accounted={},exception_check=dict(verified=True,active=False,reason=None),sale_reason_assessment=dict(state='other'),
            warehouse_scan=dict(rows=[dict(warehouse_id=9,name='FBS',quantity=0,verified=False,error='Устаревшее живое чтение дополнительного склада'),dict(warehouse_id=17,name='КГТ',quantity=None,verified=False,error='Количество дополнительного склада не получено')],known_positive=False,pending=[9,17]),result='read_error')
    def apply(self,e,n=5):
        from apps.msp_sig015_test.available_stock_policy import apply
        return apply(e,dict(attempts=dict(fbs=n,fbo=1,company=1),warehouse_attempts={'17':n}),True)
    def test_old_known_numbers_and_all_missing_warehouses_enter_distribution_branch(self):
        e=self.evidence();self.apply(e)
        self.assertIn('situation4',e['facts']);self.assertNotIn('company',e['errors']);self.assertNotIn('fbs',e['errors'])
        self.assertEqual(e['actual']['company']['quantity'],6)
        self.assertIsNone(e['warehouse_scan']['rows'][1]['quantity'])
        self.assertEqual(e['warehouse_scan']['rows'][1]['accounted']['quantity'],0)
        self.assertTrue(e['warehouse_scan']['rows'][1]['accounted']['assumed_zero'])
    def test_four_attempts_do_not_zero_unknown_warehouse(self):
        e=self.evidence();self.apply(e,4);self.assertNotIn('situation4',e['facts'])
    def test_known_positive_is_never_replaced_by_zero(self):
        e=self.evidence();e['actual']['fbs']['quantity']=1;e['warehouse_scan']['rows'][0]['quantity']=1
        self.apply(e);self.assertIn('situation1',e['facts']);self.assertEqual(e['accounted']['fbs']['quantity'],1);self.assertNotIn('situation4',e['facts'])
    def test_known_positive_cached_additional_blocks_zero_branch(self):
        e=self.evidence();e['warehouse_scan']['rows'][1]['cached_quantity']=2
        self.apply(e);self.assertNotIn('situation4',e['facts']);self.assertNotIn('accounted',e['warehouse_scan']['rows'][1])
    def test_unknown_primary_after_five_is_accounted_not_fabricated_measurement(self):
        e=self.evidence();del e['actual']['fbs'];e['warehouse_scan']['rows'][0].update(quantity=None,error='Живой FBS недоступен')
        from apps.msp_sig015_test.available_stock_policy import apply
        apply(e,dict(attempts=dict(fbs=5),warehouse_attempts={'9':5,'17':5}),True)
        self.assertIn('situation4',e['facts']);self.assertNotIn('fbs',e['actual']);self.assertTrue(e['accounted']['fbs']['assumed_zero'])
    def test_identity_and_permissions_are_never_zero_quantities(self):
        for error in ('Несовпадение SKU','HTTP 403 forbidden','Контрольные количества FBS различаются'):
            e=self.evidence();e['errors']['fbs']=error;self.apply(e);self.assertNotIn('situation4',e['facts'])
    def test_per_warehouse_permission_or_conflicting_control_is_not_zero(self):
        for error in ('HTTP 403 forbidden','Дополнительный склад не прошёл независимую сверку'):
            e=self.evidence();e['warehouse_scan']['rows'][1]['error']=error;self.apply(e)
            self.assertNotIn('situation4',e['facts']);self.assertNotIn('accounted',e['warehouse_scan']['rows'][1])
    def test_other_exception_is_not_automatically_removed(self):
        e=self.evidence();e['exception_check'].update(active=True,reason='Новый товар, запуск продаж')
        self.apply(e);self.assertNotIn('situation5',e['facts']);self.assertNotIn('situation4',e['facts'])

    def test_authorized_human_choice_does_not_reject_numbers_due_to_date(self):
        from unittest.mock import patch
        from apps.msp_sig015_test import human_exception
        e=self.evidence();e['identity_resolution']=dict(state='confirmed')
        e['exception_check'].update(active=True,reason='Новый товар')
        self.apply(e);proof=dict(attempts=dict(fbs=5),warehouse_attempts={'17':5})
        choice=dict(answer='y',token='exact');row=dict(answer='y',token='exact',state='decided',buttons_hidden=1,reason='Новый товар')
        w=SimpleNamespace(settings=dict(available_stock_policy=True),db=None,clock=lambda:'2026-11-27T10:00:00Z')
        with patch.object(human_exception,'get',return_value=row):
            self.assertTrue(human_exception.approved_removal(w,dict(item_key='exact'),e,dict(human_decision=choice,read_retry=proof)))

class AvailableRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.LiveTests();self.f.setUp();self.f.settings['available_stock_policy']=True
        self.f.removed=True;self.f.positive_after=False
    def tearDown(self):self.f.tearDown()
    def test_known_old_fbs_and_company_do_not_block_current_matrix(self):
        original=self.f.f.mutate_response
        def old(tool,r):
            r=original(tool,r)
            if tool=='marketplaces_stock_get':r['live_checked_at']='2020-01-01T00:00:00'
            if tool=='stocks_1c':r['stock_actuality'][0]['updated_at']='2020-01-01T00:00:00'
            return r
        self.f.f.mutate_response=old;self.f.worker.real_stocks=lambda i,e:dict(state='not_found')
        self.f.worker.cycle();e=self.f.evidence()
        self.assertIn('situation4',e['facts']);self.assertEqual(e['final_action'],'Программа «Маркетплейсы» не распределила остаток по карточке.')
        self.assertEqual(self.f.removes,[]);self.assertNotIn('company',e['errors'])
    def test_known_fbs_without_timestamp_still_has_short_positive_result(self):
        self.f.f.q=2;original=self.f.f.mutate_response
        def missing(tool,r):
            r=original(tool,r)
            if tool=='marketplaces_stock_get':r['live_checked_at']=None
            if tool=='stocks_1c':r['stock_actuality']=[]
            return r
        self.f.f.mutate_response=missing;self.f.worker.cycle();e=self.f.evidence()
        self.assertIn('situation1',e['facts']);self.assertIn('фактически 2 шт.',e['final_action']);self.assertIsNone(e['actual']['fbs']['checked_at'])

    def test_five_unknown_additional_reads_finish_distribution_without_extra_attempts(self):
        self.f.settings['stock_read_retry']=True;original=self.f.worker.mcp
        self.f.worker.real_stocks=lambda i,e:dict(state='not_found')
        def rpc(name,args):
            r=original(name,args)
            if name=='marketplaces_stock_get':
                r['warehouses'].append(dict(warehouse_id=17,name='КГТ',general=0,warehouse_type='sgt'))
                if args.get('warehouse_id')==17:r.update(live_stock=None,live_error='Нет остатка выбранного склада')
            return r
        self.f.worker.mcp=rpc
        for minute in (1,4,7,10):
            self.f.clock=f'2026-11-18T21:{minute:02d}:00Z';self.f.worker.cycle();self.assertEqual(self.f.journal.rows,[])
        self.f.clock='2026-11-18T21:13:00Z';self.f.worker.cycle();e=self.f.evidence()
        self.assertIn('situation4',e['facts']);self.assertEqual(e['read_retry']['warehouse_attempts']['17'],5)
        self.assertEqual(e['final_action'],'Программа «Маркетплейсы» не распределила остаток по карточке.')
        self.assertEqual(self.f.removes,[]);self.assertEqual(len(self.f.f.sent),2)

if __name__=='__main__':unittest.main()

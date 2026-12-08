"""Regression: exhausted UNKNOWN additional stock may count as zero for S5."""
import copy,unittest
from typing import Any
from apps.msp_sig015_test import warehouse_scan

class ExhaustedWarehouseTests(unittest.TestCase):
    def test_live_five_missing_kgt_then_one_remove_and_real_fbs_control(self):
        from apps.msp_sig015_test.test_live import LiveTests
        f=LiveTests();f.setUp()
        try:
            f.settings['stock_read_retry']=True
            original=f.worker.mcp
            def rpc(name,args):
                r=original(name,args)
                if name=='marketplaces_stock_get':
                    r['warehouses'].append(dict(warehouse_id=17,name='КГТ',general=0,warehouse_type='sgt'))
                    r['live_checked_at']=f.clock
                    if args.get('warehouse_id')==17:r.update(live_stock=None,live_error='Нет остатка выбранного склада')
                if name=='stocks_1c':r['stock_actuality'][0]['updated_at']=f.clock
                return r
            f.worker.mcp=rpc
            for minute in (1,4,7,10):
                f.clock=f'2026-11-18T21:{minute:02d}:00Z';f.worker.cycle();self.assertEqual(f.removes,[])
            f.clock='2026-11-18T21:13:00Z';f.worker.cycle()
            self.assertEqual(len(f.removes),1)
            self.assertEqual(f.evidence()['actual']['fbs']['quantity'],3)
            self.assertIn('Исключение удалено',f.evidence()['final_action'])
            f.worker.cycle();self.assertEqual(len(f.removes),1)
        finally:f.tearDown()
    def evidence(self) -> Any:
        return dict(actual=dict(fbs=dict(quantity=0,warehouse_id=9,checked_at='2026-11-26T09:00:00Z'),company=dict(quantity=4,source_updated_at='2026-11-26T12:00:00')),
            accounted=dict(fbs=dict(quantity=0,assumed_zero=False),fbo=dict(quantity=0,assumed_zero=False)),errors=dict(fbs='Не завершена проверка всех складов продавца'),facts=[],result='read_error',
            exception_check=dict(verified=True,active=True,read_at='2026-11-26T09:00:00Z'),sale_reason_assessment=dict(state='fbo_sale'),
            warehouse_scan=dict(known_positive=False,errors=[],rows=[dict(warehouse_id=9,name='FBS',quantity=0,verified=True),dict(warehouse_id=17,name='КГТ',quantity=None,cached_quantity=None,verified=False,error='Количество дополнительного склада не получено')],pending=[17],complete=False))
    def test_fifth_missing_kgt_allows_s5_with_real_primary_zero(self):
        e=self.evidence();warehouse_scan.account_exhausted(e,dict(warehouse_attempts={'17':5}),'2026-11-26T09:01:00Z')
        self.assertIn('situation5',e['facts']);self.assertNotIn('fbs',e['errors'])
        self.assertIsNone(e['warehouse_scan']['rows'][1]['quantity'])
        self.assertEqual(e['warehouse_scan']['rows'][1]['accounted'],dict(quantity=0,assumed_zero=True,attempts=5))
    def test_four_attempts_positive_quantity_access_error_or_stale_primary_block(self):
        for case in ('four','positive','cached','access','stale','main_unknown','company_old'):
            with self.subTest(case=case):
                e=self.evidence();proof=dict(warehouse_attempts={'17':4 if case=='four' else 5})
                if case=='positive':e['warehouse_scan']['rows'][1]['quantity']=1
                if case=='cached':e['warehouse_scan']['rows'][1]['cached_quantity']=1
                if case=='access':e['warehouse_scan']['rows'][1]['error']='HTTP403 access denied'
                if case=='stale':e['actual']['fbs']['checked_at']='2026-11-25T09:00:00Z'
                if case=='main_unknown':e['actual'].pop('fbs')
                if case=='company_old':e['actual']['company']['source_updated_at']='2026-11-25T12:00:00'
                warehouse_scan.account_exhausted(e,proof,'2026-11-26T09:01:00Z')
                self.assertNotIn('situation5',e['facts'])
    def test_exhaustion_does_not_override_new_positive_read(self):
        e=self.evidence();e['warehouse_scan']['rows'][1].update(quantity=11,verified=True)
        warehouse_scan.account_exhausted(e,dict(warehouse_attempts={'17':5}),'2026-11-26T09:01:00Z')
        self.assertNotIn('situation5',e['facts'])

if __name__=='__main__':unittest.main()

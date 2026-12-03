"""Reuse only proven initial observations; never unknown/retry/control/write data."""
import unittest,sqlite3,json,copy,types,importlib.util
from typing import Any

SCOPE=dict(company_id=2,department_id=4,permission_set_id=56)
TARGET=dict(marketplace='wb',blockid=1,product_id=99,offer_id='A.01',offer_id_mp='A.01/copy')


def record()->dict[str,Any]:
    data=dict(target=dict(marketplace='wb',blockid=1,nmID=99,offer_id='A.01/copy',card_ids=[10]),cards=[dict(id=10,blockid_id=1,nmID=99,vendorCode='A.01/copy',chrtID=7)],warehouses=[dict(warehouse_id=100,warehouse_type='fbs',general=1)],live_stock=dict(stock=0,warehouse_id=100,chrtID=7,nmID=99),live_error=None,live_checked_at='2026-12-03T05:00:00+00:00',qrsite_scope=SCOPE)
    evidence=dict(source=dict(id=9),catalog=dict(internal_article='A.01'),identity_resolution=dict(state='confirmed'),errors={},raw=dict(fbs_discovery=copy.deepcopy(data),fbs=data),actual=dict(fbs=dict(quantity=0,warehouse_id=100)),warehouse_scan=dict(rows=[dict(warehouse_id=100,quantity=0,verified=True)]))
    return dict(state='checked',before=evidence,read_retry=dict(rule='SIG015_STOCK_READ_RETRY_5X120_V1_20261123',attempts=dict(fbs=1),inflight=False))


class InitialReuseTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:');self.db.row_factory=sqlite3.Row
        self.db.executescript('CREATE TABLE sig015_test_items(item_key,signal_id,marketplace,store,sku);CREATE TABLE sig015_live_operations(item_key,signal_id,state,payload_json);')
        self.obj=record();self.save()
        self.worker=types.SimpleNamespace(db=self.db)
    def tearDown(self):self.db.close()
    def save(self):
        self.db.execute('DELETE FROM sig015_test_items');self.db.execute('DELETE FROM sig015_live_operations')
        self.db.execute('INSERT INTO sig015_test_items VALUES(?,?,?,?,?)',('source',9,'wb','ultra','99'))
        self.db.execute('INSERT INTO sig015_live_operations VALUES(?,?,?,?)',('source',9,self.obj['state'],json.dumps(self.obj)))
        self.db.commit()
    def module(self):
        self.assertIsNotNone(importlib.util.find_spec('apps.msp_sig015_test.initial_read_reuse'),'Initial observation reuse is missing')
        from apps.msp_sig015_test import initial_read_reuse
        return initial_read_reuse
    def test_exact_known_zero_preserves_original_time_and_never_mutates_source(self):
        m=self.module();source=m.load(self.worker,9,'A.01',SCOPE,TARGET)
        assert source is not None
        result=m.select(source,dict(kind='stock',target=TARGET,warehouse_id=100,chrtID=7))
        self.assertEqual(result['data']['live_stock']['stock'],0)
        self.assertEqual(result['proof']['observed_at'],'2026-12-03T05:00:00+00:00')
        self.assertFalse(result['proof']['new_measurement'])
        result['data']['live_stock']['stock']=99
        self.assertEqual(source['evidence']['raw']['fbs']['live_stock']['stock'],0)
    def test_retries_inflight_controls_and_foreign_sizes_are_never_reused(self):
        m=self.module();source=m.load(self.worker,9,'A.01',SCOPE,TARGET)
        job=dict(kind='stock',target=TARGET,warehouse_id=100,chrtID=7)
        for extra in (dict(attempt=1),dict(inflight=True),dict(control=True),dict(warehouse_id=101),dict(chrtID=8)):
            with self.subTest(extra=extra):self.assertIsNone(m.select(source,dict(job,**extra)))
    def test_unknown_or_unverified_quantity_is_not_an_observation(self):
        m=self.module()
        for q,verified in ((None,True),(True,True),(-1,True),(0,False)):
            self.obj=record();self.obj['before']['raw']['fbs']['live_stock']['stock']=q;self.obj['before']['warehouse_scan']['rows'][0]['verified']=verified;self.save()
            source=m.load(self.worker,9,'A.01',SCOPE,TARGET)
            self.assertIsNone(m.select(source,dict(kind='stock',target=TARGET,warehouse_id=100,chrtID=7)))
    def test_signal_scope_article_and_mutation_boundaries_are_exact(self):
        m=self.module()
        for sid,article,scope in ((10,'A.01',SCOPE),(9,'A.01/other',SCOPE),(9,'A.01',dict(SCOPE,department_id=99)),(9,'A.01',{})):
            self.assertIsNone(m.load(self.worker,sid,article,scope,TARGET))
        for field in ('request_key','job_id','human_decision','submitted_at'):
            self.obj=record();self.obj[field]='fixture';self.save()
            self.assertIsNone(m.load(self.worker,9,'A.01',SCOPE,TARGET))

    def test_conflicting_known_discovery_number_requires_a_new_read(self):
        m=self.module();self.obj['before']['raw']['fbs_discovery']['live_stock']['stock']=1;self.save()
        source=m.load(self.worker,9,'A.01',SCOPE,TARGET)
        self.assertIsNone(m.select(source,dict(kind='stock',target=TARGET,warehouse_id=100,chrtID=7)))


    def test_conflicting_known_summary_number_is_not_replaced_by_zero(self):
        m=self.module();self.obj['before']['actual']['fbs']['quantity']=1;self.save()
        source=m.load(self.worker,9,'A.01',SCOPE,TARGET)
        self.assertIsNone(m.select(source,dict(kind='stock',target=TARGET,warehouse_id=100,chrtID=7)))

    def test_boolean_cabinet_is_not_an_exact_identity(self):
        m=self.module();self.obj['before']['raw']['fbs']['target']['blockid']=True;self.save()
        self.assertIsNone(m.load(self.worker,9,'A.01',SCOPE,TARGET))

    def test_foreign_literal_article_and_ambiguous_sources_are_not_reused(self):
        m=self.module();self.obj['before']['raw']['fbs']['cards'][0]['vendorCode']='A.01/other';self.save()
        self.assertIsNone(m.load(self.worker,9,'A.01',SCOPE,TARGET))
        self.obj=record();self.save()
        self.db.execute('INSERT INTO sig015_test_items VALUES(?,?,?,?,?)',('source2',9,'wb','ultra','99'))
        self.db.execute('INSERT INTO sig015_live_operations VALUES(?,?,?,?)',('source2',9,'checked',json.dumps(self.obj)))
        self.db.commit();self.assertIsNone(m.load(self.worker,9,'A.01',SCOPE,TARGET))

    def test_feature_flag_is_a_boolean(self):
        import tempfile
        from pathlib import Path
        from apps.msp_sig015_test import runtime
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'settings.json';path.write_text('{"initial_read_reuse": "yes"}')
            with self.assertRaises(ValueError):runtime.settings_for(path)
            path.write_text('{"initial_read_reuse": true}')
            self.assertTrue(runtime.settings_for(path)['initial_read_reuse'])

    def test_foreign_source_body_cannot_be_relabelled_by_outer_row(self):
        m=self.module();self.obj['before']['source']['id']=10;self.save()
        self.assertIsNone(m.load(self.worker,9,'A.01',SCOPE,TARGET))


if __name__=='__main__':unittest.main()

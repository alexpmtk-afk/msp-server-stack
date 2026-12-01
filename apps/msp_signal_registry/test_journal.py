"""Offline journal acceptance tests; no live database or network access."""
from contextlib import closing
import importlib.util
import json
import re
from pathlib import Path
import sqlite3
import tempfile
from typing import Any
import unittest

HERE = Path(__file__).parent
SCRATCH = Path(tempfile.gettempdir())


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        self.root = Path(self.tmp.name)
        self.receipts = self.root / 'receipts'
        self.receipts.mkdir()
        self.c = sqlite3.connect(':memory:')
        self.c.row_factory = sqlite3.Row
        self.c.executescript('''
        CREATE TABLE signals(id INTEGER PRIMARY KEY,type TEXT,text TEXT,source_url TEXT,received_at TEXT,last_read_at TEXT);
        CREATE TABLE subjects(signal_id INTEGER,kind TEXT,value TEXT,marketplace TEXT,store TEXT,origin TEXT);
        CREATE TABLE actions(id INTEGER PRIMARY KEY,signal_id INTEGER,source_key TEXT,job_id TEXT,offer_id TEXT,marketplace TEXT,cabinet TEXT,status TEXT,detail TEXT,occurred_at TEXT,observed_at TEXT,evidence_json TEXT);
        CREATE TABLE events(id INTEGER PRIMARY KEY,key TEXT,payload_json TEXT);
        CREATE TABLE feedback(id INTEGER PRIMARY KEY,text TEXT);
        CREATE TABLE authorizations(id INTEGER PRIMARY KEY,value TEXT);
        ''')
        self.catalog = self.root / 'catalog.sqlite3'
        with closing(sqlite3.connect(self.catalog)) as c, c:
            c.execute('CREATE TABLE product_listing(marketplace,store,marketplace_sku,marketplace_article,internal_article,product_name,updated_at)')
            c.executemany('INSERT INTO product_listing VALUES(?,?,?,?,?,?,?)', [
                ('ozon','ultra','1158548040',None,'uw-2792','Пояс','2026-11-16'),
                ('ozon','laser','1900145959',None,'ТРН.01.110.0000.00.10','Урна','2026-11-16'),
                ('ozon','laser','2142785022',None,'ТРН.02.032.0000.00.30','Грабли','2026-11-16')])
        spec = importlib.util.spec_from_file_location('passive_journal', HERE / 'journal.py')
        assert spec is not None and spec.loader is not None
        self.j: Any = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.j)

    def tearDown(self):
        self.c.close()
        self.tmp.cleanup()

    def signal(self, sid, kind, text):
        self.c.execute('INSERT INTO signals VALUES(?,?,?,?,?,?)', (sid,kind,text,'source:'+str(sid),'2026-11-16','2026-11-17'))
        self.c.commit()

    def refresh(self):
        return self.j.refresh(self.c, catalog_path=self.catalog, receipt_root=self.receipts)

    def rows(self, table='canonical_subjects'):
        return [dict(r) for r in self.c.execute('SELECT * FROM '+table)]

    def test_sig016_three_scoped_articles(self):
        self.signal(111,'SIG-016','Нужно обнулить FBS\n• oz_ultra_uw-2792\n• oz_laser_трн.01.110.0000.00.10\n• oz_laser_трн.02.032.0000.00.30')
        self.refresh()
        rows = self.rows()
        self.assertEqual(len(rows),3)
        self.assertEqual({r['sku'] for r in rows},{'1158548040','1900145959','2142785022'})
        self.assertEqual({r['resolution_state'] for r in rows},{'resolved'})
        belt = next(r for r in rows if r['store_key']=='ultra')
        self.assertEqual(belt['raw_token'],'oz_ultra_uw-2792')
        self.assertEqual(belt['internal_article'],'uw-2792')
        self.assertEqual(len(self.rows('v_unified_signal_journal')),3)

    def test_verified_current_card_mapping_overrides_stale_catalog_display(self):
        self.signal(167,'SIG-015','wb_novok_800041043_Грязный снег')
        with closing(sqlite3.connect(self.catalog)) as catalog,catalog:
            catalog.execute("INSERT INTO product_listing VALUES('wb','novok','800041043','DON.0203','DON.0203','Старое название','2026-10-06')")
        proof: Any=dict(rule='SIG015_CURRENT_CARD_MAPPING_PREFLIGHT_V1_20261125',state='confirmed',query_article='DON.0254',listing_article='DON.0254',snapshot=dict(state='matched',identity=['wb','novok','800041043'],values=['wb','novok','800041043','don.0254','Грязный снег']),current_card=dict(target=dict(marketplace='wb',blockid=3,nmID=800041043,offer_id='DON.0254',card_ids=[77]),cards=[dict(id=77,blockid_id=3,nmID=800041043,vendorCode='DON.0254')]))
        evidence: Any=dict(evidence=dict(identity_resolution=proof,catalog=dict(internal_article='DON.0254',product_name='Грязный снег')),structured_details=dict(sku='800041043'))
        self.c.execute('INSERT INTO actions VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(188,167,'manual:verified','same-operation','DON.0254','wb','novok','already_equal','Проверка карточки','2026-11-25','2026-11-25',json.dumps(evidence)))
        self.c.commit();self.refresh()
        self.assertEqual(self.rows()[0]['internal_article'],'DON.0254')
        self.assertEqual(self.refresh()['changes'],0)
        proof['current_card']['cards'][0]['nmID']=999
        evidence['evidence']['identity_resolution']=proof
        self.c.execute('UPDATE actions SET evidence_json=?',(json.dumps(evidence),));self.c.commit();self.refresh()
        self.assertEqual(self.rows()[0]['internal_article'],'DON.0203')

    def test_real_catalog_alias_legacy_parser_debris_and_real_campaign_format(self):
        with closing(sqlite3.connect(self.catalog)) as catalog, catalog:
            catalog.execute("UPDATE product_listing SET marketplace='oz'")
        self.signal(111,'SIG-016','oz_ultra_uw-2792, oz_laser_трн.01.110.0000.00.10, oz_laser_трн.02.032.0000.00.30')
        self.c.execute("INSERT INTO subjects VALUES(111,'internal_article','oz_laser_трн.01.110.0000.00.10','','','source')")
        self.c.commit()
        self.signal(21,'SIG-021','Превышен расход по РК\nРК wb\n40577878_2014.64, 37771347_2792.30')
        self.refresh()
        products = [r for r in self.rows() if r['signal_id'] == 111]
        self.assertEqual(len(products),3)
        self.assertTrue(all(row['resolution_state']=='resolved' for row in products))
        self.assertEqual({row['sku'] for row in products},{'1158548040','1900145959','2142785022'})
        campaigns = [r for r in self.rows() if r['signal_id']==21]
        self.assertEqual({row['campaign_id'] for row in campaigns},{'40577878','37771347'})
        self.assertTrue(all(row['marketplace']=='wb' and row['sku'] is None for row in campaigns))


    def test_typed_source_parsing_and_unknown_stock(self):
        examples = [
            (15,'SIG-015','Карточки с обнулёнными остатками\noz_laser_1900145959_Урна для фудкорта'),
            (13,'SIG-013','oz_laser_1900145959_трн.01.110.0000.00.10_HIDDEN'),
            (2,'SIG-002','Поднять цену: урна (1900145959)'),
            (32,'SIG-032','Расхождение размеров\n• uw-2792\n- ТРН.01.110.0000.00.10'),
            (21,'SIG-021','Превышен расход по РК oz_laser_12345'),
            (22,'SIG-022','Аномально высокий ДРР\nID РК: 98765')]
        for args in examples:
            self.signal(*args)
        self.refresh()
        by = {}
        for row in self.rows():
            by.setdefault(row['signal_id'], []).append(row)
        self.assertEqual(by[15][0]['product_name'],'Урна для фудкорта')
        self.assertEqual(by[13][0]['sku'],'1900145959')
        self.assertEqual(json.loads(by[13][0]['evidence_json'])['visibility'],'HIDDEN')
        self.assertEqual(len(by[32]),2)
        for sid, campaign in [(21,'12345'),(22,'98765')]:
            self.assertEqual(by[sid][0]['entity_kind'],'campaign')
            self.assertEqual(by[sid][0]['campaign_id'],campaign)
            self.assertIsNone(by[sid][0]['sku'])
        self.assertTrue(all(r['after_json'] is None for r in self.rows('v_unified_signal_journal')))


    def test_edits_history_and_idempotency_preserve_raw(self):
        self.signal(111,'SIG-016','oz_ultra_uw-2792\noz_laser_трн.01.110.0000.00.10')
        self.c.execute("INSERT INTO subjects VALUES(111,'internal_article','uw-2792','ozon','ultra','source')")
        self.c.execute("INSERT INTO events VALUES(1,'original','{}')")
        self.c.commit()
        self.refresh()
        first = self.rows()
        history_count = len(self.rows('canonical_projection_history'))
        stats = self.refresh()
        self.assertEqual(stats['changes'],0)
        self.assertEqual(self.rows(),first)
        self.assertEqual(len(self.rows('canonical_projection_history')),history_count)
        self.c.execute("UPDATE signals SET text='oz_laser_трн.01.110.0000.00.10',last_read_at='later' WHERE id=111")
        self.c.commit()
        self.refresh()
        self.assertEqual(len(self.rows()),1)
        self.assertEqual(len(self.rows('subjects')),1)
        self.assertEqual(len(self.rows('events')),1)
        removed = [r for r in self.rows('canonical_projection_history') if r['new_json'] is None]
        self.assertEqual(len(removed),1)
        self.assertEqual(json.loads(removed[0]['prior_json'])['internal_article'],'uw-2792')
        self.c.execute("UPDATE signals SET last_read_at='another observation'")
        self.c.commit()
        self.assertEqual(self.refresh()['changes'],0)

    def test_exact_scope_and_multiple_sku_are_ambiguous(self):
        with closing(sqlite3.connect(self.catalog)) as c, c:
            c.executemany('INSERT INTO product_listing VALUES(?,?,?,?,?,?,?)',[
                ('ozon','laser-old','55555',None,'UW-2792','Other',None),
                ('ozon','ultra','1158548040',None,'other','Duplicate SKU',None),
                ('ozon','ultra','66666',None,'uw-2792','Second SKU',None)])
        self.signal(16,'SIG-016','oz_ultra_uw-2792\noz_LASER_uw-2792')
        self.signal(2,'SIG-002','Товар (1158548040)')
        self.refresh()
        by = {r['raw_token']:r for r in self.rows()}
        self.assertEqual(by['oz_ultra_uw-2792']['resolution_state'],'ambiguous')
        self.assertIsNone(by['oz_ultra_uw-2792']['sku'])
        self.assertEqual(by['oz_LASER_uw-2792']['resolution_state'],'unresolved')
        self.assertEqual(by['(1158548040)']['resolution_state'],'ambiguous')
        self.assertIsNone(by['(1158548040)']['store_key'])


    def action(self, aid=42, sid: int | None=111, key='local-key', offer='ТРН.01.110.0000.00.10', market='ozon', cabinet='2', evidence=None, detail='9→0', status='updated'):
        self.c.execute('INSERT INTO actions VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                       (aid,sid,'manual:'+key,key,offer,market,cabinet,status,detail,None,'seen',json.dumps(evidence or {})))
        self.c.commit()

    def test_structured_action_unknowns_and_unmatched_preserved(self):
        self.signal(111,'SIG-016','oz_laser_трн.01.110.0000.00.10')
        job = 'eb9444bc-4a79-4aae-a13f-124fc8b469d7'
        self.action(evidence={'structured_details':{'sku':'1900145959','product_name':'Урна',
                    'stock_before':9,'stock_after':0,'unit':'шт','external_job_id':job,
                    'warehouse_id':23503865838000,'verification_at':'2026-11-16T15:53:00'}})
        self.action(aid=43,sid=None,offer='unknown',key='unmatched',detail='No quantity')
        self.refresh()
        rows = {r['action_id']:r for r in self.rows('canonical_action_items')}
        self.assertEqual(rows[42]['external_job_id'],job)
        self.assertEqual(rows[42]['sku'],'1900145959')
        self.assertEqual(rows[42]['store_key'],'laser')
        self.assertIsNotNone(rows[42]['subject_key'])
        self.assertEqual(json.loads(rows[42]['before_json'])['value'],9)
        self.assertEqual(json.loads(rows[42]['after_json'])['value'],0)
        self.assertEqual(rows[42]['verification_state'],'legacy_reported')
        self.assertIsNone(rows[42]['verified_at'])
        self.assertIsNone(rows[43]['external_job_id'])
        self.assertIsNone(rows[43]['after_json'])
        self.assertIsNone(rows[43]['subject_key'])
        self.assertEqual(len(self.rows('v_unified_signal_journal')),2)
        self.assertEqual(self.refresh()['changes'],0)
        self.assertEqual(self.rows('actions')[0]['job_id'],'local-key')


    def receipt_fixture(self, cabinet: int | str=2):
        job = 'eb9444bc-4a79-4aae-a13f-124fc8b469d7'
        key = 'sig016-111-oz2-urn-23503865838000'
        target = {'marketplace':'ozon','blockid':cabinet,'offer_id':'ТРН.01.110.0000.00.10','warehouse_id':23503865838000}
        return {'arguments':dict(target,request_key=key),'phase':'checked',
                'response':{'structuredContent':{'job_id':job,'request_key':key,'status':'accepted','target':target,'result':{'stock_confirmed':False}}},
                'verification':{
                    'marketplaces_stock_job_status':{'job_id':job,'request_key':key,'status':'confirmed','target':target,
                        'result':{'before':[{'exept_stock':0}],'after':[{'exept_stock':1}],
                                  'requested_stock':0,'stock_confirmed':True,'currently_matches':True}},
                    'marketplaces_stock_get':{'target':target,'cached_stocks':[{'present':9}],
                        'cache_is_live':False,'live_stock':{'stock':0,'warehouse_id':23503865838000},
                        'live_error':None,'live_checked_at':'2026-11-16T15:53:52.946502','timezone':'Europe/Moscow'}}}

    def test_receipt42_real_shape_verified_zero_not_exception_flags(self):
        self.signal(111,'SIG-016','oz_laser_трн.01.110.0000.00.10')
        self.action(key='sig016-111-oz2-urn-23503865838000',evidence={'evidence':'job_id=eb9444bc-4a79-4aae-a13f-124fc8b469d7; /do/not/read.json'})
        (self.receipts/'sig016-111-urn.json').write_text(json.dumps(self.receipt_fixture()))
        self.refresh()
        row = self.rows('canonical_action_items')[0]
        self.assertEqual(row['verification_state'],'verified')
        self.assertEqual(row['external_job_id'],'eb9444bc-4a79-4aae-a13f-124fc8b469d7')
        self.assertEqual(json.loads(row['before_json']),{'value':9,'basis':'reported'})
        self.assertEqual(json.loads(row['after_json']),{'value':0,'basis':'live_stock.stock'})
        self.assertEqual(row['verified_at'],'2026-11-16T12:53:52.946502+00:00')
        self.assertTrue(row['evidence_ref'].endswith('sig016-111-urn.json'))
        self.assertEqual(self.refresh()['changes'],0)
        self.assertEqual(self.rows('actions')[0]['status'],'updated')

    def test_explicit_local_operation_key_does_not_replace_external_request(self):
        self.signal(111,'SIG-016','oz_laser_трн.01.110.0000.00.10')
        self.action(key='local-worker-key')
        proof=self.receipt_fixture()
        proof['local_operation_key']='local-worker-key'
        (self.receipts/'auto-proof.json').write_text(json.dumps(proof))
        self.refresh()
        self.assertEqual(self.rows('canonical_action_items')[0]['verification_state'],'verified')
        proof['verification']['marketplaces_stock_job_status']['request_key']='wrong'
        (self.receipts/'auto-proof.json').write_text(json.dumps(proof))
        self.refresh()
        self.assertNotEqual(self.rows('canonical_action_items')[0]['verification_state'],'verified')

    def test_wrong_scope_receipt_not_attached(self):
        self.signal(111,'SIG-016','oz_laser_трн.01.110.0000.00.10')
        self.action(key='sig016-111-oz2-urn-23503865838000')
        (self.receipts/'wrong.json').write_text(json.dumps(self.receipt_fixture(cabinet='ultra')))
        self.refresh()
        row = self.rows('canonical_action_items')[0]
        self.assertEqual(row['verification_state'],'legacy_reported')
        self.assertIsNone(row['evidence_ref'])


    def test_view_export_columns_and_action_history(self):
        self.signal(111,'SIG-016','oz_laser_трн.01.110.0000.00.10\noz_ultra_uw-2792')
        self.action(aid=42,key='first')
        self.action(aid=43,key='second')
        self.refresh()
        columns = [r[1] for r in self.c.execute('PRAGMA table_info(v_unified_signal_journal)')]
        for name in ('received_at','status','detail','source_hash','evidence_json','occurred_at','source_key','legacy_job_id'):
            self.assertIn(name,columns)
        rows = self.rows('v_unified_signal_journal')
        self.assertEqual(len(rows),3)
        self.assertEqual({r['action_id'] for r in rows},{42,43,None})
        self.assertEqual({r['received_at'] for r in rows},{'2026-11-16'})


    def test_receipt_requires_independent_live_read_and_matching_job_target(self):
        self.signal(111,'SIG-016','oz_laser_трн.01.110.0000.00.10')
        self.action(key='sig016-111-oz2-urn-23503865838000',detail='Unknown stock')
        ref = self.receipts/'proof.json'
        fixtures = []
        for kind in ('no_live','wrong_warehouse','wrong_job','wrong_article','unconfirmed','no_checked_at','live_error'):
            proof = self.receipt_fixture()
            live = proof['verification']['marketplaces_stock_get']
            status = proof['verification']['marketplaces_stock_job_status']
            if kind == 'no_live':
                live.pop('live_stock')
            elif kind == 'wrong_warehouse':
                live['live_stock']['warehouse_id'] = 123
            elif kind == 'wrong_job':
                status['job_id'] = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'
            elif kind == 'wrong_article':
                live['target'] = dict(live['target'],offer_id='other')
            elif kind == 'unconfirmed':
                status['result']['stock_confirmed'] = False
            elif kind == 'no_checked_at':
                live.pop('live_checked_at')
            else:
                live['live_error'] = 'unavailable'
            fixtures.append((kind,proof))
        for kind,proof in fixtures:
            with self.subTest(kind=kind):
                ref.write_text(json.dumps(proof))
                self.refresh()
                row = self.rows('canonical_action_items')[0]
                self.assertEqual(row['verification_state'],'legacy_reported')
                self.assertIsNone(row['after_json'])
                self.assertIsNone(row['before_json'])
                self.assertIsNone(row['verified_at'])

    def test_file_failures_limits_and_symlinks_are_explicit(self):
        self.signal(1,'SIG-016','oz_ultra_uw-2792')
        path = self.receipts/'invalid.json'
        path.write_text('{')
        with self.assertRaisesRegex(ValueError,'Invalid receipt JSON'):
            self.refresh()
        self.assertFalse(self.c.in_transaction)
        path.unlink()
        path.symlink_to(self.catalog)
        with self.assertRaises(OSError):
            self.refresh()
        path.unlink()
        self.j.MAX_RECEIPT_BYTES = 16
        path.write_text(' '*17)
        with self.assertRaisesRegex(ValueError,'oversized'):
            self.refresh()
        self.assertEqual(self.c.execute("SELECT count(*) FROM sqlite_master WHERE name='canonical_subjects'").fetchone()[0],0)

    def test_no_source_writes_and_concurrent_source_edit_aborts(self):
        self.signal(111,'SIG-016','oz_ultra_uw-2792')
        statements = []
        self.c.set_trace_callback(statements.append)
        self.refresh()
        for table in ('signals','subjects','actions','events','feedback','authorizations'):
            writes = [s for s in statements if re.search(r'(?i)\b(?:INSERT(?: OR \w+)? INTO|UPDATE|DELETE FROM|ALTER TABLE|DROP TABLE)\s+'+table+r'\b',s)]
            self.assertEqual(writes,[])
        self.c.set_trace_callback(None)
        before = self.rows()
        original = self.j._catalog
        def edit_during_read(path):
            self.assertFalse(self.c.in_transaction)
            data = original(path)
            self.c.execute("UPDATE signals SET text='concurrent edit'")
            self.c.commit()
            return data
        self.j._catalog = edit_during_read
        with self.assertRaisesRegex(RuntimeError,'Concurrent source edit'):
            self.refresh()
        self.assertEqual(self.rows(),before)
        self.assertFalse(self.c.in_transaction)

    def test_refresh_rejects_uncommitted_caller_work(self):
        self.c.execute("INSERT INTO events VALUES(1,'caller','{}')")
        with self.assertRaisesRegex(ValueError,'Commit legacy sync'):
            self.refresh()
        self.assertTrue(self.c.in_transaction)
        self.c.rollback()


    def test_live_sku_conflict_cannot_verify_and_duplicate_receipts_are_ambiguous(self):
        self.signal(111,'SIG-016','oz_laser_трн.01.110.0000.00.10')
        self.action(key='sig016-111-oz2-urn-23503865838000')
        proof = self.receipt_fixture()
        proof['verification']['marketplaces_stock_get']['live_stock']['sku'] = 999999
        path = self.receipts/'proof.json'
        path.write_text(json.dumps(proof))
        self.refresh()
        self.assertEqual(self.rows('canonical_action_items')[0]['verification_state'],'legacy_reported')
        proof = self.receipt_fixture()
        path.write_text(json.dumps(proof))
        (self.receipts/'duplicate.json').write_text(json.dumps(proof))
        self.refresh()
        row = self.rows('canonical_action_items')[0]
        self.assertEqual(row['verification_state'],'legacy_reported')
        self.assertEqual(json.loads(row['evidence_json'])['receipt_matching_state'],'ambiguous')
        self.assertIsNone(row['evidence_ref'])


    def test_literal_legacy_subject_fallback_not_catalog_fanout_or_stale(self):
        self.signal(32,'SIG-032','Размеры артикула uw-2792 отличаются')
        for kind,value,market,store,origin in [
            ('internal_article','uw-2792','','','source'),
            ('internal_article','ТРН.01.110.0000.00.10','','','source'),
            ('sku','111111','ozon','other','product_listing')]:
            self.c.execute('INSERT INTO subjects VALUES(?,?,?,?,?,?)',(32,kind,value,market,store,origin))
        self.c.commit()
        self.refresh()
        row = self.rows()[0]
        self.assertEqual(len(self.rows()),1)
        self.assertEqual(row['raw_token'],'uw-2792')
        self.assertEqual(row['sku'],'1158548040')
        self.c.execute("UPDATE signals SET text='Размеры артикула uw-27923 отличаются'")
        self.c.commit()
        self.refresh()
        self.assertIsNone(self.rows()[0]['sku'])
        self.assertEqual(len(self.rows('subjects')),3)


    def test_unscoped_legacy_token_cannot_choose_first_store(self):
        self.signal(32,'SIG-032','Размеры для uw-2792')
        with closing(sqlite3.connect(self.catalog)) as c, c:
            c.execute('INSERT INTO product_listing VALUES(?,?,?,?,?,?,?)',('ozon','laser','123456',None,'uw-2792','Другой магазин',None))
        for store in ('ultra','laser'):
            self.c.execute('INSERT INTO subjects VALUES(?,?,?,?,?,?)',(32,'internal_article','uw-2792','ozon',store,'source'))
        self.c.commit()
        self.refresh()
        rows = self.rows()
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['resolution_state'],'ambiguous')
        self.assertIsNone(rows[0]['store_key'])
        self.assertIsNone(rows[0]['sku'])


    def test_offer_id_semantics_visibility_dimensions_and_price(self):
        self.signal(13,'SIG-013','oz_laser_1900145959_трн.01.110.0000.00.10_HIDDEN')
        self.signal(2,'SIG-002','Урна (1900145959)')
        self.action(aid=13,sid=13,offer='1900145959',key='sig013',detail='HIDDEN')
        self.action(aid=2,sid=2,offer='1900145959',key='price',detail='Orgobot done',evidence={'command_id':'command-123'})
        self.action(aid=32,sid=None,key='orphan-dimensions',detail='Размеры сохранены')
        self.c.execute("UPDATE actions SET source_key='direct:chat:message:None',job_id='eb9444bc-4a79-4aae-a13f-124fc8b469d7' WHERE id=32")
        self.c.commit()
        self.refresh()
        rows = {r['action_id']:r for r in self.rows('canonical_action_items')}
        self.assertEqual(rows[13]['operation_kind'],'visibility')
        self.assertEqual(rows[13]['sku'],'1900145959')
        self.assertEqual(rows[2]['operation_kind'],'price')
        self.assertEqual(rows[2]['external_command_id'],'command-123')
        self.assertIsNone(rows[2]['external_job_id'])
        self.assertEqual(rows[32]['operation_kind'],'dimensions')
        self.assertEqual(rows[32]['internal_article'],'ТРН.01.110.0000.00.10')
        self.assertEqual(rows[32]['sku'],'1900145959')
        self.assertIsNone(rows[32]['subject_key'])
        self.assertTrue(all(r['verification_state']=='legacy_reported' for r in rows.values()))


    def test_action_catalog_ambiguity_is_explicit_and_not_linked(self):
        self.signal(111,'SIG-016','oz_laser_трн.01.110.0000.00.10')
        with closing(sqlite3.connect(self.catalog)) as c, c:
            c.execute('INSERT INTO product_listing VALUES(?,?,?,?,?,?,?)',('ozon','laser','999999',None,'ТРН.01.110.0000.00.10','Second SKU',None))
        self.action()
        self.refresh()
        row = self.rows('canonical_action_items')[0]
        self.assertIsNone(row['sku'])
        self.assertIsNone(row['subject_key'])
        self.assertEqual(json.loads(row['evidence_json'])['resolution_state'],'ambiguous')


if __name__ == '__main__':
    unittest.main()

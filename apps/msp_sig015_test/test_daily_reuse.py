"""Daily reuse is a historical result, never a new stock observation."""
import copy,json,unittest
from typing import Any
from apps.msp_sig015_test import daily_reuse as reuse
from apps.msp_sig015_test import test_live as fixtures


def evidence() -> dict[str,Any]:
    return dict(rule_mode='LIVE',outcome_status='already_equal',result='would_journal',
        facts=['situation1'],original_positions=[dict(name='Товар')],catalog=dict(internal_article='EXACT.01'),
        actual=dict(company=dict(quantity=4,blockid=2),fbs=dict(quantity=2,warehouse_id=9,chrtID=None,checked_at='2026-11-20T13:00:00Z'),fbo=dict(quantity=0)),
        accounted={k:dict(quantity=q,assumed_zero=False) for k,q in [('company',4),('fbs',2),('fbo',0)]},
        final_action='Обнулённый остаток FBS в таблице не подтверждён: фактически 2 шт. Проверка: 20.11.2026 в 16:00 МСК.',
        google_journal=dict(state='confirmed'),exception_check=dict(verified=True,active=False,reason=''),errors={})


class FingerprintTests(unittest.TestCase):
    def test_equal_numeric_quantities_not_identifiers_are_canonical(self):
        a=evidence();b=copy.deepcopy(a);b['actual']['company']['quantity']=4.0
        self.assertEqual(reuse.signature(a),reuse.signature(b))

    def test_assumed_unknown_and_nonfinite_quantities_are_not_cacheable(self):
        for value in (None,True,float('nan'),float('inf')):
            a=evidence();a['actual']['fbo']['quantity']=value
            self.assertIsNone(reuse.signature(a))
        a=evidence();a['accounted']['fbo']['assumed_zero']=True
        self.assertIsNone(reuse.signature(a))
        del a['actual']['fbo'];self.assertIsNone(reuse.signature(a))

    def test_distribution_rows_targets_and_assumptions_are_business_facts(self):
        a=evidence();a['distribution_balance']=dict(state='complete',confirmed=True,company=4,allocated=4,difference=0,
            targets=[dict(marketplace='wb',blockid=1,product_id=99,offer_id_mp='EXACT.01')],
            rows=[dict(marketplace='wb',blockid=1,product_id=99,warehouse_id=9,chrtID=1,quantity=4,assumed_zero=False)])
        b=copy.deepcopy(a);b['distribution_balance']['rows'][0]['product_id']=100
        self.assertNotEqual(reuse.signature(a),reuse.signature(b))
        b=copy.deepcopy(a);b['distribution_balance']['targets'][0]['offer_id_mp']='EXACT.01/1'
        self.assertNotEqual(reuse.signature(a),reuse.signature(b))
        b=copy.deepcopy(a);b['distribution_balance']['has_assumptions']=True
        self.assertIsNone(reuse.signature(b))
        b=copy.deepcopy(a);b['distribution_balance']['rows'][0]['assumed_zero']=True
        self.assertIsNone(reuse.signature(b))

    def test_same_business_result_ignores_only_observation_dates(self):
        old=evidence();new=copy.deepcopy(old)
        new['actual']['fbs']['checked_at']='2026-11-21T06:00:00Z'
        new['final_action']=new['final_action'].replace('20.11.2026 в 16:00','21.11.2026 в 09:00')
        self.assertIsNotNone(reuse.signature(old))
        self.assertEqual(reuse.signature(old),reuse.signature(new))
        new['actual']['company']['quantity']=5
        self.assertNotEqual(reuse.signature(old),reuse.signature(new))

class ReuseTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.LiveTests();self.f.setUp();self.w=self.f.worker
        self.w.settings['daily_result_reuse']=True
        self.f.clock='2026-11-21T10:00:00Z'
        self.seed(1,'2026-11-20T13:00:00Z',evidence())
        self.seed(2,'2026-11-21T06:00:00Z',evidence())
        self.seed(3,'2026-11-21T09:00:00Z')
    def tearDown(self):self.f.tearDown()
    def seed(self,sid,at,e=None,sku='123',market='oz',store='laser'):
        db=self.f.f.db
        original=dict(db.execute('SELECT * FROM signals LIMIT 1').fetchone())
        original.update(id=sid,message_id=100+sid,received_at=at,first_read_at=at,last_read_at=at,
            text='Карточки с обнуленными остатками\n'+market+'_'+store+'_'+sku+'_Товар')
        db.execute('DELETE FROM signals WHERE id=?',(sid,))
        db.execute('INSERT INTO signals('+','.join(original)+') VALUES('+','.join('?' for _ in original)+')',list(original.values()))
        self.w.ingest(original)
        if e:
            db.execute("UPDATE sig015_test_items SET state='done',projected=1,evidence_json=?,completed_at=? WHERE signal_id=?",(json.dumps(e),at,sid))
            for dest in ('owner','discussion'):
                db.execute("INSERT OR REPLACE INTO sig015_test_outbox(outbox_key,signal_id,destination,part,text,state,verified_at) VALUES(?,?,?,1,'verified fixture','sent',?)",(f'anchor:{sid}:{dest}',sid,dest,at))
        db.commit();return original
    def source(self,sid=3):return dict(self.f.f.db.execute('SELECT * FROM signals WHERE id=?',(sid,)).fetchone())
    def item(self,sid=3):return dict(self.f.f.db.execute('SELECT * FROM sig015_test_items WHERE signal_id=?',(sid,)).fetchone())
    def test_complete_stage_anchor_reuses_but_partial_signal_never_does(self):
        from apps.msp_sig015_test import partial_batches as batches
        batches.schema(self.f.f.db)
        db = self.f.f.db
        db.execute('DELETE FROM sig015_test_outbox WHERE signal_id=2')
        db.execute("INSERT INTO sig015_result_batches VALUES('fixture-stage',2,1,'{}','[]',?)", (self.f.clock,))
        item = self.item(2)
        db.execute('INSERT INTO sig015_result_claims VALUES(?,?,?,?,?)', (item['item_key'], 'fixture-stage', item['completed_at'], item['evidence_json'], 'fixture'))
        for destination in ('owner', 'discussion'):
            db.execute('''INSERT INTO sig015_stage_outbox(outbox_key,signal_id,batch_id,destination,part,text,state,verified_at)
                VALUES(?,2,'fixture-stage',?,1,'fixture','sent',?)''', (destination, destination, self.f.clock))
        db.commit()
        self.assertTrue(reuse.apply(self.w, self.item(), self.source()))
        db.execute("UPDATE sig015_test_items SET state='pending',evidence_json=NULL,completed_at=NULL WHERE signal_id=3")
        db.execute('DELETE FROM sig015_live_operations WHERE signal_id=3')
        db.execute('''INSERT INTO sig015_test_items(item_key,signal_id,marketplace,store,sku,positions_json,state,projected)
            VALUES('other-human',2,'oz','laser','9999','[]','pending',0)''')
        db.commit()
        self.assertFalse(reuse.apply(self.w, self.item(), self.source()))

    def test_afternoon_reuses_two_actual_anchor_results_without_mcp_or_google(self):
        reuse.initialize(self.w)
        self.assertTrue(reuse.apply(self.w,self.item(),self.source()))
        item=self.item();e=json.loads(item['evidence_json'])
        self.assertEqual(item['state'],'done')
        self.assertEqual(e['daily_reuse']['morning_signal_id'],2)
        self.assertEqual(e['daily_reuse']['previous_signal_id'],1)
        self.assertEqual(e['source']['id'],3)
        self.assertEqual(e['actual']['fbs']['checked_at'],'2026-11-20T13:00:00Z')
        self.assertEqual(self.f.f.calls,[]);self.assertEqual(self.f.journal.rows,[])

    def test_worker_path_publishes_to_new_source_without_new_reads_or_journal(self):
        self.w.process_source(self.source())
        item=self.item();e=json.loads(item['evidence_json'] or '{}')
        self.assertIn('daily_reuse',e)
        self.assertEqual(self.f.f.calls,[]);self.assertEqual(self.f.journal.rows,[])
        self.assertEqual(len(self.f.f.sent),2)
        self.assertIn('повторная проверка не выполнялась',self.f.f.sent[-1]['text'])
        self.assertEqual(json.loads(self.f.f.sent[-1]['reply_parameters'])['message_id'],500)
        actions=self.f.f.db.execute('SELECT signal_id FROM actions').fetchall()
        self.assertTrue(actions);self.assertTrue(all(r[0]==3 for r in actions))

    def test_incomplete_or_uncertain_business_does_not_get_skipped(self):
        self.w.save(self.item(1),{'request_key':'previous-command'},'uncertain')
        self.assertFalse(reuse.apply(self.w,self.item(),self.source()))

    def test_index_does_not_hide_reopened_unfinished_morning(self):
        reuse.initialize(self.w)
        self.f.f.db.execute("UPDATE sig015_test_items SET state='pending' WHERE signal_id=2");self.f.f.db.commit()
        self.assertFalse(reuse.apply(self.w,self.item(),self.source()))

    def test_reopened_intermediate_is_not_hidden_by_old_index(self):
        self.seed(4,'2026-11-21T08:00:00Z',evidence());reuse.initialize(self.w)
        self.f.f.db.execute("UPDATE sig015_test_items SET state='pending' WHERE signal_id=4");self.f.f.db.commit()
        self.assertFalse(reuse.apply(self.w,self.item(),self.source()))

    def test_all_anchor_and_intermediate_deliveries_must_be_verified(self):
        self.seed(4,'2026-11-21T08:00:00Z',evidence())
        for sid in (1,2,4):
            for state in ('pending','sending','uncertain'):
                with self.subTest(sid=sid,state=state):
                    self.f.f.db.execute('DELETE FROM sig015_live_operations WHERE item_key=?',(self.item()['item_key'],))
                    self.f.f.db.execute("UPDATE sig015_test_items SET state='pending',evidence_json=NULL,completed_at=NULL WHERE signal_id=3")
                    self.f.f.db.execute("UPDATE sig015_test_outbox SET state=? WHERE signal_id=? AND destination='discussion'",(state,sid));self.f.f.db.commit()
                    self.assertFalse(reuse.apply(self.w,self.item(),self.source()))
                    self.f.f.db.execute("UPDATE sig015_test_outbox SET state='sent' WHERE signal_id=?",(sid,));self.f.f.db.commit()
        self.f.f.db.execute('DELETE FROM sig015_test_outbox WHERE signal_id=2');self.f.f.db.commit()
        self.assertFalse(reuse.apply(self.w,self.item(),self.source()))

    def test_latest_previous_signal_must_contain_exact_card(self):
        self.seed(4,'2026-11-20T14:00:00Z',evidence(),sku='999')
        self.assertFalse(reuse.apply(self.w,self.item(),self.source()))

    def test_actual_morning_not_later_success_is_anchor(self):
        self.f.f.db.execute("UPDATE sig015_test_items SET state='pending' WHERE signal_id=2");self.f.f.db.commit()
        self.seed(4,'2026-11-21T07:00:00Z',evidence())
        self.assertFalse(reuse.apply(self.w,self.item(),self.source()))

    def test_retention_really_removes_expired_index_rows_not_history(self):
        reuse.initialize(self.w)
        self.assertGreater(self.f.f.db.execute('SELECT count(*) FROM sig015_daily_result_index').fetchone()[0],0)
        self.f.clock='2026-11-25T10:00:00Z';reuse.refresh(self.w)
        self.assertEqual(self.f.f.db.execute('SELECT count(*) FROM sig015_daily_result_index').fetchone()[0],0)
        self.assertEqual(self.f.f.db.execute('SELECT count(*) FROM signals').fetchone()[0],3)

    def test_evening_reuses_original_morning_not_noon_copy(self):
        self.w.process_source(self.source());self.assertIn('daily_reuse',json.loads(self.item()['evidence_json']))
        self.seed(4,'2026-11-21T13:00:00Z');self.f.clock='2026-11-21T14:00:00Z'
        self.assertTrue(reuse.apply(self.w,self.item(4),self.source(4)))
        self.assertEqual(json.loads(self.item(4)['evidence_json'])['daily_reuse']['morning_signal_id'],2)

    def test_first_signal_of_next_msk_day_never_reuses(self):
        self.seed(4,'2026-11-21T21:00:01Z');self.f.clock='2026-11-21T21:01:00Z'
        self.assertFalse(reuse.apply(self.w,self.item(4),self.source(4)))

    def test_different_quantities_or_missing_or_failed_anchor_prevent_reuse(self):
        for field in ('quantity','missing','failed','journal','article','reason','reused'):
            with self.subTest(field=field):
                e=evidence()
                if field=='quantity':e['actual']['fbo']['quantity']=1
                if field=='failed':e['outcome_status']='failed'
                if field=='journal':e['google_journal']['state']='uncertain'
                if field=='article':e['catalog']['internal_article']='EXACT.01/1'
                if field=='reason':e['exception_check']['reason']='иная причина'
                if field=='reused':e['daily_reuse']={'new_measurement':False}
                self.f.f.db.execute('UPDATE sig015_test_items SET evidence_json=?,state=? WHERE signal_id=2',(json.dumps(e),'pending' if field=='missing' else 'done'));self.f.f.db.commit()
                self.assertFalse(reuse.apply(self.w,self.item(),self.source()))

    def test_exact_card_identity_not_shared_article(self):
        for sid,identity in enumerate([('124','oz','laser'),('123','wb','laser'),('123','oz','ultra')],5):
            with self.subTest(identity=identity):
                self.seed(sid,'2026-11-21T09:10:00Z',sku=identity[0],market=identity[1],store=identity[2])
                self.assertFalse(reuse.apply(self.w,self.item(sid),self.source(sid)))

    def test_started_operation_is_never_replaced(self):
        self.w.save(self.item(),{'before':evidence()},'checked')
        self.assertFalse(reuse.apply(self.w,self.item(),self.source()))
        self.assertEqual(self.w.load_operation(self.item()['item_key'])['state'],'checked')

    def test_retention_purges_only_index_and_preserves_business_history(self):
        self.seed(6,'2026-11-18T13:00:00Z',evidence());reuse.initialize(self.w)
        self.assertIsNone(self.f.f.db.execute('SELECT 1 FROM sig015_daily_result_index WHERE signal_id=6').fetchone())
        self.assertEqual(self.item(6)['state'],'done')
        self.assertIsNotNone(self.f.f.db.execute('SELECT 1 FROM signals WHERE id=6').fetchone())

    def test_later_changed_actual_result_invalidates_morning(self):
        e=evidence();e['actual']['company']['quantity']=6
        self.seed(4,'2026-11-21T08:00:00Z',e)
        self.assertFalse(reuse.apply(self.w,self.item(),self.source()))

if __name__=='__main__':unittest.main()

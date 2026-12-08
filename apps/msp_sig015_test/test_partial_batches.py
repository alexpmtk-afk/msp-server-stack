"""Offline stage delivery regression: completed cards never wait for humans."""
import copy
import json
import unittest
from contextlib import closing
from apps.msp_sig015_test import test_human_exception


class PartialBatchTests(unittest.TestCase):
    def setUp(self):
        self.h = test_human_exception.HumanExceptionTests()
        self.h.setUp()
        self.f = self.h.f
        self.w = self.f.worker
        self.w.settings['partial_human_batches'] = True
        self.w.settings['partial_human_cutoff'] = self.f.settings['live_cutoff']
        from apps.msp_sig015_test.partial_batches import schema
        schema(self.f.f.db)
        self.w.cycle()  # Real owner-question path, no final report yet.
        self.source = json.loads(self.f.f.db.execute('SELECT source_json FROM sig015_test_sources').fetchone()[0])

    def tearDown(self):
        self.h.tearDown()

    def complete_cards(self, count=9):
        waiting = dict(self.f.f.db.execute('SELECT * FROM sig015_test_items').fetchone())
        self.f.f.q = 2
        evidence = self.w.inspect(waiting, self.source)
        evidence['facts'] = ['situation2']
        self.f.f.q = 0
        for number in range(count):
            item = dict(waiting, item_key='fixture-completed:' + str(number), sku=str(9000 + number))
            self.f.f.db.execute('''INSERT INTO sig015_test_items
                (item_key,signal_id,marketplace,store,sku,positions_json,state,projected)
                VALUES(?,?,?,?,?,?,'pending',0)''',
                (item['item_key'], item['signal_id'], item['marketplace'], item['store'], item['sku'], '[]'))
            self.f.f.db.commit()
            self.w.finish(item, {}, copy.deepcopy(evidence), 'Проверено '+item['sku'], 'already_equal')
            self.w.project(self.f.f.db.execute('SELECT * FROM sig015_test_items WHERE item_key=?', (item['item_key'],)).fetchone())

    def test_nine_completed_delivered_while_one_human_stays_pending(self):
        self.complete_cards()
        self.w.process_source(self.source)
        reports = [x for x in self.f.f.sent if 'reply_markup' not in x]
        self.assertEqual(len(reports), 2, '9 done must be delivered to owner and exact original before human reply')
        self.assertIn('Ожидает решения человека', reports[0]['text'])
        self.assertEqual(len(self.f.journal.rows), 9)
        self.assertEqual(self.h.decision()['state'], 'waiting')
        self.assertEqual(self.f.removes, [])
        self.assertEqual(json.loads(reports[-1]['reply_parameters'])['message_id'], 500)


    def test_residual_no_only_is_reported_once_and_signal_becomes_complete(self):
        from apps.msp_sig015_test import partial_batches as batches
        self.complete_cards()
        self.w.process_source(self.source)
        self.assertFalse(batches.complete(self.f.f.db, self.source['id']))
        frozen = [tuple(x) for x in self.f.f.db.execute('SELECT * FROM sig015_result_claims')]
        self.assertTrue(self.h.click('n'))
        self.w.process_source(self.source)
        self.w.process_source(self.source)
        self.assertEqual(len(self.f.journal.rows), 10)
        self.assertEqual(len(self.f.f.sent), 5)
        self.assertIn('Решение принял человек', self.f.f.sent[-1]['text'])
        self.assertNotIn('9000', self.f.f.sent[-1]['text'])
        self.assertTrue(batches.complete(self.f.f.db, self.source['id']))
        self.assertTrue(all(x in [tuple(r) for r in self.f.f.db.execute('SELECT * FROM sig015_result_claims')] for x in frozen))
        self.assertEqual(self.f.f.db.execute('SELECT count(*) FROM sig015_test_outbox').fetchone()[0], 0)

    def test_residual_yes_keeps_existing_mutation_guards(self):
        self.complete_cards(1)
        self.w.process_source(self.source)
        self.h.click('y')
        self.w.process_source(self.source)
        self.w.process_source(self.source)
        self.assertEqual(len(self.f.removes), 1)
        self.assertEqual(len(self.f.journal.rows), 2)
        self.assertIn('появление FBS подтверждено', self.f.f.sent[-1]['text'])

    def test_technical_retry_still_blocks_partial_report(self):
        self.complete_cards(1)
        key = self.h.decision()['item_key']
        obj = self.w.load_operation(key)
        self.w.save(dict(self.f.f.db.execute('SELECT * FROM sig015_test_items WHERE item_key=?', (key,)).fetchone()), obj, 'reading')
        self.w.plan_report(self.source)
        from apps.msp_sig015_test.partial_batches import plan
        plan(self.w, self.source)
        self.assertEqual(self.f.f.db.execute('SELECT count(*) FROM sig015_result_batches').fetchone()[0], 0)

    def test_stage_claim_prevents_replanning_after_unknown_delivery(self):
        self.complete_cards(1)
        api = self.w.api
        def fail(method, args):
            if method == 'sendMessage' and 'reply_markup' not in args:
                raise TimeoutError('fixture send unknown')
            return api(method, args)
        self.w.api = fail
        self.w.process_source(self.source)
        self.w.api = api
        self.w.process_source(self.source)
        self.assertEqual(self.f.f.db.execute('SELECT count(*) FROM sig015_result_claims').fetchone()[0], 1)
        self.assertEqual(self.f.f.db.execute("SELECT count(*) FROM sig015_stage_outbox WHERE state='uncertain'").fetchone()[0], 2)
        self.assertEqual(len(self.f.f.sent), 1)

    def test_crash_sending_is_never_replayed_after_restart(self):
        from apps.msp_sig015_test.partial_batches import plan, deliver
        self.complete_cards(1)
        plan(self.w, self.source)
        self.f.f.db.execute("UPDATE sig015_stage_outbox SET state='sending' WHERE destination='owner'")
        self.f.f.db.commit()
        restarted = self.f.make()
        restarted.api = self.w.api
        deliver(restarted, self.source)
        self.assertEqual(len(self.f.f.sent), 2)  # Independent exact-original comment only.
        self.assertEqual(self.f.f.db.execute("SELECT state FROM sig015_stage_outbox WHERE destination='owner'").fetchone()[0], 'sending')

    def test_multiple_human_waits_and_clarification_stay_separate(self):
        from apps.msp_sig015_test.partial_batches import plan
        self.complete_cards(1)
        original = dict(self.f.f.db.execute('SELECT * FROM sig015_test_items WHERE state=\'pending\'').fetchone())
        other = dict(original, item_key='fixture-clarification', sku='9999')
        self.f.f.db.execute('''INSERT INTO sig015_test_items
            (item_key,signal_id,marketplace,store,sku,positions_json,state,projected)
            VALUES(?,?,?,?,?,?,'pending',0)''', (other['item_key'], 1, 'oz', 'laser', '9999', '[]'))
        self.f.f.db.commit()
        self.w.save(other, dict(reason='Уточните причину', updated_at=self.f.clock), 'waiting_clarification')
        plan(self.w, self.source)
        waits = json.loads(self.f.f.db.execute('SELECT waiting_json FROM sig015_result_batches').fetchone()[0])
        self.assertEqual({x['state'] for x in waits}, {'awaiting_human', 'waiting_clarification'})
        self.assertEqual(self.f.f.db.execute('SELECT count(*) FROM sig015_result_claims').fetchone()[0], 1)

    def test_multipart_all_parts_same_parent_and_immutable_text(self):
        from apps.msp_sig015_test.partial_batches import plan, deliver, complete
        self.complete_cards(2)
        self.w.report_chunks = lambda blocks, signal_id: ['part1', 'part2', 'part3']
        plan(self.w, self.source)
        deliver(self.w, self.source)
        self.assertEqual(self.f.f.db.execute('SELECT count(*) FROM sig015_stage_outbox').fetchone()[0], 6)
        self.assertEqual({r[0] for r in self.f.f.db.execute("SELECT parent_id FROM sig015_stage_outbox WHERE destination='discussion'")}, {500})
        self.assertFalse(complete(self.f.f.db, 1))
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            self.f.f.db.execute("UPDATE sig015_stage_outbox SET text='changed'")
        self.f.f.db.rollback()

    def test_journal_error_reported_truthfully_without_repeat(self):
        self.f.journal.state = 'uncertain'
        self.complete_cards(1)
        self.w.process_source(self.source)
        self.w.process_source(self.source)
        self.assertEqual(len(self.f.journal.rows), 1)
        self.assertIn('не подтверждена', self.f.f.sent[-1]['text'])

    def test_exact_original_missing_parent_waits_without_resending_owner(self):
        self.complete_cards(1)
        self.w.parent = lambda source: None
        self.w.process_source(self.source)
        self.assertEqual(len(self.f.f.sent), 2)
        self.w.parent = lambda source: 500
        self.w.process_source(self.source)
        self.assertEqual(len(self.f.f.sent), 3)
        self.assertEqual(json.loads(self.f.f.sent[-1]['reply_parameters'])['message_id'], 500)

    def test_partial_readback_failure_preserves_response_and_never_resends(self):
        self.complete_cards(1)
        api = self.w.api
        def fail(method, args):
            if method == 'editMessageText':
                raise TimeoutError('fixture readback lost')
            return api(method, args)
        self.w.api = fail
        self.w.process_source(self.source)
        self.w.api = api
        self.w.process_source(self.source)
        rows = self.f.f.db.execute('SELECT state,response_json,readback_json FROM sig015_stage_outbox').fetchall()
        self.assertTrue(all(x['state'] == 'uncertain' and x['response_json'] and not x['readback_json'] for x in rows))
        self.assertEqual(len(self.f.f.sent), 3)

    def test_ambiguous_human_choice_does_not_finish_or_duplicate_batches(self):
        self.complete_cards(1)
        self.w.process_source(self.source)
        self.assertFalse(self.h.click('clarification'))
        self.w.process_source(self.source)
        self.assertEqual(self.h.decision()['state'], 'waiting')
        self.assertEqual(len(self.f.f.sent), 3)
        self.assertEqual(len(self.f.journal.rows), 1)

    def test_original_parent_cannot_change_between_parts(self):
        from apps.msp_sig015_test.partial_batches import plan, deliver
        self.complete_cards(1)
        self.w.report_chunks = lambda blocks, signal_id: ['first', 'second']
        plan(self.w, self.source)
        calls = iter([500, 999])
        self.w.parent = lambda source: next(calls)
        deliver(self.w, self.source)
        parents = [json.loads(x['reply_parameters'])['message_id'] for x in self.f.f.sent if 'reply_parameters' in x]
        self.assertEqual(parents, [500])

    def test_migration_makes_verified_backup_and_preserves_history(self):
        import sqlite3
        import tempfile
        from pathlib import Path
        from contextlib import closing
        from apps.msp_sig015_test.partial_batches import migrate
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'registry.sqlite3'
            backup = Path(directory) / 'backup.sqlite3'
            with closing(sqlite3.connect(path)) as db:
                db.execute('CREATE TABLE history(value)')
                db.execute("INSERT INTO history VALUES('preserved')")
                db.commit()
            with self.assertRaises(FileNotFoundError):
                migrate(Path(directory) / 'missing.sqlite3', Path(directory) / 'missing-backup.sqlite3')
            migrate(path, backup)
            with closing(sqlite3.connect(backup)) as db:
                self.assertEqual(db.execute('SELECT * FROM history').fetchall(), [('preserved',)])
                self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='sig015_result_batches'").fetchone())
            with self.assertRaises(ValueError):
                migrate(path, backup)

    def test_partial_settings_require_explicit_boolean_cutoff_and_live(self):
        import tempfile
        from pathlib import Path
        from apps.msp_sig015_test import runtime
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.json'
            for extra in (dict(partial_human_batches='true'), dict(partial_human_batches=True, partial_human_cutoff=None),
                          dict(partial_human_batches=True, partial_human_cutoff='2020-01-01T00:00:00Z')):
                path.write_text(json.dumps(dict(self.f.settings, **extra)))
                with self.assertRaises(ValueError):
                    runtime.settings_for(path)

    def test_mcp_five_failures_after_partial_do_not_recreate_legacy_report(self):
        from apps.msp_sig015_test import connection_retry as gate
        self.complete_cards(1)
        self.w.process_source(self.source)
        self.h.click('n')
        self.w.settings['mcp_failure_retry'] = True
        def fail(name, args):
            raise TimeoutError('fixture connection unavailable')
        self.w.mcp = fail
        for minute in (1, 4, 7, 10, 13):
            self.f.clock = f'2026-11-18T21:{minute:02d}:00Z'
            gate.run(self.w, self.source, lambda: self.w.process_source(self.source))
        self.assertEqual(self.f.f.db.execute('SELECT count(*) FROM sig015_test_outbox').fetchone()[0], 0)
        self.assertEqual(self.f.f.db.execute('SELECT count(*) FROM sig015_result_claims').fetchone()[0], 2)
        self.assertIn('после 5 проверок', self.f.f.sent[-1]['text'])
        self.assertEqual(self.f.f.sent[-1]['text'].count('Сигнал: Карточки с обнуленными остатками'), 1)
        self.assertNotIn('9000', self.f.f.sent[-1]['text'])

    def test_new_residual_answer_can_continue_after_prior_mcp_episode(self):
        from apps.msp_sig015_test import connection_retry as gate
        self.complete_cards(1)
        self.w.process_source(self.source)
        gate.schema(self.f.f.db)
        gate.failed(self.w, self.source, 'stocks_1c', {}, TimeoutError(), self.f.clock)
        self.f.f.db.execute("UPDATE sig015_mcp_gate SET state='exhausted',attempt=5 WHERE signal_id=1")
        self.f.f.db.commit()
        self.h.click('n')
        self.assertTrue(gate.due_probe(self.w, self.source, self.w.mcp))
        self.w.process_source(self.source)
        self.assertEqual(len(self.f.journal.rows), 2)
        self.assertEqual(self.h.decision()['state'], 'done')

    def test_existing_stage_never_falls_back_to_legacy_when_flag_disabled(self):
        self.complete_cards(1)
        self.w.process_source(self.source)
        self.w.settings['partial_human_batches'] = False
        self.h.click('n')
        self.w.process_source(self.source)
        self.assertEqual(self.f.f.db.execute('SELECT count(*) FROM sig015_test_outbox').fetchone()[0], 0)
        self.assertEqual(len(self.f.f.sent), 5)
        self.assertNotIn('9000', self.f.f.sent[-1]['text'])

    def test_installer_pins_deployed_base_not_previous_release_commit(self):
        import runpy
        from pathlib import Path
        path = Path(__file__).resolve().parents[2] / 'scripts/deploy/install_sig015_partial_batches.py'
        module = runpy.run_path(str(path))
        self.assertEqual(module.get('BASELINE'), '11cc86acbfeefc36c466810483ea02b98ddde6e6')

    def test_concurrent_planners_reserve_only_one_batch(self):
        import concurrent.futures
        import sqlite3
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from apps.msp_sig015_test.partial_batches import plan
        self.complete_cards(9)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'fixture.sqlite3'
            with closing(sqlite3.connect(path)) as dest:
                self.f.f.db.backup(dest)
            def run(_):
                db = sqlite3.connect(path, timeout=10)
                db.row_factory = sqlite3.Row
                def load(key):
                    row = db.execute('SELECT state,payload_json FROM sig015_live_operations WHERE item_key=?', (key,)).fetchone()
                    return dict(json.loads(row['payload_json']), state=row['state']) if row else None
                w = SimpleNamespace(db=db, load_operation=load, detail=self.w.detail,
                    report_chunks=self.w.report_chunks, registry=self.w.registry, clock=self.w.clock)
                try:plan(w, self.source)
                finally:db.close()
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(run, range(2)))
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM sig015_result_batches').fetchone()[0], 1)
                self.assertEqual(db.execute('SELECT count(*) FROM sig015_result_claims').fetchone()[0], 9)


if __name__ == '__main__':
    unittest.main()

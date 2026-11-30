"""Hermetic advertising acceptance tests: temporary SQLite only."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
import sys

ROOT = Path(__file__).parent

def engine():
    path = ROOT / 'engine.py'
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location('advertising_test_engine', path)
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)
    return m

class Parsing(unittest.TestCase):
    def test_exact_heading_compact_campaigns_not_sku(self):
        e = engine()
        self.assertIsNotNone(e, 'Advertising engine is not implemented')
        self.assertEqual(e.parse('⚠️ Превышен расход по РК:\n35442085_4915.65\n21_0,31\n@owner\nhttps://docs.google.com/123'), ('SIG-021', [35442085, 21]))
        self.assertEqual(e.parse('Аномально высокий ДРР\n21_0.3'), ('SIG-022', [21]))
        self.assertEqual(e.parse('⚠️ Превышен расход по РК: https://docs.google.com/x @owner\n21_4000'), ('SIG-021', [21]))
        self.assertIsNone(e.parse('Обсудим Превышен расход по РК\n21_0.3'))
        with self.assertRaisesRegex(ValueError, 'Wildberries'):
            e.parse('Превышен расход по РК\nРК oz\n21_4000')
        with self.assertRaises(ValueError):
            e.parse('Превышен расход по РК\n9223372036854775808_3')

class Workflow(unittest.TestCase):
    def setUp(self):
        self.e = engine()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / 'registry.sqlite3'

    def make(self, pause=None):
        e = self.e
        self.assertTrue(hasattr(e, 'Store'), 'Durable workflow is not implemented')
        e.Store.initialize(self.db)
        self.google = Google(e)
        self.sent = []
        self.pauses = []
        def pause_fn(cid):
            self.pauses.append(cid)
            return pause(cid) if pause else {'campaign_id': cid, 'status': 'paused', 'blockid': 7}
        def api(method, args):
            if method == 'sendMessage':
                self.sent.append(dict(args))
                self.assertTrue(e.Store(self.db).effect_states(), 'Claim must be committed before sending')
                return {'message_id': len(self.sent), 'chat': {'id': args['chat_id']}, 'text': args['text'], 'reply_to_message': {'message_id': args.get('reply_to_message_id')}}
            return {'message_id': args['message_id'], 'chat': {'id': args['chat_id']}, 'text': args['text']}
        config = {'cutoff_at': '2026-11-30T00:00:00+00:00', 'cutoff_message_id': 10}
        self.runtime = e.Runtime(e.Store(self.db), self.google, pause_fn, api, lambda post: 500 + post, config)
        return self.runtime

    def source(self, mid=11, code='SIG-021', ids='21_4000'):
        return {'chat_id': self.e.CHANNEL, 'message_id': mid, 'date_utc': '2026-11-30T09:00:00+00:00', 'text': self.e.TITLES[code] + ':\n' + ids}

    def test_pause_then_exact_status_then_both_same_results(self):
        r = self.make()
        self.assertTrue(r.admit(self.source()))
        r.tick()
        self.assertEqual(self.pauses, [21])
        self.assertEqual(self.google.writes, [21])
        self.assertEqual(self.google.row['status'], self.e.PAUSED)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[0]['text'], self.sent[1]['text'])
        self.assertTrue(self.sent[0]['text'].startswith('Сигнал: Превышен расход по РК'))
        self.assertIn('Заказы, сумма по таблице: 12000', self.sent[0]['text'])
        self.assertEqual(self.sent[1]['reply_to_message_id'], 511)
        r.tick()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.pauses, [21])
        self.assertEqual(len(r.store.items()), 1)
        self.assertEqual(r.store.items()[0]['business_state'], 'paused')
        import json
        self.assertEqual(json.loads(r.store.items()[0]['result_json'])['google_readback_at'], self.google.row['observed_at'])

    def test_comma_separated_payload(self):
        self.assertEqual(self.e.parse('🚨 Аномально высокий ДРР\nРК wb \n38916873_0.48, 41935471_0.65\n@owner'), ('SIG-022', [38916873, 41935471]))

    def test_thresholds_strict_and_error_not_text(self):
        r = self.make()
        for code, spend, drr, error, expected in [
            ('SIG-021', 3000, .3, None, False), ('SIG-021', 3001, .1, None, False),
            ('SIG-021', 3001, .11, None, True), ('SIG-021', 2000, None, {'type': 'DIVIDE_BY_ZERO'}, False),
            ('SIG-021', 2001, None, {'type': 'DIVIDE_BY_ZERO'}, True),
            ('SIG-021', 4000, 'Ошибка!', None, False), ('SIG-021', 4000, None, None, False),
            ('SIG-022', 1000, .3, None, False), ('SIG-022', 1001, .25, None, False),
            ('SIG-022', 1001, .251, None, True), ('SIG-022', 1001, None, {'type': 'N_A'}, False),
        ]:
            with self.subTest(code=code, spend=spend, drr=drr, error=error):
                row = dict(self.google.row, spend=spend, drr=drr, drr_error=error)
                self.assertEqual(self.e.applicable(code, row), expected)
        self.google.row['spend'] = 100
        r.admit(self.source()); r.tick()
        self.assertEqual(self.pauses, [])
        self.assertEqual(self.google.writes, [])
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(r.store.items()[0]['business_state'], 'skipped')

    def test_unknown_pause_no_google_and_cross_signal_no_replay(self):
        r = self.make(lambda cid: {'campaign_id': cid, 'status': 'unknown', 'detail': 'WB timeout', 'http_code': 504})
        r.admit(self.source()); r.tick()
        r.admit(self.source(12, 'SIG-022')); r.tick()
        self.assertEqual(self.pauses, [21])
        self.assertEqual(self.google.writes, [])
        self.assertEqual([i['business_state'] for i in r.store.items()], ['unknown', 'unknown'])
        self.assertEqual(len(self.sent), 4)

    def test_cross_signal_success_dedup_and_verified_reactivation(self):
        r = self.make()
        r.admit(self.source()); r.tick()
        r.admit(self.source(12, 'SIG-022')); r.tick()
        self.assertEqual(self.pauses, [21])
        self.assertEqual(len(r.store.rows('SELECT * FROM advertising_episodes')), 1)
        self.google.row['status'] = 'активна'
        s = self.source(13)
        s['date_utc'] = '2099-01-01T00:00:00+00:00'
        r.admit(s); r.tick()
        self.assertEqual(self.pauses, [21, 21])
        self.assertEqual(len(r.store.rows('SELECT * FROM advertising_episodes')), 2)

    def test_crash_after_sender_claim_is_unknown_not_replayed(self):
        r = self.make()
        def crash(cid):
            raise KeyboardInterrupt('simulated hard exit')
        r.pause = crash
        r.admit(self.source())
        with self.assertRaises(KeyboardInterrupt):
            r.tick()
        r.pause = lambda cid: self.fail('Must not replay after possible send')
        r.tick()
        self.assertEqual(r.store.items()[0]['business_state'], 'unknown')
        self.assertEqual(self.google.writes, [])
        self.assertEqual(len(self.sent), 2)

    def test_sheet_failure_reports_without_fabricated_metrics(self):
        r = self.make()
        def fail(cid):
            raise ValueError('Duplicate ID РК')
        self.google.snapshot = fail
        r.admit(self.source()); r.tick()
        self.assertEqual(self.pauses, [])
        self.assertEqual(len(self.sent), 2)
        self.assertIn('Duplicate ID РК', self.sent[0]['text'])
        self.assertIn('не установлены', self.sent[0]['text'])

    def test_pause_rejection_unchanged_and_block_mismatch(self):
        for response in [{'status': 'unchanged', 'http_code': 422}, {'status': 'failed', 'http_code': 404}, {'status': 'paused', 'campaign_id': 21, 'blockid': 99}]:
            with self.subTest(response=response):
                r = self.make(lambda cid: response)
                r.admit(self.source()); r.tick()
                self.assertEqual(self.google.writes, [])
                self.assertEqual(len(self.sent), 2)
                self.assertIn(r.store.items()[0]['business_state'], ('failed', 'unchanged', 'unknown'))
                self.temp.cleanup(); self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
                self.db = Path(self.temp.name) / 'registry.sqlite3'

    def test_delivery_failure_does_not_downgrade_business_or_block_comment(self):
        r = self.make()
        original = r.transport
        def broken(method, args):
            if args['chat_id'] == self.e.OWNER_CHAT:
                raise RuntimeError('Telegram outcome unconfirmed')
            return original(method, args)
        r.transport = broken
        r.admit(self.source()); r.tick(); r.tick()
        self.assertEqual(r.store.items()[0]['business_state'], 'paused')
        self.assertEqual(self.pauses, [21])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]['chat_id'], self.e.DISCUSSION_CHAT)
        owner = [x for x in r.store.effect_states() if x['key'].startswith('owner:')][0]
        self.assertEqual(owner['state'], 'unknown')

    def test_google_unknown_write_readback_no_replay(self):
        r = self.make()
        def uncertain(cid, snapshot):
            self.google.writes.append(cid)
            raise TimeoutError('Google send uncertain')
        self.google.apply = uncertain
        r.admit(self.source()); r.tick(); r.tick()
        self.assertEqual(self.pauses, [21])
        self.assertEqual(self.google.writes, [21])
        self.assertEqual(r.store.items()[0]['business_state'], 'paused')
        self.assertIn('Google не подтверждён', self.sent[0]['text'])

    def test_cutoff_both_and_foreign_chat(self):
        r = self.make()
        self.assertFalse(r.admit(self.source(10)))
        s = self.source(); s['date_utc'] = '2026-11-29T23:59:00Z'
        self.assertFalse(r.admit(s))
        s = self.source(); s['chat_id'] = 123
        self.assertFalse(r.admit(s))
        self.assertEqual(r.store.items(), [])

    def test_large_group_split_same_original_comment_and_registry_projection(self):
        r = self.make()
        projected = []
        class Bridge:
            def project(self, source, item):
                projected.append(item['campaign_id'])
        r.bridge = Bridge()
        r.admit(self.source(ids='\n'.join(str(i) + '_4000' for i in range(21, 51))))
        r.tick()
        owners = [m['text'] for m in self.sent if m['chat_id'] == self.e.OWNER_CHAT]
        comments = [m['text'] for m in self.sent if m['chat_id'] == self.e.DISCUSSION_CHAT]
        self.assertGreater(len(owners), 1)
        self.assertEqual(owners, comments)
        self.assertTrue(all(len(x.encode('utf-16-le')) // 2 < 4096 for x in owners))
        self.assertEqual(set(projected), set(range(21,51)))

    def test_recovery_revalidates_before_unsent_episode(self):
        r = self.make()
        r.admit(self.source())
        import json
        with r.store.connect() as c:
            c.execute('INSERT INTO advertising_episodes(campaign_id,snapshot_json,created_at) VALUES(?,?,?)', (21, json.dumps(self.google.row), self.e.now()))
            c.execute('UPDATE advertising_items SET episode_id=last_insert_rowid()')
        self.google.row['spend'] = 100
        r.tick()
        self.assertEqual(self.pauses, [])
        self.assertEqual(r.store.items()[0]['business_state'], 'skipped')

    def test_restart_google_marker_plus_read_error_preserves_confirmed_pause(self):
        r = self.make()
        r.admit(self.source())
        import json
        with r.store.connect() as c:
            c.execute('INSERT INTO advertising_episodes(campaign_id,snapshot_json,created_at,pause_state) VALUES(?,?,?,?)', (21, json.dumps(self.google.row), self.e.now(), 'paused'))
            c.execute('UPDATE advertising_items SET episode_id=last_insert_rowid()')
        r.store.claim('pause:1','mcp_pause')
        r.store.receipt('pause:1','done',{'status':'paused','campaign_id':21,'blockid':7})
        r.store.claim('google:1','google_status')
        self.google.snapshot = lambda cid: (_ for _ in ()).throw(TimeoutError('Read failed'))
        r.tick()
        self.assertEqual(r.store.items()[0]['business_state'], 'paused')
        self.assertEqual(self.google.writes, [])
        self.assertEqual(self.pauses, [])

    def test_later_read_failure_preserves_completed_proof_and_allows_new_pause(self):
        import json
        r = self.make()
        r.admit(self.source()); r.tick()
        completed = r.store.rows('SELECT * FROM advertising_episodes')[0]
        self.assertEqual(completed['inactive_verified'], 1)
        snapshot = self.google.snapshot
        self.google.snapshot = lambda cid: (_ for _ in ()).throw(TimeoutError('Later source read failed'))
        r.admit(self.source(12, 'SIG-022')); r.tick()
        self.assertEqual(r.store.rows('SELECT * FROM advertising_episodes'), [completed])
        failed = r.store.items()[1]
        self.assertEqual(failed['business_state'], 'failed')
        self.assertIsNone(failed['episode_id'])
        self.assertEqual(json.loads(failed['result_json'])['error']['error_type'], 'TimeoutError')
        self.google.snapshot = snapshot
        self.google.row['status'] = 'активна'
        fresh = self.source(13)
        fresh['date_utc'] = '2099-01-01T00:00:00+00:00'
        r.admit(fresh); r.tick()
        self.assertEqual(self.pauses, [21, 21])
        self.assertEqual(self.google.writes, [21, 21])
        episodes = r.store.rows('SELECT * FROM advertising_episodes ORDER BY id')
        self.assertEqual(len(episodes), 2)
        self.assertEqual(episodes[0], completed)
        self.assertNotEqual(r.store.items()[2]['episode_id'], completed['id'])

    def test_read_failure_does_not_recover_unlinked_incomplete_episode(self):
        import json
        r = self.make()
        r.admit(self.source())
        with r.store.connect() as c:
            c.execute('INSERT INTO advertising_episodes(campaign_id,snapshot_json,created_at) VALUES(?,?,?)', (21, json.dumps(self.google.row), self.e.now()))
        r.store.claim('pause:1', 'mcp_pause')
        r.store.receipt('pause:1', 'done', {'status': 'paused', 'campaign_id': 21, 'blockid': 7})
        before = r.store.rows('SELECT * FROM advertising_episodes')
        self.google.snapshot = lambda cid: (_ for _ in ()).throw(TimeoutError('Read failed'))
        r.tick()
        self.assertEqual(r.store.rows('SELECT * FROM advertising_episodes'), before)
        self.assertEqual(r.store.items()[0]['business_state'], 'failed')
        self.assertIsNone(r.store.items()[0]['episode_id'])
        self.assertEqual(self.pauses, [])
        self.assertEqual(self.google.writes, [])

    def test_read_failure_does_not_recover_unconfirmed_pause_identity(self):
        import json
        for response in ({'status': 'paused', 'campaign_id': 21, 'blockid': 99},
                         {'status': 'paused', 'campaign_id': 22, 'blockid': 7},
                         {'status': 'paused', 'campaign_id': 21.0, 'blockid': 7},
                         {'status': 'unknown', 'campaign_id': 21, 'blockid': 7}):
            with self.subTest(response=response), tempfile.TemporaryDirectory() as directory:
                self.db = Path(directory)/'registry.sqlite3'
                r = self.make()
                r.admit(self.source())
                with r.store.connect() as c:
                    c.execute('INSERT INTO advertising_episodes(campaign_id,snapshot_json,created_at) VALUES(?,?,?)', (21, json.dumps(self.google.row), self.e.now()))
                    c.execute('UPDATE advertising_items SET episode_id=last_insert_rowid()')
                r.store.claim('pause:1', 'mcp_pause')
                r.store.receipt('pause:1', 'done', response)
                before = r.store.rows('SELECT * FROM advertising_episodes')
                self.google.snapshot = lambda cid: (_ for _ in ()).throw(TimeoutError('Read failed'))
                r.tick()
                self.assertEqual(r.store.rows('SELECT * FROM advertising_episodes'), before)
                self.assertEqual(r.store.items()[0]['business_state'], 'failed')
                self.assertEqual(self.pauses, [])
                self.assertEqual(self.google.writes, [])

    def test_every_effect_attempt_receipt_history_is_append_only(self):
        r = self.make()
        r.admit(self.source()); r.tick()
        history = r.store.rows("SELECT * FROM advertising_history WHERE stage='effect_receipt'")
        self.assertGreaterEqual(len(history), 7)
        self.assertEqual(len(r.store.rows("SELECT * FROM advertising_history WHERE stage='effect_claim'")), 4)

    def test_rejected_campaign_input_has_honest_both_destinations_no_fake_item(self):
        r = self.make()
        source = self.source(ids='9223372036854775808_4000')
        self.assertTrue(r.admit(source))
        r.tick()
        self.assertEqual(r.store.items(), [])
        self.assertEqual(self.pauses, [])
        self.assertEqual(len(self.sent), 2)
        self.assertIn('ID РК', self.sent[0]['text'])

    def test_unknown_metric_is_not_reported_as_confirmed_threshold_clear(self):
        r = self.make()
        self.google.row['drr'] = 'Ошибка!'
        r.admit(self.source()); r.tick()
        self.assertEqual(self.pauses, [])
        self.assertIn('ДРР не подтверждён', self.sent[0]['text'])

    def test_structured_read_errors_keep_http_and_raw_separate(self):
        r = self.make()
        class ReadError(RuntimeError):
            http_code = 403
            raw = {'status':'PERMISSION_DENIED'}
        def denied(cid): raise ReadError('Google HTTP 403')
        self.google.snapshot = denied
        r.admit(self.source()); r.tick()
        import json
        error = json.loads(r.store.items()[0]['result_json'])['error']
        self.assertEqual(error['http_code'], 403)
        self.assertEqual(error['raw'], {'status':'PERMISSION_DENIED'})

class Google:
    def __init__(self, e):
        self.e = e
        self.row = {'campaign_id': 21, 'expected_blockid': 7, 'status': 'активна', 'cabinet': 'Лазермастер', 'spend': 4000, 'orders_sum': 12000, 'drr': .3, 'drr_error': None, 'drr_formula': '=K2/L2', 'observed_at': '2026-11-30T09:01:00+00:00', 'row': 2, 'status_column': 4}
        self.writes = []
    def snapshot(self, cid):
        return dict(self.row, campaign_id=cid)
    def apply(self, cid, snapshot):
        self.writes.append(cid)
        self.row['status'] = self.e.PAUSED
        return {'updated': True}

if __name__ == '__main__':
    unittest.main()

"""Offline daily tracer bullets; no production DB or network transports."""
import importlib.util
import sys
import unittest
import tempfile
import copy
import json
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent


def load_daily():
    path = ROOT / 'daily.py'
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location('advertising_daily_test', path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class Calendar(unittest.TestCase):
    def test_target_is_month_of_yesterday_in_moscow(self):
        daily = load_daily()
        self.assertIsNotNone(daily, 'daily core is not implemented')
        for stamp, expected in [
            ('2026-12-01T09:45:00+03:00', (2026, 11)),
            ('2026-12-02T09:45:00+03:00', (2026, 12)),
            ('2027-01-01T09:45:00+03:00', (2026, 12)),
            ('2024-03-01T09:45:00+03:00', (2024, 2)),
            ('2024-02-29T09:45:00+03:00', (2024, 2)),
            ('2026-11-30T22:00:00+00:00', (2026, 11)),
        ]:
            with self.subTest(stamp=stamp):
                self.assertEqual(daily.target_month(datetime.fromisoformat(stamp)), expected)
        with self.assertRaises(ValueError):
            daily.target_month(datetime(2026, 12, 1))


class Classification(unittest.TestCase):
    def test_negative_or_zero_order_base_is_not_acceptable(self):
        daily=load_daily()
        assert daily is not None
        base=dict(campaign_id=21,cabinet='LM',expected_blockid=2,status='активна',spend=4000,drr=.3,orders_sum=10000)
        for change in (dict(spend=-1),dict(drr=-.1),dict(orders_sum=0),dict(orders_sum=-100)):
            self.assertEqual(daily.classify(dict(base,**change))['assessment'],'excluded')

    def test_strict_numeric_conjunctions_and_incomplete_data(self):
        daily = load_daily()
        self.assertTrue(hasattr(daily, 'classify'), 'classification missing')
        base = dict(campaign_id=21, cabinet='LM', expected_blockid=2,
                    status='активна', spend=4000, drr=.3, orders_sum=10000)
        for drr, spend, codes in [(.1, 4000, []), (.10001, 3000, []),
                                  (.10001, 3000.01, ['SIG-021']),
                                  (.25, 1001, []), (.25001, 1000, []),
                                  (.25001, 1000.01, ['SIG-022']),
                                  (.3, 4000, ['SIG-021', 'SIG-022']),
                                  (.01, 100000, [])]:
            result = daily.classify(dict(base, drr=drr, spend=spend))
            self.assertEqual(result['trigger_codes'], codes)
            self.assertEqual(result['assessment'], 'triggered' if codes else 'acceptable')
        for status in ['активна, без ФБО', 'отключена временно', 'отключена',
                       'приостановлена, ожидает ФБО']:
            self.assertEqual(daily.classify(dict(base, status=status))['trigger_codes'],
                             ['SIG-021', 'SIG-022'])
        for change in [dict(drr=None), dict(drr='Ошибка!'), dict(drr=True),
                       dict(drr=float('nan')), dict(drr=float('inf')),
                       dict(drr_error={'type': 'DIVIDE_BY_ZERO'}), dict(spend=None),
                       dict(orders_sum=None), dict(cabinet=None),
                       dict(expected_blockid=None), dict(campaign_id=True),
                       dict(status=None), dict(error='row unavailable')]:
            with self.subTest(change=change):
                result = daily.classify(dict(base, **change))
                self.assertEqual(result['assessment'], 'excluded')
                self.assertEqual(result['trigger_codes'], [])
                self.assertTrue(result['reason'])


def row(cid=21, **changes):
    return dict(dict(campaign_id=cid, cabinet='LM', expected_blockid=2,
                     status='активна', spend=4000, drr=.3, orders_sum=10000,
                     observed_at='2026-12-01T09:45:00+03:00', raw_cells={'M': 'raw'}), **changes)


class Google:
    def __init__(self, rows):
        self.rows = copy.deepcopy(rows)
        self.calls = []

    def prepare_period(self, month, store, run_key):
        self.calls.append(('prepare', month, run_key))
        return {'month': list(month), 'verified': True}

    def inventory(self):
        self.calls.append(('inventory',))
        return copy.deepcopy(self.rows)

    def snapshot(self, cid):
        self.calls.append(('snapshot', cid))
        return copy.deepcopy(next(s for s in self.rows if s['campaign_id'] == cid))

    def apply(self, cid, expected):
        self.calls.append(('apply', cid))
        for snapshot in self.rows:
            if snapshot['campaign_id'] == cid:
                snapshot['status'] = 'отключена временно'
        return {'updated': True}


class Worker(unittest.TestCase):
    def setUp(self):
        self.daily = load_daily()
        self.assertTrue(hasattr(self.daily, 'DailyWorker'), 'daily worker missing')
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'shared.sqlite3'
        self.daily.e.Store.initialize(self.path)
        self.daily.initialize(self.path)
        self.store = self.daily.e.Store(self.path)
        self.config = dict(enabled=True, mode='live', cutoff_at='2026-11-30T00:00:00Z',
                           cutoff_message_id=3028)
        self.stamp = datetime.fromisoformat('2026-12-01T09:45:00+03:00')
        self.pauses = []

    def pause(self, cid):
        self.pauses.append(cid)
        return dict(status='paused', campaign_id=cid, blockid=2)

    def worker(self, google):
        return self.daily.DailyWorker(self.store, google, self.pause, self.config,
                                      clock=lambda: self.stamp,
                                      transport=lambda *a: self.fail('no daily Telegram'))

    def observations(self):
        return self.store.rows('SELECT * FROM advertising_daily_observations ORDER BY day,campaign_id')

    def test_confirmed_pause_google_period_failure_never_repeats_pause(self):
        google = Google([row()])
        def fail(cid, expected):
            raise ValueError('import month changed before status write')
        google.apply = fail
        self.worker(google).run()
        original = self.store.rows('SELECT * FROM advertising_episodes')
        result = json.loads(self.observations()[0]['result_json'])
        self.assertEqual(result['status'], 'paused')
        self.assertFalse(result['google_verified'])
        self.assertIn('import month changed', result['google_error']['detail'])
        receipts = self.store.effect_states()
        self.stamp = datetime.fromisoformat('2026-12-02T09:45:00+03:00')
        self.worker(google).run()
        self.assertEqual(self.pauses, [21])
        self.assertEqual(self.store.rows('SELECT * FROM advertising_episodes'), original)
        self.assertEqual(self.store.effect_states(), receipts)

    def test_confirmed_episode_survives_later_read_error_and_allows_verified_reactivation(self):
        from datetime import timedelta
        google = Google([row()])
        self.worker(google).run()
        original = self.store.rows('SELECT * FROM advertising_episodes')
        original_effects = self.store.effect_states()
        self.stamp = datetime.fromisoformat(original[0]['finished_at']) + timedelta(days=1)
        google.rows[0]['status'] = 'активна'
        snapshot = google.snapshot
        def fail(cid):
            raise ValueError('new read failure')
        google.snapshot = fail
        self.worker(google).run()
        self.assertEqual(self.store.rows('SELECT * FROM advertising_episodes'), original)
        self.assertEqual(self.store.effect_states(), original_effects)
        self.stamp += timedelta(days=1)
        google.snapshot = snapshot
        self.worker(google).run()
        self.assertEqual(self.pauses, [21, 21])
        episodes = self.store.rows('SELECT * FROM advertising_episodes ORDER BY id')
        self.assertEqual(len(episodes), 2)
        self.assertEqual(episodes[0], original[0])

    def test_claimed_manual_pause_without_response_is_not_bypassed(self):
        self.store.claim('manual-test:41646525:20261130', 'manual_mcp_pause_test')
        self.worker(Google([row(41646525)])).run()
        self.assertEqual(self.pauses, [])
        self.assertEqual(json.loads(self.observations()[0]['result_json'])['status'], 'blocked')
        self.assertEqual(self.store.effect_states()[0]['state'], 'claimed')

    def test_invalid_identity_and_nonfinite_metrics_remain_observations_not_fake_ids(self):
        google = Google([row(9223372036854775808), row(None, drr=None),
                         row(23, drr=float('nan'))])
        result = self.worker(google).run()
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['counts']['excluded'], 3)
        self.assertEqual(self.pauses, [])
        observations = self.observations()
        self.assertEqual(sum(o['campaign_id'] is None for o in observations), 2)
        self.assertTrue(any(json.loads(o['snapshot_json'])['campaign_id'] == 9223372036854775808 for o in observations))
        self.assertTrue(any(json.loads(o['snapshot_json'])['drr'] == {'nonfinite_number': 'nan'} for o in observations))

    def test_entire_inventory_is_durable_before_first_pause_sender_entry(self):
        google = Google([row(21), row(22), row(23, drr='Ошибка!')])
        def interrupted(cid):
            self.assertEqual(len(self.observations()), 3, 'inventory must survive crash during first command')
            raise KeyboardInterrupt('simulated death after engine sender claim')
        self.pause = interrupted
        with self.assertRaises(KeyboardInterrupt):
            self.worker(google).run()
        self.assertEqual(len(self.observations()), 3)
        self.assertEqual(self.store.rows('SELECT state FROM advertising_daily_runs'), [{'state': 'claimed'}])
        self.assertEqual(self.store.effect_states()[0]['state'], 'claimed')
        self.assertEqual(self.worker(Google([row()])).run()['status'], 'blocked')

    def test_paused_recovery_retains_original_pause_reason_and_receipt(self):
        google = Google([row()])
        self.worker(google).run()
        original = json.loads(self.store.rows('SELECT result_json FROM advertising_episodes')[0]['result_json'])
        self.stamp = datetime.fromisoformat('2026-12-02T09:45:00+03:00')
        google.rows[0]['drr'] = .01
        self.worker(google).run()
        observed = self.observations()[1]
        result = json.loads(observed['result_json'])
        self.assertIn('prior_pause', result, 'recovery observation must retain why campaign was paused')
        self.assertEqual(result['prior_pause']['result'], original)
        self.assertEqual(observed['assessment'], 'recovered_candidate')
        self.assertEqual(self.pauses, [21])

    def test_candidate_uses_fresh_trigger_instead_of_inventory_trigger(self):
        google = Google([row(drr=.2, spend=4000)])
        original_snapshot = google.snapshot
        def changed(cid):
            snapshot = original_snapshot(cid)
            snapshot.update(drr=.4, spend=2000)
            return snapshot
        google.snapshot = changed
        self.worker(google).run()
        self.assertEqual(self.pauses, [21], 'fresh SIG-022 must replace stale SIG-021 selection')
        self.assertEqual(json.loads(self.observations()[0]['trigger_codes_json']), ['SIG-022'])
        self.assertEqual(json.loads(self.observations()[0]['inventory_json'])['drr'], .2)
        self.assertEqual(json.loads(self.observations()[0]['snapshot_json'])['drr'], .4)

    def test_shared_nonblocking_lock_precedes_period_and_daily_claim(self):
        import fcntl
        google = Google([row()])
        with open(str(self.path) + '.advertising.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.worker(google).run()
        self.assertEqual(result['status'], 'busy')
        self.assertEqual(google.calls, [])
        self.assertEqual(self.store.rows('SELECT * FROM advertising_daily_runs'), [])
        self.assertEqual(self.store.effect_states(), [])
        prepare = google.prepare_period
        def checked_prepare(month, store, run_key):
            self.assertEqual(store.rows('SELECT state FROM advertising_daily_runs'), [{'state': 'claimed'}])
            self.assertEqual(self.worker(google).run()['status'], 'busy')
            return prepare(month, store, run_key)
        google.prepare_period = checked_prepare
        self.assertEqual(self.worker(google).run()['status'], 'completed')
        self.assertEqual(self.pauses, [21])

    def test_interrupted_claim_is_not_automatically_replayed(self):
        google = Google([row()])
        def interrupted(*args):
            raise KeyboardInterrupt('simulated process death after daily claim')
        google.prepare_period = interrupted
        with self.assertRaises(KeyboardInterrupt):
            self.worker(google).run()
        replacement = Google([row()])
        result = self.worker(replacement).run()
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(replacement.calls, [])
        self.assertEqual(self.store.rows('SELECT state FROM advertising_daily_runs'), [{'state': 'claimed'}])

    def test_period_prepare_failure_blocks_before_inventory_and_replays_saved_result(self):
        google = Google([row()])
        def fail(*args):
            raise ValueError('import month not settled')
        google.prepare_period = fail
        result = self.worker(google).run()
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(google.calls, [])
        self.assertEqual(self.pauses, [])
        self.assertEqual(self.worker(Google([row()])).run(), result)

    def test_period_failure_during_candidate_read_prevents_pause(self):
        google = Google([row()])
        def fail(cid):
            raise ValueError('selected period changed after inventory')
        google.snapshot = fail
        self.worker(google).run()
        self.assertEqual(self.pauses, [])
        self.assertEqual(self.store.rows('SELECT * FROM advertising_episodes'), [])
        self.assertIn('period changed', self.observations()[0]['reason'])

    def test_unknown_daily_episode_blocks_later_signal_and_later_daily(self):
        google = Google([row()])
        def unknown(cid):
            self.pauses.append(cid)
            return dict(status='unknown', detail='lost response')
        self.pause = unknown
        self.worker(google).run()
        episode_before = self.store.rows('SELECT * FROM advertising_episodes')
        effects_before = self.store.effect_states()
        e = self.daily.e
        runtime = e.Runtime(self.store, google, unknown, None, None, self.config)
        source = dict(chat_id=e.CHANNEL, message_id=3029,
                      date_utc='2026-12-02T09:45:00+03:00',
                      text='Аномально высокий ДРР\n21_0.3')
        self.assertTrue(runtime.admit(source))
        admitted = self.store.rows('SELECT * FROM advertising_sources')[0]
        runtime.process(admitted, self.store.items()[0])
        self.assertEqual(self.store.items()[0]['business_state'], 'unknown')
        self.stamp = datetime.fromisoformat('2026-12-02T09:45:00+03:00')
        self.worker(google).run()
        self.assertEqual(self.pauses, [21])
        self.assertEqual(self.store.rows('SELECT * FROM advertising_episodes'), episode_before)
        self.assertEqual(self.store.effect_states(), effects_before)
        self.assertEqual(json.loads(self.observations()[1]['result_json'])['status'], 'unknown')

    def test_existing_signal_unknown_blocks_daily(self):
        google = Google([row()])
        e = self.daily.e
        def unknown(cid):
            self.pauses.append(cid)
            return dict(status='unknown')
        runtime = e.Runtime(self.store, google, unknown, None, None, self.config)
        runtime.admit(dict(chat_id=e.CHANNEL, message_id=3029,
                           date_utc='2026-11-30T12:00:00Z',
                           text='Превышен расход по РК\n21_4000'))
        runtime.process(self.store.rows('SELECT * FROM advertising_sources')[0], self.store.items()[0])
        before = self.store.effect_states()
        self.worker(google).run()
        self.assertEqual(self.pauses, [21])
        self.assertEqual(self.store.effect_states(), before)
        self.assertEqual(json.loads(self.observations()[0]['result_json'])['status'], 'unknown')

    def test_explicit_initializer_is_additive_and_runtime_never_migrates(self):
        with self.store.connect() as c:
            c.execute('CREATE TABLE legacy_results (id INTEGER PRIMARY KEY, receipt TEXT)')
            c.execute("INSERT INTO legacy_results VALUES(1,'keep')")
        self.daily.initialize(self.path)
        self.daily.initialize(self.path)
        self.assertEqual(self.store.rows('SELECT * FROM legacy_results'), [{'id': 1, 'receipt': 'keep'}])
        with self.store.connect() as c:
            c.execute('DROP TABLE advertising_daily_observations')
            c.execute('DROP TABLE advertising_daily_runs')
        import sqlite3
        with self.assertRaises(sqlite3.OperationalError):
            self.worker(Google([row()])).run()
        self.assertEqual(self.store.rows("SELECT name FROM sqlite_master WHERE name LIKE 'advertising_daily_%'"), [])

    def test_disabled_gate_has_no_external_calls_or_daily_claim(self):
        google = Google([row()])
        for config in [dict(self.config, enabled=False), dict(self.config, mode='shadow'),
                       dict(self.config, enabled='true')]:
            self.config = config
            self.assertEqual(self.worker(google).run()['status'], 'disabled')
        self.assertEqual(google.calls, [])
        self.assertEqual(self.store.rows('SELECT * FROM advertising_daily_runs'), [])

    def test_duplicate_inventory_identity_is_excluded_before_any_pause(self):
        google = Google([row(), row(), row(22, cabinet='A'), row(22, cabinet='B')])
        result = self.worker(google).run()
        self.assertEqual(self.pauses, [], 'whole inventory must be validated before first mutation')
        self.assertEqual(result['counts']['observed'], 3)
        self.assertTrue(all(o['assessment'] == 'excluded' for o in self.observations()))
        self.assertTrue(all('duplicate' in o['reason'] for o in self.observations()))
        self.assertEqual(len(json.loads(self.observations()[0]['inventory_json'])['duplicate_rows']), 2)

    def test_manual_pause_receipt_blocks_daily_without_rewriting_old_history(self):
        key = 'manual-test:41646525:20261130'
        self.store.claim(key, 'manual_mcp_pause_test')
        receipt = dict(campaign_id=41646525, finished_at='2026-11-30T12:00:00Z',
                       response=dict(status='paused', campaign_id=41646525, blockid=2))
        self.store.receipt(key, 'done', receipt)
        before = self.store.effect_states()
        history = self.store.rows('SELECT * FROM advertising_history')
        google = Google([row(41646525)])
        self.worker(google).run()
        self.assertEqual(self.pauses, [], 'manual pause must not create another engine episode')
        observation = self.observations()[0]
        self.assertEqual(observation['assessment'], 'triggered')
        self.assertEqual(json.loads(observation['result_json'])['status'], 'blocked')
        self.assertIn('manual', observation['reason'])
        self.assertEqual(self.store.effect_states(), before)
        self.assertEqual(self.store.rows('SELECT * FROM advertising_history')[:len(history)], history)
        self.assertEqual(self.store.rows('SELECT * FROM advertising_episodes'), [])

    def test_candidate_fresh_read_rejects_errors_incomplete_and_cabinet_drift(self):
        for change in [dict(drr=None, drr_error={'type': 'DIVIDE_BY_ZERO'}),
                       dict(drr='Ошибка!'), dict(orders_sum=None),
                       dict(cabinet='other', expected_blockid=3), dict(campaign_id=22)]:
            with self.subTest(change=change):
                # Separate date claims, same campaign: no unsafe episode may exist.
                google = Google([row()])
                google.snapshot = lambda cid, change=change: row(**change)
                result = self.worker(google).run()
                self.assertEqual(self.pauses, [], 'fresh invalid data must not invoke event error branch')
                self.assertEqual(self.store.rows('SELECT * FROM advertising_episodes'), [])
                current = self.observations()[-1]
                self.assertEqual(current['assessment'], 'excluded')
                self.assertEqual(json.loads(current['snapshot_json']), row(**change))
                self.stamp = self.stamp.replace(day=self.stamp.day + 1)

    def test_overlapping_triggers_use_real_engine_once_and_keep_daily_sources_null(self):
        google = Google([row()])
        result = self.worker(google).run()
        self.assertEqual(self.pauses, [21], 'daily must run existing pause engine')
        self.assertEqual(result['counts']['paused'], 1)
        observation = self.observations()[0]
        self.assertEqual(json.loads(observation['trigger_codes_json']), ['SIG-021', 'SIG-022'])
        self.assertEqual(json.loads(observation['result_json'])['status'], 'paused')
        self.assertTrue(json.loads(observation['result_json'])['google_verified'])
        self.assertIsNotNone(observation['episode_id'])
        self.assertEqual([e['key'] for e in self.store.effect_states()], ['google:1', 'pause:1'])
        self.assertEqual(self.store.rows('SELECT * FROM advertising_sources'), [])
        self.assertEqual(self.store.rows('SELECT * FROM advertising_items'), [])
        history = self.store.rows('SELECT * FROM advertising_history')
        self.assertTrue(all(h['source_id'] is None for h in history))
        self.assertTrue(any(h['stage'] == 'pause_started' for h in history))
        receipts = self.store.effect_states()
        self.stamp = datetime.fromisoformat('2026-12-02T09:45:00+03:00')
        google.rows[0]['drr'] = .01
        self.worker(google).run()
        self.assertEqual(self.pauses, [21])
        self.assertEqual(self.observations()[1]['assessment'], 'recovered_candidate')
        self.assertEqual(self.store.effect_states(), receipts)

    def test_inventory_all_statuses_persist_history_and_replay_without_calls(self):
        google = Google([row(21, drr=.01), row(22, status='отключена временно', drr=.05),
                         row(23, status='отключена', drr=.01), row(24, drr='Ошибка!'),
                         row(25, status='приостановлена, ожидает ФБО', drr=.4)])
        result = self.worker(google).run()
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['month'], [2026, 11])
        self.assertEqual(result['day'], '2026-12-01')
        self.assertEqual(result['counts']['observed'], 5)
        observations = self.observations()
        self.assertEqual(len(observations), 5)
        self.assertEqual([o['assessment'] for o in observations],
                         ['acceptable', 'recovered_candidate', 'recovered_candidate', 'excluded', 'triggered'])
        self.assertEqual(json.loads(observations[3]['snapshot_json'])['drr'], 'Ошибка!')
        self.assertEqual(json.loads(observations[1]['snapshot_json'])['raw_cells'], {'M': 'raw'})
        self.assertTrue(all(o['reason'] and o['observed_at'] for o in observations))
        calls = list(google.calls)
        self.assertEqual(self.worker(google).run(), result)
        self.assertEqual(google.calls, calls)
        self.assertEqual(self.pauses, [])
        self.assertFalse(any(c[0] == 'snapshot' for c in google.calls))
        self.stamp = datetime.fromisoformat('2026-12-02T09:45:00+03:00')
        self.worker(google).run()
        self.assertEqual(len(self.observations()), 10)
        self.assertEqual(self.store.rows('SELECT * FROM advertising_sources'), [])
        self.assertEqual(self.store.rows('SELECT * FROM advertising_items'), [])


if __name__ == '__main__':
    unittest.main()

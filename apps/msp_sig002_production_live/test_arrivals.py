"""Offline agreement-day 1C control. No real network, messages or prices."""
from datetime import datetime
import unittest
import test_reminders as fixtures
from engine import Engine, connect


class ArrivalTests(unittest.TestCase):
    setUp = fixtures.ReminderTests.setUp
    update = fixtures.ReminderTests.update
    sender = fixtures.ReminderTests.sender
    registry_sink = fixtures.ReminderTests.registry_sink
    interpret = fixtures.ReminderTests.interpret
    evidence = fixtures.ReminderTests.evidence
    at = fixtures.ReminderTests.at
    complete = fixtures.ReminderTests.complete

    def sample(self, quantity=80, updated='2026-11-25T10:00:30'):
        return {'current': {'ost_type': '1c', 'date': '2026-11-25', 'blockid': 2,
                'offer_id': 'TEST.1', 'aggregate': False, 'count': 1, 'next_arguments': None,
                'results': [{'date_ost': '2026-11-25', 'blockid': 2, 'offer_id': 'TEST.1', 'quantity': quantity}],
                'stock_actuality': [{'blockid': 2, 'updated_at': updated}]},
                'history': {'ost_type': '1c', 'aggregate': False, 'next_arguments': None,
                'results': [{'date_ost': d, 'blockid': 2, 'offer_id': 'TEST.1', 'quantity': q}
                            for d, q in [('2026-11-23', 4), ('2026-11-24', 80), ('2026-11-25', quantity)]]}}

    def ready(self):
        cid = self.complete()
        case = self.engine.case(cid)
        case['evidence']['listings'][0]['store'] = 'laser'
        self.engine._save(case)
        self.reads = []
        def reader(article, block, agreed):
            self.reads.append((article, block, agreed))
            return self.sample()
        self.engine.arrival_reader = reader
        return cid

    def test_after_ten_checks_and_reports_agreed_and_total_once(self):
        cid = self.ready()
        initial = len(self.sends)
        self.at('2026-11-25T07:00:59+00:00')
        self.engine.tick()
        self.assertEqual(self.reads, [])
        self.at('2026-11-25T07:01:00+00:00')
        self.engine.tick()
        self.assertEqual(len(self.reads), 1)
        self.assertEqual(len(self.sends), initial + 1)
        chat, topic, text, kwargs = self.sends[-1]
        self.assertEqual((chat, topic), (-1002485321031, 758))
        for part in ('25.11.2026', '500 шт.', '80 шт.', '420 шт.', 'Остатки 1С', '10:00:30', 'TEST.1', 'FIXTURE'):
            self.assertIn(part, text)
        self.assertIn('24.11.2026', text)
        self.assertNotIn('партия поступила', text.lower())
        self.assertTrue(any(k == 'arrival_checked' for _, k, _ in self.registry))
        self.assertTrue(any(k == 'arrival_report_sent' for _, k, _ in self.registry))
        self.engine.tick()
        self.assertEqual(len(self.reads), 1)
        self.assertEqual(len(self.sends), initial + 1)

    def test_unknown_missing_and_stale_are_not_zero_or_nonarrival(self):
        self.ready()
        raw = self.sample(None, '2026-11-24T09:00:00')
        self.engine.arrival_reader = lambda *args: raw
        initial = len(self.sends)
        self.at('2026-11-25T07:01:00+00:00')
        self.engine.tick()
        text = self.sends[-1][2]
        self.assertEqual(len(self.sends), initial + 1)
        self.assertIn('неизвест', text.lower())
        self.assertNotIn('не поступил', text.lower())
        self.assertNotIn('остаток: 0 шт.', text.lower())

    def test_sufficient_balance_is_not_proof_of_agreed_batch(self):
        self.ready()
        self.engine.arrival_reader = lambda *args: self.sample(700)
        self.at('2026-11-25T07:01:00+00:00')
        self.engine.tick()
        self.assertIn('700 шт.', self.sends[-1][2])
        self.assertIn('не подтверждают поступление именно согласованной партии', self.sends[-1][2])

    def test_unknown_delivery_does_not_repeat_read_or_message(self):
        self.ready()
        attempts = []
        def fail(*args, **kwargs):
            attempts.append(True)
            raise TimeoutError('fixture')
        self.engine.sender = fail
        self.at('2026-11-25T07:01:00+00:00')
        self.engine.tick()
        self.engine.tick()
        self.assertEqual(len(self.reads), 1)
        self.assertEqual(len(attempts), 1)

    def test_restart_after_registry_failure_uses_saved_snapshot(self):
        self.ready()
        initial = len(self.sends)
        original = self.engine.registry_sink
        failed = []
        def sink(case, kind, payload):
            if kind == 'arrival_checked' and not failed:
                failed.append(True)
                raise OSError('fixture registry unavailable')
            return original(case, kind, payload)
        self.engine.registry_sink = sink
        self.at('2026-11-25T07:01:00+00:00')
        self.engine.tick()
        reader = self.engine.arrival_reader
        self.engine = Engine(self.root/'live.sqlite3', self.book, sender=self.sender,
                             interpreter=self.interpret, registry_sink=self.registry_sink,
                             arrival_reader=reader, recover=True,
                             clock=lambda: datetime.fromisoformat('2026-11-25T07:02:01+00:00').timestamp())
        self.engine.tick()
        self.assertEqual(len(self.reads), 1)
        self.assertEqual(len(self.sends), initial+1)

    def test_mcp_adapter_reads_only_1c_and_previous_day_history(self):
        import integration
        calls = []
        sample = self.sample()
        def call(method, params):
            calls.append((method, params))
            return sample['current' if method == 'stocks_1c' else 'history']
        raw = integration.arrival_stock('TEST.1', 2, '2026-11-25', call=call)
        self.assertEqual({m for m, _ in calls}, {'stocks_1c', 'stock_1c_history'})
        self.assertEqual(calls[1][1]['date_from'], '2026-11-23')
        self.assertEqual(calls[1][1]['date_to'], '2026-11-25')
        self.assertEqual(raw['current']['results'][0]['quantity'], 80)

    def test_before_ten_source_is_reported_as_not_current_control(self):
        self.ready()
        self.engine.arrival_reader = lambda *args: self.sample(700, '2026-11-25T09:59:59')
        self.at('2026-11-25T07:01:00+00:00')
        self.engine.tick()
        self.assertIn('обновлены до 10:00', self.sends[-1][2])
        self.assertNotIn('общий остаток не меньше', self.sends[-1][2])

    def test_bad_history_does_not_hide_a_verified_current_balance(self):
        self.ready()
        raw = self.sample(80)
        raw['history']['results'][0]['blockid'] = 13
        self.engine.arrival_reader = lambda *args: raw
        self.at('2026-11-25T07:01:00+00:00')
        self.engine.tick()
        self.assertIn('Общий остаток 1С: 80 шт.', self.sends[-1][2])
        self.assertIn('раннее поступление не проверено', self.sends[-1][2])

    def test_wrong_block_does_not_prove_stock(self):
        self.ready()
        raw = self.sample(900)
        raw['current']['results'][0]['blockid'] = 13
        self.engine.arrival_reader = lambda *args: raw
        self.at('2026-11-25T07:01:00+00:00')
        self.engine.tick()
        self.assertNotIn('900 шт.', self.sends[-1][2])
        self.assertIn('неизвест', self.sends[-1][2].lower())


if __name__ == '__main__':
    unittest.main()

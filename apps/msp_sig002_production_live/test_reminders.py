"""Offline two-day reminders: no real Telegram, model or price calls."""
from datetime import datetime, timezone
import unittest
import test_engine as fixtures
from engine import Engine, connect


class ReminderTests(unittest.TestCase):
    setUp = fixtures.EngineTests.setUp
    update = fixtures.EngineTests.update
    sender = fixtures.EngineTests.sender
    registry_sink = fixtures.EngineTests.registry_sink
    interpret = fixtures.EngineTests.interpret
    evidence = fixtures.EngineTests.evidence

    def at(self, value):
        self.engine.clock = lambda: datetime.fromisoformat(value).timestamp()

    def complete(self, route='sewing', responder='kezim3000'):
        self.at('2026-11-20T07:00:00+00:00')
        item = self.evidence()
        item['boundary'] = '2026-11-25'
        item['rows'][0].update(source=route, confirmed_date='2026-11-28')
        cid = self.engine.admit(1000, '2026-11-20T06:00:00+00:00', 'fixture', item)
        self.engine.tick()
        self.book.receive(self.update(responder, '500', 20), 900)
        self.engine.tick()
        self.assertEqual(self.engine.case(cid)['status'], 'done')
        return cid

    def test_due_two_days_before_sends_identical_notice_to_both_and_survives_restart(self):
        cid = self.complete()
        initial = len(self.sends)
        self.at('2026-11-23T05:59:59+00:00')
        self.engine.tick()
        self.assertEqual(len(self.sends), initial)
        self.at('2026-11-23T06:00:00+00:00')
        calls = self.interpret_calls
        self.engine.tick()
        notices = self.sends[initial:]
        self.assertEqual({x[0] for x in notices}, {103, 104})
        self.assertEqual(len(notices), 2)
        self.assertEqual(notices[0][2], notices[1][2])
        self.assertEqual(notices[0][2], 'Коллеги, привет! Напоминаю: по заказу № FIXTURE, артикул TEST.1 — Изделие, договорились о передаче 25.11.2026, 500 шт. Осталось два дня.')
        self.assertTrue(all(x[1] is None and not x[3] for x in notices))
        self.assertEqual(self.interpret_calls, calls)
        self.engine = Engine(self.root/'live.sqlite3', self.book, sender=self.sender,
                             interpreter=self.interpret, registry_sink=self.registry_sink,
                             clock=self.engine.clock, recover=True)
        self.engine.tick()
        self.assertEqual(len(self.sends), initial + 2)
        self.assertTrue(any(k == 'reminder_scheduled' for _, k, _ in self.registry))
        self.assertEqual(sum(k == 'reminder_sent' for _, k, _ in self.registry), 2)
        self.assertEqual(self.engine.case(cid)['status'], 'done')

    def test_metal_pair_independent_of_which_employee_confirmed(self):
        self.complete('metal', 'nixonkos')
        initial = len(self.sends)
        self.at('2026-11-23T06:00:00+00:00')
        self.engine.tick()
        self.assertEqual({x[0] for x in self.sends[initial:]}, {101, 102})

    def test_status_exposes_pending_reminders_without_writing_live_state(self):
        import worker
        self.complete()
        result = worker.snapshot_counts(self.engine.path, scratch_dir=str(self.root))
        self.assertEqual(result['reminders'], {'pending': 1})

    def test_registry_failure_after_send_recovers_without_network_duplicate(self):
        self.complete('metal', 'nixonkos')
        initial = len(self.sends)
        original = self.engine.registry_sink
        failed = []
        def sink(case, kind, payload):
            if kind == 'reminder_sent' and not failed:
                failed.append(True)
                raise OSError('fixture registry temporarily unavailable')
            return original(case, kind, payload)
        self.engine.registry_sink = sink
        self.at('2026-11-23T06:00:00+00:00')
        self.engine.tick()
        self.at('2026-11-23T06:01:01+00:00')
        self.engine.tick()
        self.assertEqual({x[0] for x in self.sends[initial:]}, {101, 102})
        self.assertEqual(len(self.sends), initial + 2)

    def test_no_late_catchup_with_false_two_days(self):
        self.complete()
        initial = len(self.sends)
        self.at('2026-11-24T06:00:00+00:00')
        self.engine.tick()
        self.assertEqual(len(self.sends), initial)
        self.assertTrue(any(k == 'reminder_missed' for _, k, _ in self.registry))

    def test_reply_to_reminder_keeps_original_case_and_real_author(self):
        cid = self.complete()
        initial = len(self.sends)
        self.at('2026-11-23T06:00:00+00:00')
        self.engine.tick()
        reminder_mid = 100 + next(i for i in range(initial, len(self.sends)) if self.sends[i][0] == 104)
        self.book.receive(self.update('kezim3000', '500', 31, parent=reminder_mid), 900)
        self.engine.tick()
        matching = [(c, p) for c, k, p in self.registry if k == 'response_interpreted'
                    and any(m['message_id'] == 31 for m in p.get('messages', []))]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0][0], cid)
        self.assertEqual(matching[0][1]['handle'], 'kezim3000')
        self.assertEqual(len(self.sends), initial + 2)


    def test_uncertain_first_recipient_does_not_block_second_or_retry(self):
        self.complete()
        initial = len(self.sends)
        attempts = []
        original = self.engine.sender
        def fail(chat, topic, text, **kwargs):
            if chat == 103:
                attempts.append(chat)
                raise TimeoutError('fixture unknown outcome')
            return original(chat, topic, text, **kwargs)
        self.engine.sender = fail
        self.at('2026-11-23T06:00:00+00:00')
        self.engine.tick()
        self.engine.tick()
        self.assertEqual(attempts, [103])
        self.assertEqual([x[0] for x in self.sends[initial:]], [104])

    def test_old_completed_cases_are_not_backfilled(self):
        cid = self.complete()
        with connect(self.engine.path) as db:
            db.execute('DELETE FROM reminders')
        initial = len(self.sends)
        self.at('2026-11-23T06:00:00+00:00')
        self.engine.tick()
        self.assertEqual(len(self.sends), initial)

    def test_conflicting_late_reply_holds_reminder(self):
        cid = self.complete()
        case = self.engine.case(cid)
        self.engine._save(case, 'needs_review')
        initial = len(self.sends)
        self.at('2026-11-23T06:00:00+00:00')
        self.engine.tick()
        self.assertEqual(len(self.sends), initial)


if __name__ == '__main__':
    unittest.main()

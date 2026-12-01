import unittest
import tempfile
from pathlib import Path
import asyncio
import os
from types import SimpleNamespace as NS

import engine
import integrations

if os.environ.get('NEW_ARTICLES_TEST_DEPS'):
    integrations.REGISTRY_MODULE = Path(os.environ['NEW_ARTICLES_TEST_DEPS'])/'registry.py'


class Semantics(unittest.TestCase):
    def test_signal_and_numeric_suffix(self):
        self.assertIsNotNone(engine, 'new articles engine is not implemented')
        for title in ['🧪 Новые артикулы - внести в таблицу:', '🔵 Новые артикулы — внести в таблицу', 'Новые артикулы - внести в таблицу:']:
            self.assertTrue(engine.is_signal(title + '\nhttps://example.org'))
        self.assertFalse(engine.is_signal('Поднять цену\nНовые артикулы - внести в таблицу'))
        for value, expected in [('MR.25/1', 'MR.25'), ('MR.25/123', 'MR.25'), ('DON.01/'+'9'*100, 'DON.01'), ('MR.25/0', None), ('MR.25/Pets', None), ('MR.25/1/2', None), ('MR.25', None)]:
            self.assertEqual(engine.base_article(value), expected)


if __name__ == '__main__':
    unittest.main()


class Planning(unittest.TestCase):
    def test_google_snapshot_tracks_entered_values_not_formula_results(self):
        import integrations
        self.assertTrue(hasattr(integrations, 'entered_rows'), 'raw grid reader missing')
        grid = {'startRow': 0, 'rowData': [{'values': [{'userEnteredValue': {'stringValue': 'Основной артикул'}}]}, {'values': []}, {'values': [{}, {'userEnteredValue': {'formulaValue': '=A3'}, 'effectiveValue': {'stringValue': 'computed'}}, {'effectiveValue': {'stringValue': 'array result'}}]}]}
        rows = integrations.entered_rows(grid)
        self.assertEqual(rows[2], ['', '=A3', ''])

    def test_verify_retains_formula_and_checks_already_pairs(self):
        snapshot = FakeGoogle().snapshot()
        plan = engine.plan_pairs([{'article': 'MR.25/1'}], snapshot)
        snapshot['rows'][2][0] = 'MR.25'
        snapshot['rows'][2][2] = 'MR.25/1'
        snapshot['rows'][2][1] = 'overwritten formula'
        with self.assertRaises(ValueError):
            engine.verify_plan(plan, snapshot)

    def test_snapshot_and_two_cell_plan(self):
        self.assertTrue(hasattr(engine, 'source_items'), 'source reader missing')
        rows = [['our_article', 'market_article', 'id_shop', 'id_market'], ['MR.25/123', '42', 'novok', 'wb'], ['MR.25/123', '43', 'novok', 'oz']]
        items = engine.source_items(rows)
        self.assertEqual(len(items), 2)
        snapshot = {'rows': [['Основной артикул'], ['', 'Производство', 'Дубль артикула', 'для ВПР', 'Название товара', 'Комментарий'], ['', '=FORMULA()', '', '=A3']], 'row_count': 10, 'sheet_id': 0, 'can_edit': True}
        plan = engine.plan_pairs(items, snapshot)
        self.assertEqual(plan['pairs'], [{'duplicate': 'MR.25/123', 'base': 'MR.25'}])
        self.assertEqual([(q['updateCells']['start']['columnIndex'], q['updateCells']['rows'][0]['values'][0]['userEnteredValue']) for q in plan['body']['requests']], [(0, {'stringValue': 'MR.25'}), (2, {'stringValue': 'MR.25/123'})])
        self.assertEqual(plan['rows'][0]['row'], 3)
        snapshot['rows'][2] = ['MR.25', '=FORMULA()', 'MR.25/123', '=A3']
        self.assertEqual(engine.plan_pairs(items, snapshot)['already'], plan['pairs'])
        snapshot['rows'][2][0] = 'OTHER'
        self.assertEqual(engine.plan_pairs(items, snapshot)['conflicts'][0]['duplicate'], 'MR.25/123')

    def test_missing_duplicate_headers_rejected(self):
        self.assertTrue(hasattr(engine, 'plan_pairs'), 'pair planner missing')
        with self.assertRaises(ValueError):
            engine.plan_pairs([], {'rows': [['x']], 'row_count': 10, 'sheet_id': 0, 'can_edit': True})


class Flow(unittest.TestCase):
    def test_shared_projection_one_exact_row_per_source_card(self):
        import integrations as io
        candidate = io.load('new_articles_journal_candidate', Path(os.environ.get('NEW_ARTICLES_TEST_JOURNAL', '/opt/mcp/projects/msp-server-stack/apps/msp_signal_registry/journal.py')))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'registry.sqlite3'
            bridge = io.Bridge(path)
            store = engine.Store(path)
            runtime = engine.Runtime(store, FakeTelegram(), FakeGoogle, bridge, lambda p:555, {'enabled': True, 'enabled_at': '2026-11-30T00:00:00+00:00', 'cutoff_message_id': 99})
            runtime.admit({'chat_id': str(engine.CHANNEL), 'message_id': 100, 'date_utc': '2026-11-30T01:00:00+00:00', 'text': 'Новые артикулы - внести в таблицу:'})
            runtime.tick()
            with store.connect() as c:
                candidate.refresh(c, catalog_path=None, receipt_root=None)
                rows = [dict(x) for x in c.execute('SELECT * FROM v_unified_signal_journal')]
                self.assertEqual(len(rows), 1, 'snapshot must not leave raw/unmatched journal rows')
                self.assertEqual((rows[0]['sku'], rows[0]['internal_article'], rows[0]['store_key']), ('42','MR.25/1','novok'))
                self.assertEqual(rows[0]['operation_kind'], 'duplicate_mapping')

    def test_native_callback_requires_actual_bot_message(self):
        self.assertTrue(hasattr(engine, 'build_handler'), 'native callback handler missing')
        calls = []
        runtime = NS(accept=lambda *args: calls.append(args) or True)
        class Stop(Exception):
            pass
        class Query:
            data = engine.PREFIX + 'a'*24
            id = 'query1'
            from_user = NS(id=engine.OWNER, is_bot=False)
            message = NS(chat_id=engine.REMOTE, message_thread_id=engine.TOPIC, message_id=10, from_user=NS(id=777))
            async def answer(self, *args, **kwargs):
                pass
        handler = engine.build_handler(runtime, Stop)
        with self.assertRaises(Stop):
            asyncio.run(handler(NS(callback_query=Query()), NS(bot=NS(id=777))))
        self.assertEqual(len(calls), 1)
        query = Query()
        query.message = NS(chat_id=engine.REMOTE, message_thread_id=engine.TOPIC, message_id=10, from_user=NS(id=778))
        with self.assertRaises(Stop):
            asyncio.run(handler(NS(callback_query=query), NS(bot=NS(id=777))))
        self.assertEqual(len(calls), 1)

    def test_unknown_write_is_only_reconciled_and_old_source_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = engine.Store(Path(tmp)/'registry.sqlite3')
            google, transport, bridge = FakeGoogle(), FakeTelegram(), FakeBridge()
            cfg = {'enabled': True, 'enabled_at': '2026-11-30T00:00:00+00:00', 'cutoff_message_id': 99}
            runtime = engine.Runtime(store, transport, lambda: google, bridge, lambda post: 555, cfg)
            source = {'chat_id': str(engine.CHANNEL), 'message_id': 100, 'date_utc': '2026-11-30T01:00:00+00:00', 'text': '🚨 Новые артикулы - внести в таблицу:'}
            self.assertIsNone(runtime.admit({**source, 'message_id': 99}))
            self.assertIsNone(runtime.admit({**source, 'date_utc': '2026-11-29T01:00:00+00:00'}))
            token = runtime.admit(source)
            runtime.tick()
            runtime.accept(token, engine.OWNER, engine.REMOTE, engine.TOPIC, store.case(token)['mid'], 'q1')
            def unknown(plan, claim):
                claim()
                google.writes += 1
                raise RuntimeError('simulated lost reply')
            google.apply = unknown
            runtime.tick()
            self.assertEqual(store.case(token)['state'], 'checking')
            store.update(token, next_at=0)
            runtime.tick()
            self.assertEqual(google.writes, 1)
            self.assertFalse(any(m['chat']['id']==engine.DISCUSSION for m in transport.messages.values()))

    def test_unknown_send_never_replays(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = engine.Store(Path(tmp)/'registry.sqlite3')
            calls = []
            def unknown(method, args):
                calls.append((method,args))
                raise RuntimeError('simulated network failure')
            runtime = engine.Runtime(store, unknown, FakeGoogle, FakeBridge(), lambda post: 555, {})
            with self.assertRaises(RuntimeError):
                runtime.send('one', engine.REMOTE, 'body')
            with self.assertRaises(engine.Uncertain):
                runtime.send('one', engine.REMOTE, 'body')
            self.assertEqual(len(calls), 1)

    def test_production_adapters_and_blocked_editor(self):
        import importlib.util
        self.assertIsNotNone(importlib.util.find_spec('integrations'), 'production integrations missing')
        import integrations
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'registry.sqlite3'
            bridge = integrations.Bridge(path)
            store = engine.Store(path)
            google = FakeGoogle()
            original = google.snapshot
            google.snapshot = lambda: {**original(), 'can_edit': False}
            cfg = {'enabled': True, 'enabled_at': '2026-11-30T00:00:00+00:00', 'cutoff_message_id': 99}
            transport = FakeTelegram()
            runtime = engine.Runtime(store, transport, lambda: google, bridge, lambda post: 555, cfg)
            token = runtime.admit({'chat_id': str(engine.CHANNEL), 'message_id': 100, 'date_utc': '2026-11-30T01:00:00+00:00', 'text': '🧪 Новые артикулы - внести в таблицу:'})
            runtime.tick()
            case = store.case(token)
            self.assertEqual(case['state'], 'notified')
            self.assertIn('нет права редактора', case['body'])
            self.assertFalse(runtime.accept(token, engine.OWNER, engine.REMOTE, engine.TOPIC, case['mid'], 'q1'))
            with store.connect() as c:
                self.assertEqual(c.execute('SELECT type FROM signals WHERE id=?', (case['sid'],)).fetchone()[0], 'NEW-ARTICLES')
                self.assertEqual(c.execute('SELECT COUNT(*) FROM actions WHERE signal_id=?', (case['sid'],)).fetchone()[0], 1)
            plan = engine.plan_pairs(engine.source_items(google.source()), google.snapshot())
            google.apply(plan, lambda: None)
            receipt = google.verify(plan)
            bridge.record(case, 'verified', receipt)
            bridge.record({**case, 'result_json': engine.dumps(receipt)}, 'unknown', {'detail': 'Delivery unknown'})
            with store.connect() as c:
                self.assertEqual(c.execute('SELECT status FROM actions WHERE signal_id=?', (case['sid'],)).fetchone()[0], 'updated')

    def test_owner_click_write_readback_comment_and_restart(self):
        self.assertTrue(hasattr(engine, 'Runtime'), 'durable runtime missing')
        with tempfile.TemporaryDirectory() as tmp:
            store = engine.Store(Path(tmp)/'registry.sqlite3')
            transport = FakeTelegram()
            google = FakeGoogle()
            bridge = FakeBridge()
            cfg = {'enabled': True, 'enabled_at': '2026-11-30T00:00:00+00:00', 'cutoff_message_id': 99}
            runtime = engine.Runtime(store, transport, lambda: google, bridge, lambda post: 555, cfg)
            source = {'chat_id': str(engine.CHANNEL), 'message_id': 100, 'date_utc': '2026-11-30T01:00:00+00:00', 'text': '🧪 Новые артикулы - внести в таблицу:'}
            token = runtime.admit(source)
            self.assertEqual(runtime.admit(source), token)
            runtime.tick()
            case = store.case(token)
            self.assertEqual(case['state'], 'waiting')
            self.assertEqual(google.writes, 0)
            self.assertFalse(runtime.accept(token, 1, engine.REMOTE, engine.TOPIC, case['mid'], 'wrong'))
            self.assertFalse(runtime.accept(token, engine.OWNER, engine.REMOTE, 1, case['mid'], 'wrongtopic'))
            self.assertTrue(runtime.accept(token, engine.OWNER, engine.REMOTE, engine.TOPIC, case['mid'], 'q1'))
            self.assertFalse(runtime.accept(token, engine.OWNER, engine.REMOTE, engine.TOPIC, case['mid'], 'q2'))
            runtime.tick()
            self.assertEqual(store.case(token)['state'], 'done')
            self.assertEqual(google.writes, 1)
            comments = [x for x in transport.messages.values() if x['chat']['id'] == engine.DISCUSSION]
            self.assertEqual(len(comments), 1)
            self.assertIn('MR.25/1 → MR.25', comments[0]['text'])
            self.assertEqual(comments[0]['reply_to_message']['message_id'], 555)
            engine.Runtime(engine.Store(store.path), transport, lambda: google, bridge, lambda post: 555, cfg).tick()
            self.assertEqual(google.writes, 1)
            self.assertEqual(len(transport.messages), 2)


class FakeGoogle:
    def __init__(self):
        self.writes = 0
        self.rows = [['Основной артикул'], ['', 'Производство', 'Дубль артикула', 'для ВПР', 'Название товара', 'Комментарий'], ['', '=FORMULA()', '', '=A3']]

    def source(self):
        return [['id_market', 'id_shop', 'market_article', 'our_article'], ['wb', 'novok', '42', 'MR.25/1']]

    def snapshot(self):
        import copy
        return {'rows': copy.deepcopy(self.rows), 'row_count': 10, 'sheet_id': 0, 'can_edit': True}

    def apply(self, plan, claim):
        claim()
        self.writes += 1
        for target in plan['rows']:
            ri = target['row'] - 1
            while len(self.rows) <= ri:
                self.rows.append([])
            row = self.rows[ri]
            while len(row) <= max(target['base_column'], target['duplicate_column']):
                row.append('')
            row[target['base_column']] = target['base']
            row[target['duplicate_column']] = target['duplicate']
        return {'updated': True}

    def verify(self, plan):
        return engine.verify_plan(plan, self.snapshot())


class FakeBridge:
    def __init__(self):
        self.records = []
    def ensure(self, source):
        return 1
    def record(self, case, state, payload):
        self.records.append((state, payload))
    def link(self, case, chat, mid):
        pass


class FakeTelegram:
    def __init__(self):
        self.messages = {}
    def __call__(self, method, args):
        import json
        if method == 'sendMessage':
            mid = len(self.messages) + 1
            msg = {'message_id': mid, 'chat': {'id': args['chat_id']}, 'text': args['text']}
            if 'message_thread_id' in args:
                msg['message_thread_id'] = args['message_thread_id']
            if 'reply_parameters' in args:
                msg['reply_to_message'] = {'message_id': json.loads(args['reply_parameters'])['message_id']}
            self.messages[mid] = msg
            return dict(msg)
        if method in ('editMessageReplyMarkup', 'editMessageText'):
            msg = self.messages[args['message_id']]
            if 'reply_markup' in args:
                msg['reply_markup'] = json.loads(args['reply_markup'])
            if 'text' in args:
                msg['text'] = args['text']
            return dict(msg)
        raise AssertionError(method)

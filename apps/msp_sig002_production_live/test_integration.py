"""Hermetic adapter contract tests. Never use live DBs, Telegram or AI."""
from contextlib import closing
import importlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent

class AdapterFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.settings = self.root / 'settings.json'
        self.db = self.root / 'engine.db'
        self.save(enabled=True, cutoff_message_id=10, activated_at='2026-11-09T09:00:00Z', engine_db=str(self.db), status_scratch_dir=str(self.root))
        raw_connect = sqlite3.connect
        def safe_connect(database, *args, **kwargs):
            from urllib.parse import unquote
            path = unquote(str(database).removeprefix('file:').split('?', 1)[0])
            if path != ':memory:' and not Path(path).resolve().is_relative_to(self.root):
                raise AssertionError('Non-fixture SQLite access forbidden')
            return raw_connect(database, *args, **kwargs)
        for target, value in [('sqlite3.connect', safe_connect), ('socket.create_connection', None), ('socket.socket.connect', None), ('subprocess.run', None)]:
            guard = patch(target, side_effect=AssertionError('External I/O forbidden')) if value is None else patch(target, side_effect=value)
            guard.start()
            self.addCleanup(guard.stop)

    def save(self, **value):
        self.settings.write_text(json.dumps(value))

class EnqueueTests(AdapterFixture):
    def test_enqueue_strict_boundaries_idempotent_without_engine(self):
        import integration as i
        with patch('engine.Engine', side_effect=AssertionError('no Engine on ingress')):
            for mid, date in [(10, '2026-11-09T09:00:01Z'), (11, '2026-11-09T09:00:00Z'), (11, '2026-11-09T08:59:59Z')]:
                self.assertFalse(i.enqueue_signal(mid, date, 'Поднять цену', settings_path=self.settings)['accepted'])
            self.assertFalse(self.db.exists())
            first = i.enqueue_signal(11, '2026-11-09T09:00:01Z', 'Поднять цену', settings_path=self.settings)
            again = i.enqueue_signal(11, '2026-11-09T09:00:01Z', 'Поднять цену', settings_path=self.settings)
            self.assertTrue(first['accepted'])
            self.assertTrue(again['duplicate'])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('select count(*) from ingress').fetchone()[0], 1)

    def test_cross_module_import_invalid_input_and_immutable_dates(self):
        import integration as i
        from types import SimpleNamespace as N
        with patch.dict('sys.modules', {'engine': N(), 'semantic': None}):
            self.assertTrue(i.enqueue_signal(11, '2026-11-09T09:00:01Z', 'Поднять цену', settings_path=self.settings)['accepted'])
        with self.assertRaises(ValueError): i.enqueue_signal(11, '2026-11-09T09:00:02Z', 'Поднять цену', settings_path=self.settings)
        for mid, date, text in [(True, '2026-11-09T09:00:01Z', 'x'), (12, '2026-11-09', 'x'), (12, 'bad', 'x'), (12, '2026-11-09T09:00:01Z', '')]:
            self.assertFalse(i.enqueue_signal(mid, date, text, settings_path=self.settings)['accepted'])

    def test_concurrent_ingress_is_idempotent(self):
        import integration as i
        from concurrent.futures import ThreadPoolExecutor
        # Create schema once so the test focuses on simultaneous admissions, not SQLite DDL scheduling.
        i.enqueue_signal(11, '2026-11-09T09:00:01Z', 'Поднять цену', settings_path=self.settings)
        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(lambda _: i.enqueue_signal(12, '2026-11-09T09:00:01Z', 'Поднять цену', settings_path=self.settings), range(8)))
        self.assertTrue(all(row['accepted'] for row in outcomes))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('select count(*) from ingress where message_id=12').fetchone()[0], 1)

    def test_missing_disabled_invalid_settings_fail_closed(self):
        import integration as i
        self.settings.unlink()
        self.assertFalse(i.enqueue_signal(11, '2026-11-09T09:00:01Z', 'x', settings_path=self.settings)['accepted'])
        for settings in ({'enabled': False}, {'enabled': 'true'}, {'enabled': True}, {'enabled': True, 'cutoff_message_id': 10, 'activated_at': '2026-11-09'}):
            self.save(**settings)
            self.assertFalse(i.enqueue_signal(11, '2026-11-09T09:00:01Z', 'x', settings_path=self.settings)['accepted'])
        self.assertFalse(self.db.exists())

class SenderTests(AdapterFixture):
    def fake(self, chat, topic=None, reply=None, text='hello', markup=None):
        from types import SimpleNamespace as N
        return N(chat_id=chat, chat=N(id=chat, type='private' if chat > 0 else 'supergroup'),
                 message_id=99, message_thread_id=topic, text=text,
                 from_user=N(id=8972422965, is_bot=True), reply_markup=markup,
                 reply_to_message=N(message_id=reply, chat_id=chat) if reply else None)

    def send(self, msg, chat, topic, **kw):
        import integration as i
        from types import SimpleNamespace as N
        self.kwargs = None
        outer = self
        class Bot:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def send_message(self, **kwargs):
                outer.kwargs = kwargs
                return msg
        class RP:
            def __init__(self, **kw): self.__dict__.update(kw)
        class Markup:
            @staticmethod
            def de_json(value, bot): return value
        with patch.dict('sys.modules', {'telegram': N(ReplyParameters=RP, InlineKeyboardMarkup=Markup)}):
            return i.sender(chat, topic, 'hello', bot_factory=Bot, **kw)

    def test_fixed_targets_general_and_private(self):
        import integration as i
        for chat, topic in i.FORUM_TARGETS:
            receipt = self.send(self.fake(chat, None if topic == 1 else topic), chat, topic)
            self.assertEqual(receipt['thread_id'], topic)
            self.assertEqual(self.kwargs.get('message_thread_id'), None if topic == 1 else topic)
        for chat in i.PINNED_CONTACTS.values():
            self.assertTrue(self.send(self.fake(chat), chat, None)['success'])
        for chat, topic in [(999, None), (-1002138996472, 5), (-1002485321031, None), (1106785337, 1)]:
            with self.assertRaises(ValueError): self.send(self.fake(chat, topic), chat, topic)

    def test_exact_native_receipt_and_reply_anchor(self):
        chat = 1106785337
        self.send(self.fake(chat, reply=17), chat, None, reply_to_message_id=17)
        self.assertFalse(self.kwargs['reply_parameters'].allow_sending_without_reply)
        for field, value in [('text', 'wrong'), ('chat_id', 2), ('message_id', 0), ('message_thread_id', 2), ('from_user', None), ('reply_to_message', None)]:
            msg = self.fake(chat, reply=17)
            setattr(msg, field, value)
            with self.assertRaises(RuntimeError): self.send(msg, chat, None, reply_to_message_id=17)
        msg = self.fake(chat, reply=17)
        msg.reply_to_message.chat_id = 2
        with self.assertRaises(RuntimeError): self.send(msg, chat, None, reply_to_message_id=17)

    def test_markup_verified(self):
        markup = {'inline_keyboard': [[{'text': 'Yes', 'callback_data': 'x'}]]}
        from types import SimpleNamespace as N
        self.assertTrue(self.send(self.fake(-1002485321031, 758, markup=N(to_dict=lambda: markup)), -1002485321031, 758, reply_markup=markup)['success'])
        with self.assertRaises(RuntimeError): self.send(self.fake(-1002485321031, 758), -1002485321031, 758, reply_markup=markup)

class RegistryTests(AdapterFixture):
    def test_reminder_plan_and_each_receipt_preserve_exact_agreement_in_registry(self):
        import integration as i
        case = {'id': 'reminder-fixture', 'source_mid': 51, 'source_date': '2026-11-20T09:00:00Z',
                'source_text': 'Поднять цену (123456)', 'article': 'A.1', 'sku': '123456',
                'evidence': {'listings': [{'marketplace': 'wb', 'store': 'fixture'}]}}
        sink = i.RegistrySink(self.root / 'registry.db')
        plan = {'agreed_date': '2026-11-25', 'due_date': '2026-11-23', 'quantity': 76,
                'responder': 'nixonkos', 'order_number': '000298', 'text': 'fixture reminder'}
        sink(case, 'reminder_scheduled', plan)
        for handle, uid in (('mvn_antlazer', 1106785337), ('nixonkos', 524244090)):
            payload = {'handle': handle, 'schedule': plan, 'receipt': {'chat_id': uid, 'message_id': 99, 'text': plan['text']}}
            sink(case, 'reminder_sent', payload)
            sink(case, 'reminder_sent', payload)
        with closing(sqlite3.connect(self.root / 'registry.db')) as db:
            rows = db.execute("SELECT kind,payload_json FROM events WHERE kind LIKE 'sig002_production_reminder_%'").fetchall()
            self.assertEqual(len(rows), 3)
            for kind, raw in rows:
                saved = json.loads(raw)
                self.assertEqual(saved['source']['message_id'], 51)
                agreement = saved['payload'] if kind.endswith('scheduled') else saved['payload']['schedule']
                self.assertEqual(agreement['agreed_date'], '2026-11-25')
                self.assertEqual(agreement['quantity'], 76)
                self.assertEqual(agreement['responder'], 'nixonkos')

    def test_exact_staff_feedback_and_event_idempotent(self):
        import integration as i
        case = {'id': 'abc', 'source_mid': 11, 'source_date': '2026-11-09T09:00:01Z', 'source_text': 'Поднять цену (123456)', 'article': 'A.1'}
        msg = {'handle': 'mvn_antlazer', 'user_id': 1106785337, 'chat_id': 1106785337, 'message_id': 13, 'text': 'Да, 25 штук', 'source_date': 1794214802, 'received_at': '2026-11-09T09:00:03+00:00', 'reply_to_message_id': 12}
        payload = {'handle': 'mvn_antlazer', 'messages': [msg], 'result': {'outcome': 'confirmed'}}
        sink = i.RegistrySink(self.root / 'registry.db')
        sink(case, 'response_interpreted', payload)
        sink(case, 'response_interpreted', payload)
        with closing(sqlite3.connect(self.root / 'registry.db')) as db:
            self.assertEqual(db.execute('select count(*) from feedback').fetchone()[0], 1)
            row = db.execute('select chat_id,message_id,actor_id,text,signal_id from feedback').fetchone()
            self.assertEqual(row[:4], ('1106785337', '13', '1106785337', 'Да, 25 штук'))
            self.assertEqual(db.execute("select count(*) from events where kind='sig002_production_response_interpreted'").fetchone()[0], 1)
            self.assertEqual(db.execute('select count(*) from links').fetchone()[0], 1)
        with self.assertRaises(ValueError):
            sink(case, 'response_interpreted', dict(payload, messages=[dict(msg, user_id=999)]))

    def test_edited_staff_feedback_and_late_evidence_repair(self):
        import integration as i
        case = {'id': 'later', 'source_mid': 19, 'source_date': '2026-11-09T09:00:01Z', 'source_text': 'Поднять цену (123456)',
                'source_fingerprint': 'sourcehash', 'article': 'A.1', 'sku': '123456', 'boundary': '2026-11-12', 'evidence': {'rows': [{'source': 'metal', 'remaining_qty': '5'}]}}
        sink = i.RegistrySink(self.root / 'registry.db')
        # No admitted event: a later event must restore full production/source evidence.
        key = sink(case, 'dispatch_start', {'route': 'metal'})
        msg = {'handle': 'mvn_antlazer', 'user_id': 1106785337, 'chat_id': 1106785337, 'message_id': 23, 'text': '25 штук', 'source_date': 1794214802, 'received_at': '2026-11-09T09:00:03+00:00', 'reply_to_message_id': 22}
        sink(case, 'response_interpreted', {'handle': msg['handle'], 'messages': [msg], 'result': {}})
        msg['text'] = '35 штук'
        sink(case, 'response_interpreted', {'handle': msg['handle'], 'messages': [msg], 'result': {}})
        with closing(sqlite3.connect(self.root / 'registry.db')) as db:
            saved = json.loads(db.execute('select payload_json from events where key=?', (key,)).fetchone()[0])
            self.assertEqual(saved['evidence'], case['evidence'])
            self.assertEqual(saved['source']['fingerprint'], 'sourcehash')
            self.assertEqual(db.execute('select text from feedback').fetchone()[0], '35 штук')
            self.assertEqual(db.execute("select count(*) from events where kind='sig002_production_response_interpreted'").fetchone()[0], 2)

class PriceTests(AdapterFixture):
    def test_raise_only_reserve_bind_exact_readback(self):
        import integration as i
        dbpath = self.root / 'buttons.db'
        case = {'id': 'case1', 'decision': 'NO_RAISE', 'source_mid': 11, 'sku': '123456', 'source_fingerprint': 'hash'}
        self.assertIsNone(i.price_markup(case, db_path=dbpath))
        self.assertFalse(dbpath.exists())
        case['decision'] = 'RAISE'
        markup = i.price_markup(case, db_path=dbpath)
        self.assertEqual(len(markup['inline_keyboard'][0]), 2)
        self.assertEqual(i.price_markup(case, db_path=dbpath), markup)
        receipt = {'success': True, 'chat_id': -1002485321031, 'thread_id': 758, 'message_id': 77, 'reply_markup': markup}
        with self.assertRaises(ValueError): i.bind_price(case, dict(receipt, chat_id=999), db_path=dbpath)
        i.bind_price(case, receipt, db_path=dbpath)
        i.bind_price(case, receipt, db_path=dbpath)
        with self.assertRaises(RuntimeError): i.bind_price(case, dict(receipt, message_id=78), db_path=dbpath)
        self.assertEqual(i.price_markup(case, db_path=dbpath), markup)
        with closing(sqlite3.connect(dbpath)) as db:
            self.assertEqual(db.execute('select sent_message_id,state,command_id from price_buttons').fetchone(), (77, 'waiting', None))

    def test_evaluator_delegates_existing_v2(self):
        import integration as i
        with patch.object(i, 'v2_module') as module:
            module.return_value.evaluate.return_value = [{'decision': 'UNKNOWN'}]
            self.assertEqual(i.evaluator('text', 'date'), [{'decision': 'UNKNOWN'}])
            module.return_value.evaluate.assert_called_once_with('text', 'date')

class WorkerTests(AdapterFixture):
    def test_status_read_only_never_engine_or_creation(self):
        import worker as w
        with patch.object(w, 'build_engine', side_effect=AssertionError('no Engine')), patch.object(w, 'service_readiness', return_value={'ready': False}):
            before = set(self.root.iterdir())
            result = w.status(self.settings)
            self.assertFalse(result['database_present'])
            self.assertEqual(before, set(self.root.iterdir()))
            import engine
            with engine.connect(self.db) as db:
                db.execute("insert into ingress(message_id,fingerprint,date_utc,text) values(11,'x','date','secret staff text')")
            prior = {p.name: (p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_mode) for p in self.root.iterdir()}
            result = w.status(self.settings)
            after = {p.name: (p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_mode) for p in self.root.iterdir()}
            self.assertEqual(prior, after)
            self.assertEqual(result['ingress'], {'queued': 1})
            self.assertNotIn('secret staff text', json.dumps(result))

    def test_status_reads_committed_wal_without_touching_live_sidecars(self):
        import worker as w
        import engine
        with engine.connect(self.db) as db:
            db.execute("insert into ingress(message_id,fingerprint,date_utc,text) values(11,'wal','date','private')")
            db.commit()
            self.assertTrue(Path(str(self.db) + '-wal').exists())
            before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.iterdir()}
            with patch.object(w, 'service_readiness', return_value={'ready': False}):
                result = w.status(self.settings)
            after = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.iterdir()}
            self.assertEqual(before, after)
            self.assertEqual(result['ingress'], {'queued': 1})
            self.assertNotIn('database_error', result)

    def test_once_disabled_lock_and_lazy_idle(self):
        import worker as w
        import engine
        import integration as i
        config = json.loads(self.settings.read_text())
        config.update(lock_path=str(self.root / 'worker.lock'), health_path=str(self.root / 'health.json'), book_db=str(self.root / 'book.db'),
                      registry_db=str(self.root / 'registry.db'), buttons_db=str(self.root / 'buttons.db'), production_db=str(self.root / 'production.db'))
        self.save(**config)
        captured = []
        class E:
            def tick(self): captured.append('tick')
        def build(cfg):
            captured.append('build')
            return E()
        with patch.object(w, 'build_engine', side_effect=build):
            w.once(self.settings)
            self.assertEqual(captured, ['build', 'tick'])
            with w.worker_lock(config['lock_path']):
                with self.assertRaises(BlockingIOError): w.once(self.settings)
            self.save(enabled=False)
            w.once(self.settings)
            self.assertEqual(captured, ['build', 'tick'])
        self.save(**config)
        # Real idle Engine tick; no captured inputs, no interpreter/model import.
        with patch.dict('sys.modules', {'semantic': None}), patch.object(i, 'sender', side_effect=AssertionError('no send')):
            with w.worker_lock(config['lock_path']):
                e = w.build_engine(config)
                e.tick()
                e._save({'id': 'idle-case', 'prefix': 'idle:', 'status': 'waiting', 'retry_at': 0})
                e.tick()
        with patch.object(w, 'service_readiness', return_value={'ready': False}):
            self.assertEqual(w.status(self.settings)['cases'], {'waiting': 1})

    def test_run_ticks_every_five_seconds_and_stops_when_disabled(self):
        import worker as w
        config = json.loads(self.settings.read_text())
        config.update(lock_path=str(self.root / 'worker.lock'), health_path=str(self.root / 'health.json'))
        self.save(**config)
        seen = []
        class E:
            path = self.root / 'isolated-engine.db'
            def tick(self): seen.append('tick')
        def sleep(seconds):
            seen.append(seconds)
            self.save(enabled=False)
        with patch.object(w, 'service_readiness', return_value={'ready': True, 'main_pid': os.getpid()}), patch.dict(os.environ, {'INVOCATION_ID': 'fixture'}), patch.object(w, 'build_engine', return_value=E()), patch.object(w.time, 'sleep', side_effect=sleep):
            result = w.run(self.settings)
        self.assertEqual(seen, ['tick', 5])
        self.assertEqual(result['state'], 'disabled')
        self.assertEqual(json.loads((self.root / 'health.json').read_text())['state'], 'disabled')

    def test_worker_errors_and_cli_health_do_not_leak(self):
        import worker as w
        import io
        from contextlib import redirect_stdout
        cfg = json.loads(self.settings.read_text())
        cfg.update(lock_path=str(self.root / 'worker.lock'), health_path=str(self.root / 'health.json'))
        self.save(**cfg)
        out = io.StringIO()
        with patch.object(w, 'build_engine', side_effect=RuntimeError('secret token must not escape')), redirect_stdout(out):
            self.assertEqual(w.main(['once', '--settings', str(self.settings)]), 1)
        self.assertNotIn('secret token', out.getvalue())
        self.assertNotIn('secret token', (self.root / 'health.json').read_text())
        self.assertEqual(json.loads(out.getvalue())['error_class'], 'RuntimeError')

    def test_service_readiness_and_supervised_run(self):
        import worker as w
        from types import SimpleNamespace as N
        output = 'ActiveState=active\nSubState=running\nMainPID=123\nExecStart={ path=/python ; argv[]=/python ' + str(ROOT / 'worker.py') + ' run ; }\n'
        with patch.object(w.subprocess, 'run', return_value=N(returncode=0, stdout=output)):
            self.assertTrue(w.service_readiness()['ready'])
        for wrong in (output.replace(str(ROOT / 'worker.py'), '/wrong.py'), output.replace('worker.py run', 'worker.py.bad run'), output.replace('worker.py run', 'worker.py runaway')):
            with patch.object(w.subprocess, 'run', return_value=N(returncode=0, stdout=wrong)):
                self.assertFalse(w.service_readiness()['ready'])
        with patch.object(w, 'service_readiness', return_value={'ready': False}), patch.object(w, 'build_engine', side_effect=AssertionError('not supervised')):
            with self.assertRaises(RuntimeError): w.run(self.settings)

class NotifierTests(AdapterFixture):
    def load(self):
        import integration as i
        import sys
        from types import ModuleType
        fake = ModuleType('apps.msp_data_sync.run_with_alerts')
        fake.send_telegram = lambda *args, **kw: self.fail('real Telegram prohibited')
        with patch.dict(sys.modules, {'apps.msp_data_sync.run_with_alerts': fake}):
            return i.load_module('sig002_notifier_candidate_test', ROOT / 'notifier_candidate.py')

    def archive(self):
        self.archive_path = self.root / 'archive.db'
        self.state_path = self.root / 'notify.db'
        with closing(sqlite3.connect(self.archive_path)) as db, db:
            db.execute('create table messages(chat_id text,message_id integer,text text,date_utc text,last_received_utc text)')
        self.n = self.load()
        self.n.run_once(self.archive_path, self.state_path, sender=lambda *x: self.fail('baseline send'))

    def insert(self, mid, text):
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
        with closing(sqlite3.connect(self.archive_path)) as db, db:
            db.execute('delete from messages where message_id=?', (mid,))
            db.execute('insert into messages values(?,?,?,?,?)', ('-1003375632914', mid, text, '2026-11-09T09:00:01Z', now))

    def test_live_defers_durably_no_fake_delivery_and_idempotent_edit(self):
        import integration as i
        self.archive()
        self.insert(11, 'Поднять цену (123456)')
        sent = []
        def enqueue(mid, date, text): return i.enqueue_signal(mid, date, text, settings_path=self.settings)
        with patch.dict(os.environ, {'MSP_SIG002_PRODUCTION_LIVE': '1'}), patch.object(self.n, 'enqueue_production_signal', side_effect=enqueue), patch.object(self.n, 'evaluate_production', side_effect=AssertionError('old evaluator forbidden')):
            result = self.n.run_once(self.archive_path, self.state_path, sender=lambda *x: sent.append(x))
            self.assertEqual(result['sig002_deferred'], 1)
            result = self.n.run_once(self.archive_path, self.state_path, sender=lambda *x: sent.append(x))
            self.assertEqual(result['duplicate'], 1)
            self.insert(11, 'Поднять цену (123456) changed')
            self.assertEqual(self.n.run_once(self.archive_path, self.state_path, sender=lambda *x: sent.append(x))['sig002_deferred'], 1)
        with closing(sqlite3.connect(self.state_path)) as db:
            self.assertEqual(db.execute('select count(*) from notifications').fetchone()[0], 0)
            self.assertEqual(db.execute('select count(*) from sig002_deferred').fetchone()[0], 2)
        self.assertEqual(sent, [])
        # Flag-off never replays a fingerprint already durably deferred.
        with patch.dict(os.environ, {'MSP_SIG002_PRODUCTION_LIVE': '0'}):
            self.assertEqual(self.n.run_once(self.archive_path, self.state_path, sender=lambda *x: sent.append(x))['duplicate'], 1)
        self.assertEqual(sent, [])

    def test_disabled_chain_does_not_fall_back_to_old_report_or_buttons(self):
        self.archive()
        self.insert(11, 'Поднять цену (123456)')
        evidence = [{'decision': 'UNKNOWN', 'reason': 'fixture', 'sku': '123456'}]
        sent = []
        with patch.dict(os.environ, {'MSP_SIG002_PRODUCTION_LIVE': '0', 'MSP_PRICE_BUTTONS_ENABLED': '0'}), patch.object(self.n, 'evaluate_production', return_value=evidence), patch.object(self.n, 'persist_recommendations'):
            with self.assertRaises(RuntimeError):
                self.n.run_once(self.archive_path, self.state_path, sender=lambda *x: sent.append(x) or 70)
        self.assertEqual(sent, [])
        with closing(sqlite3.connect(self.state_path)) as db:
            self.assertEqual(db.execute('select count(*) from notifications').fetchone()[0], 0)

    def test_other_types_unchanged_and_rejected_queue_not_marked_sent(self):
        self.archive()
        sent = []
        self.insert(12, 'Превышен расход по РК')
        with patch.dict(os.environ, {'MSP_SIG002_PRODUCTION_LIVE': '1'}), patch.object(self.n, 'advertising_live_owns', return_value=False), patch.object(self.n, 'enqueue_production_signal', side_effect=AssertionError('not SIG002')):
            self.assertEqual(self.n.run_once(self.archive_path, self.state_path, sender=lambda *x: sent.append(x) or 71)['sent'], 1)
        self.insert(13, 'Поднять цену (999999)')
        with patch.dict(os.environ, {'MSP_SIG002_PRODUCTION_LIVE': '1'}), patch.object(self.n, 'enqueue_production_signal', return_value={'accepted': False, 'reason': 'disabled_or_invalid_settings'}):
            with self.assertRaises(RuntimeError): self.n.run_once(self.archive_path, self.state_path, sender=lambda *x: self.fail('must defer'))
        with closing(sqlite3.connect(self.state_path)) as db:
            self.assertEqual(db.execute('select count(*) from notifications where message_id=13').fetchone()[0], 0)
            self.assertEqual(db.execute('select count(*) from sig002_deferred where message_id=13').fetchone()[0], 0)
        for code, title, pattern in self.n.SIGNALS:
            self.assertEqual(self.n.identify(title)[0], code)
        self.assertIsNone(self.n.identify('ТЕСТ Поднять цену'))

class EndToEndAdapterTests(AdapterFixture):
    def test_fixture_refusal_full_chain_registry_buttons_and_no_replay(self):
        import integration as i
        import worker as w
        from engine import Book
        from datetime import datetime, timezone
        config = json.loads(self.settings.read_text())
        config.update(book_db=str(self.root / 'book.db'), registry_db=str(self.root / 'registry.db'), buttons_db=str(self.root / 'buttons.db'),
                      lock_path=str(self.root / 'worker.lock'))
        self.save(**config)
        book = Book(config['book_db'])
        for handle, uid in i.PINNED_CONTACTS.items():
            book.receive({'message': {'chat': {'type': 'private', 'id': uid}, 'message_id': 1,
                         'from': {'id': uid, 'username': handle}, 'text': '/start'}}, i.BOT_ID)
        item = {'decision': 'RAISE', 'internal_article': 'A.1', 'sku': '123456', 'boundary': '2026-11-12',
                'listings': [{'product_name': 'Fixture item'}], 'rows': [{'source': 'metal', 'assessment': 'after_boundary', 'remaining_qty': '25', 'confirmed_date': '2026-11-14'}]}
        deliveries = []
        def sender(chat, topic, text, **kwargs):
            receipt = {'success': True, 'chat_id': chat, 'thread_id': topic, 'message_id': 100 + len(deliveries), 'text': text,
                       'reply_to_message_id': kwargs.get('reply_to_message_id'), 'reply_markup': kwargs.get('reply_markup')}
            deliveries.append(receipt)
            return receipt
        result = {'outcome': 'refused', 'confirmed_date': None, 'quantity': None, 'evidence_message_ids': [200], 'clarification': None}
        i.enqueue_signal(11, '2026-11-09T09:00:01Z', 'Поднять цену (123456)', settings_path=self.settings)
        with patch.object(i, 'sender', side_effect=sender), patch.object(i, 'evaluator', return_value=[item]), patch.object(w, 'interpret', return_value=result) as interpreter:
            with w.worker_lock(config['lock_path']):
                engine = w.build_engine(config)
                engine.tick()
                self.assertEqual(len(deliveries), 2)
                self.assertEqual(interpreter.call_count, 0)
                uid = i.PINNED_CONTACTS['mvn_antlazer']
                question = next(d for d in deliveries if d['chat_id'] == uid)
                accepted = engine.book.receive({'message': {'chat': {'type': 'private', 'id': uid}, 'message_id': 200,
                    'date': int(datetime.now(timezone.utc).timestamp()), 'from': {'id': uid, 'username': 'mvn_antlazer'},
                    'text': 'Не успеем, не получится', 'reply_to_message': {'chat': {'id': uid}, 'message_id': question['message_id'],
                    'from': {'id': i.BOT_ID, 'is_bot': True}, 'text': question['text']}}}, i.BOT_ID)
                self.assertEqual(accepted['status'], 'accepted')
                engine.tick()
                self.assertEqual(interpreter.call_count, 1)
                self.assertEqual(len(deliveries), 4)
                owner = next(d for d in deliveries if d['chat_id'] == -1002485321031)
                self.assertIsNotNone(owner['reply_markup'])
                engine.tick()
                self.assertEqual(len(deliveries), 4)
                self.assertEqual(interpreter.call_count, 1)
        with closing(sqlite3.connect(config['buttons_db'])) as db:
            self.assertEqual(db.execute('select sent_message_id,state,command_id from price_buttons').fetchone(), (owner['message_id'], 'waiting', None))
        with closing(sqlite3.connect(config['registry_db'])) as db:
            self.assertEqual(db.execute('select text from feedback').fetchone()[0], 'Не успеем, не получится')
            self.assertEqual(db.execute("select count(*) from events where kind='sig002_production_completed'").fetchone()[0], 1)

if __name__ == '__main__':
    unittest.main()

import asyncio
import importlib.util
from pathlib import Path
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).parent

class Plugin(unittest.IsolatedAsyncioTestCase):
    async def test_owned_resume_reader_uses_new_factory_qualname_for_real_adapter_dedup(self):
        spec=importlib.util.spec_from_file_location('owned_resume_plugin_factory',ROOT/'gateway_plugin.py')
        assert spec is not None and spec.loader is not None
        plugin=importlib.util.module_from_spec(spec);spec.loader.exec_module(plugin)
        registered=[]
        plugin.register(types.SimpleNamespace(register_platform_handler=lambda platform,factory:registered.append(factory)))
        self.assertEqual(len(registered),1)
        self.assertEqual(registered[0].__qualname__,'wire_advertising_owned_resume_v2',
                         'The running adapter deduplicates by plugin+qualname, not function object or enable acknowledgement')
        self.assertEqual(plugin.REVISION,2)

    async def test_single_receiver_handler_worker_hot_rewire(self):
        path = ROOT/'gateway_plugin.py'
        self.assertTrue(path.exists(), 'Gateway plugin is not implemented')
        spec = importlib.util.spec_from_file_location('advertising_test_plugin', path)
        plugin = importlib.util.module_from_spec(spec); spec.loader.exec_module(plugin)
        class Handler:
            def __init__(self, kind, callback, block=True):
                self.callback = callback
        class Stop(Exception):
            pass
        modules = {'telegram': types.SimpleNamespace(Update=object), 'telegram.ext': types.SimpleNamespace(TypeHandler=Handler, ApplicationHandlerStop=Stop)}
        previous = {k: sys.modules.get(k) for k in modules}
        sys.modules.update(modules)
        self.addCleanup(lambda: [sys.modules.__setitem__(k,v) if v else sys.modules.pop(k,None) for k,v in previous.items()])
        class Application:
            handlers = {}; bot_data = {}
            def add_handler(self, h, group): self.handlers.setdefault(group, []).append(h)
            def remove_handler(self, h, group): self.handlers[group].remove(h)
        class Runtime:
            ticks = 0
            def admit(self, source): return True
            def tick(self): self.ticks += 1
        async def callback(update, context): pass
        io = types.SimpleNamespace(scan_archive=lambda runtime: None, e=types.SimpleNamespace(now=lambda:'now', build_handler=lambda runtime, stop: callback))
        with tempfile.TemporaryDirectory() as d:
            app, runtime = Application(), Runtime()
            first = plugin.attach(app, runtime, io, Path(d))
            await asyncio.sleep(.02)
            second = plugin.attach(app, runtime, io, Path(d))
            await asyncio.sleep(.02)
            self.assertEqual(len(app.handlers[plugin.GROUP]), 1)
            self.assertTrue(first.cancelled())
            self.assertEqual(sum(t.get_name() == plugin.WORKER and not t.done() for t in asyncio.all_tasks()), 1)
            self.assertGreater(runtime.ticks, 0)
            self.assertTrue((Path(d)/'worker-health.json').exists())
            second.cancel()
            with self.assertRaises(asyncio.CancelledError): await second

    async def test_ordered_dispatch_preserves_existing_archive_collector(self):
        loop = asyncio.get_running_loop()
        slow_callback_duration = loop.slow_callback_duration
        loop.slow_callback_duration = 2
        self.addCleanup(setattr, loop, 'slow_callback_duration', slow_callback_duration)
        import ast
        import logging
        from datetime import datetime, timezone
        from unittest.mock import Mock
        from contextlib import nullcontext
        from telegram import Update, User
        from telegram.ext import Application
        archive_path = Path('/home/hermes/.hermes/plugins/channel_archive/__init__.py')
        tree = ast.parse(archive_path.read_text())
        selected = ast.Module(body=[node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in ('_receive', '_wire_collector_v2', '_read_only')], type_ignores=[])
        captured = []
        ns = dict(__name__='existing_archive_regression', asyncio=asyncio, logging=logging,
                  log=logging.getLogger(__name__), os=__import__('os'), datetime=datetime,
                  timezone=timezone, CHANNEL_ID='-1003375632914', DISCUSSION_ID='-1003493121508',
                  capture=lambda update: captured.append(update.channel_post.message_id) or True,
                  capture_discussion=Mock(), mark=Mock(), stamp=lambda date: date.isoformat(),
                  connect=lambda: nullcontext(Mock()))
        exec(compile(selected, str(archive_path), 'exec'), ns)
        spec = importlib.util.spec_from_file_location('ordered_dispatch_engine', ROOT/'engine.py')
        assert spec is not None and spec.loader is not None
        e = importlib.util.module_from_spec(spec); spec.loader.exec_module(e)
        spec = importlib.util.spec_from_file_location('ordered_dispatch_plugin', ROOT/'gateway_plugin.py')
        assert spec is not None and spec.loader is not None
        plugin = importlib.util.module_from_spec(spec); spec.loader.exec_module(plugin)
        admitted = []
        runtime = types.SimpleNamespace(admit=lambda source: admitted.append(source) or True, tick=lambda: None)
        io = types.SimpleNamespace(scan_archive=lambda runtime: None, e=e)
        app = Application.builder().token('123456:offline-test-token').build()
        app._initialized = True
        app.bot._bot_user = User(123456, 'Offline', True)
        ns['_wire_collector_v2'](app)
        collector = app.handlers[-95][0]
        with tempfile.TemporaryDirectory() as directory:
            task = plugin.attach(app, runtime, io, Path(directory))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError): await task
            for mid, text in [(123, 'Превышен расход по РК\n21_4000'), (124, 'Превышен расход по РК\n9223372036854775808_4000')]:
                update = Update.de_json({'update_id': mid, 'channel_post': {'message_id': mid, 'date': 1796032800, 'chat': {'id': e.CHANNEL, 'type': 'channel', 'title': 'Signals'}, 'text': text}}, app.bot)
                await app.process_update(update)
            self.assertEqual(captured, [123, 124])
            self.assertEqual(len(admitted), 2)
            self.assertIs(app.handlers[-95][0], collector)
            # Actual installed archive hook prevents channel events reaching LLM dispatch.
            event = types.SimpleNamespace(source=types.SimpleNamespace(platform='telegram', chat_id=str(e.CHANNEL)))
            self.assertEqual(ns['_read_only'](event)['action'], 'skip')

    async def test_gateway_activation_requires_explicit_live_mode(self):
        import json
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location('activation_plugin', ROOT/'gateway_plugin.py')
        assert spec is not None and spec.loader is not None
        plugin = importlib.util.module_from_spec(spec); spec.loader.exec_module(plugin)
        cases = [{'enabled': True}, {'enabled': True, 'mode': 'test'},
                 {'enabled': True, 'mode': 'LIVE'}, {'enabled': False, 'mode': 'live'},
                 {'enabled': 1, 'mode': 'live'}, {'enabled': True, 'mode': 'live'}]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(plugin, 'ROOT', root), patch.dict(sys.modules, {'hermes_constants': types.SimpleNamespace(get_hermes_home=lambda: Path('/home/hermes/.hermes'))}):
                for settings in cases:
                    with self.subTest(settings=settings):
                        path = root/'settings.json'
                        path.write_text(json.dumps(settings))
                        expected = settings.get('enabled') is True and settings.get('mode') == 'live'
                        with patch.object(plugin.importlib.util, 'spec_from_file_location', return_value=None) as integration_load:
                            try:
                                plugin.wire_advertising_v1(None, None)
                            except ImportError:
                                pass
                        self.assertEqual(integration_load.called, expected)

    async def test_trusted_channel_ingress_no_llm(self):
        engine_path = ROOT/'engine.py'
        spec = importlib.util.spec_from_file_location('advertising_ingress_test', engine_path)
        e = importlib.util.module_from_spec(spec); spec.loader.exec_module(e)
        self.assertTrue(hasattr(e, 'build_handler'), 'Native ingress not implemented')
        calls = []
        class Runtime:
            def admit(self, source): calls.append(source); return True
        class Stop(Exception): pass
        callback = e.build_handler(Runtime(), Stop)
        from datetime import datetime, timezone
        post = types.SimpleNamespace(chat=types.SimpleNamespace(id=e.CHANNEL), message_id=123, date=datetime.now(timezone.utc), text='Превышен расход по РК\n21_4000', caption=None)
        await callback(types.SimpleNamespace(channel_post=post), None)
        self.assertEqual(len(calls), 1)
        class Duplicate:
            def admit(self, source): return False
        await e.build_handler(Duplicate(), Stop)(types.SimpleNamespace(channel_post=post), None)
        await callback(types.SimpleNamespace(channel_post=None), None)
        self.assertEqual(len(calls), 1)

if __name__ == '__main__': unittest.main()

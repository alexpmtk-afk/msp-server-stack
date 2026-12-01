import asyncio
import importlib.util
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest


class Plugin(unittest.IsolatedAsyncioTestCase):
    async def test_single_native_handler_and_one_worker(self):
        path = Path(__file__).with_name('gateway_plugin.py')
        self.assertTrue(path.exists(), 'gateway plugin is not implemented')
        spec = importlib.util.spec_from_file_location('new_articles_plugin_test', path)
        assert spec is not None and spec.loader is not None
        plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plugin)
        import engine
        class Application:
            def __init__(self):
                self.handlers, self.bot_data = {}, {}
            def add_handler(self, handler, group):
                self.handlers.setdefault(group, []).append(handler)
            def remove_handler(self, handler, group):
                self.handlers[group].remove(handler)
        app = Application()
        runtime = NS(config={'enabled': True}, tick=lambda: None, store=NS(path=Path('unused')))
        io = NS(e=engine, scan_archive=lambda runtime: None)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            one = plugin.attach(app, runtime, io, root)
            await asyncio.sleep(.02)
            two = plugin.attach(app, runtime, io, root)
            await asyncio.sleep(.02)
            self.assertTrue(one.cancelled())
            self.assertFalse(two.done())
            self.assertEqual(len(app.handlers[plugin.GROUP]), 1)
            self.assertTrue((root/'worker-health.json').is_file())
            two.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await two


if __name__ == '__main__':
    unittest.main()

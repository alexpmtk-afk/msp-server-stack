import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('date_upgrade', APP / 'upgrade_freshness.py')
assert SPEC and SPEC.loader
UPGRADE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(UPGRADE)


class UpgradeTests(unittest.TestCase):
    def fixture(self, folder):
        repo = folder / 'repo'
        app = repo / 'apps/checks'
        root = folder / 'state'
        app.mkdir(parents=True)
        (repo / 'deploy/table-checks').mkdir(parents=True)
        (root / 'release').mkdir(parents=True)
        (root / 'runs').mkdir()
        (root / 'runs/old.json').write_text('history must stay')
        for name in ('checks.py', 'runtime.py'):
            (app / name).write_bytes(('new ' + name).encode())
            (root / 'release' / name).write_bytes(('old ' + name).encode())
        before = {name: hashlib.sha256((root / 'release' / name).read_bytes()).hexdigest()
                  for name in ('checks.py', 'runtime.py')}
        (repo / 'deploy/table-checks/release.json').write_text(json.dumps({'freshness_upgrade': {'before_code_sha256': before}}))
        example = json.loads((APP / 'registry.example.json').read_text())
        (app / 'registry.example.json').write_text(json.dumps(example))
        (root / 'release/registry.json').write_text(json.dumps({'sources': [{'id': 'product_price', 'book': 'PRIVATE_CONFIG_UNCHANGED'}]}))
        return app, root

    def run_upgrade(self, app, root, active='inactive'):
        with patch.object(UPGRADE, 'APP', app), patch.object(UPGRADE, 'ROOT', root), \
             patch.object(UPGRADE.subprocess, 'run', return_value=SimpleNamespace(stdout=active)) as process, \
             contextlib.redirect_stdout(io.StringIO()):
            UPGRADE.main()
        return process

    def test_scoped_upgrade_and_repeat_preserve_history_and_private_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, root = self.fixture(Path(tmp))
            self.run_upgrade(app, root)
            cfg = json.loads((root / 'release/registry.json').read_text())
            self.assertEqual(cfg['sources'][0]['book'], 'PRIVATE_CONFIG_UNCHANGED')
            self.assertEqual(cfg['sources'][0]['freshness']['policy'], 'same_moscow_day')
            self.assertEqual((root / 'runs/old.json').read_text(), 'history must stay')
            before = (root / 'upgrades/freshness-20261209/installation.json').read_bytes()
            self.run_upgrade(app, root)
            self.assertEqual((root / 'upgrades/freshness-20261209/installation.json').read_bytes(), before)

    def test_busy_worker_blocks_before_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, root = self.fixture(Path(tmp))
            with self.assertRaises(ValueError):
                self.run_upgrade(app, root, active='active')
            self.assertEqual((root / 'release/checks.py').read_bytes(), b'old checks.py')
            self.assertFalse((root / 'upgrades').exists())

    def test_partial_local_write_failure_rolls_back_without_resetting_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, root = self.fixture(Path(tmp))
            original = UPGRADE.atomic_bytes
            failed = []
            def write(path, value):
                if path == root / 'release/runtime.py' and not failed:
                    failed.append(True)
                    raise OSError('synthetic local write failure')
                return original(path, value)
            with patch.object(UPGRADE, 'atomic_bytes', side_effect=write), self.assertRaises(OSError):
                self.run_upgrade(app, root)
            self.assertEqual((root / 'release/checks.py').read_bytes(), b'old checks.py')
            self.assertEqual((root / 'release/runtime.py').read_bytes(), b'old runtime.py')
            self.assertNotIn('freshness', json.loads((root / 'release/registry.json').read_text())['sources'][0])
            self.assertEqual((root / 'runs/old.json').read_text(), 'history must stay')


if __name__ == '__main__':
    unittest.main()

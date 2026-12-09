import contextlib
import copy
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
SPEC = importlib.util.spec_from_file_location('spp_upgrade', APP / 'upgrade_spp.py')
assert SPEC and SPEC.loader
UPGRADE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(UPGRADE)


class SPPUpgradeTests(unittest.TestCase):
    def fixture(self, path):
        repo, root = path / 'repo', path / 'state'
        app = repo / 'apps/checks'
        app.mkdir(parents=True)
        (repo / 'deploy/table-checks').mkdir(parents=True)
        (root / 'release').mkdir(parents=True)
        (root / 'runs').mkdir()
        (root / 'runs/old.json').write_text('preserve history')
        for name in ('checks.py', 'runtime.py'):
            (app / name).write_bytes(('new ' + name).encode())
            (root / 'release' / name).write_bytes(('old ' + name).encode())
        expected = {n: hashlib.sha256((root / 'release' / n).read_bytes()).hexdigest()
                    for n in ('checks.py', 'runtime.py')}
        (repo / 'deploy/table-checks/release.json').write_text(json.dumps({'spp_upgrade': {'before_code_sha256': expected}}))
        example = json.loads((APP / 'registry.example.json').read_text())
        (app / 'registry.example.json').write_text(json.dumps(example))
        configured = copy.deepcopy(example)
        configured['sources'] = configured['sources'][:1]
        configured['sources'][0]['book'] = 'x' * 24
        (root / 'release/registry.json').write_text(json.dumps(configured))
        bindings = {s['id']: {'book': 'x' * 24, 'tab': s['tab'], 'gid': i + 10}
                    for i, s in enumerate(s for s in example['sources'] if s['id'] in UPGRADE.IDS)}
        (root / 'spp-source-bindings.json').write_text(json.dumps(bindings))
        return app, root

    def run_upgrade(self, app, root):
        with patch.object(UPGRADE, 'APP', app), patch.object(UPGRADE, 'ROOT', root), \
             patch.object(UPGRADE.subprocess, 'run', return_value=SimpleNamespace(stdout='inactive')), \
             contextlib.redirect_stdout(io.StringIO()):
            UPGRADE.main()

    def test_scoped_addition_repeat_and_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, root = self.fixture(Path(tmp))
            self.run_upgrade(app, root)
            cfg = json.loads((root / 'release/registry.json').read_text())
            self.assertEqual([s['id'] for s in cfg['sources']], ['product_price', 'wb_spp', 'oz_spp'])
            self.assertEqual({s['book'] for s in cfg['sources']}, {'x' * 24})
            self.assertEqual((root / 'runs/old.json').read_text(), 'preserve history')
            saved = (root / 'upgrades/spp-20261209/installation.json').read_bytes()
            self.run_upgrade(app, root)
            self.assertEqual((root / 'upgrades/spp-20261209/installation.json').read_bytes(), saved)

    def test_different_workbook_binding_blocks_before_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, root = self.fixture(Path(tmp))
            bindings = json.loads((root / 'spp-source-bindings.json').read_text())
            bindings['wb_spp']['book'] = 'y' * 24
            (root / 'spp-source-bindings.json').write_text(json.dumps(bindings))
            with self.assertRaises(ValueError):
                self.run_upgrade(app, root)
            self.assertEqual((root / 'release/checks.py').read_bytes(), b'old checks.py')
            self.assertFalse((root / 'upgrades').exists())

    def test_interrupted_local_write_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, root = self.fixture(Path(tmp))
            original, failed = UPGRADE.atomic_bytes, []
            def write(path, data):
                if path == root / 'release/runtime.py' and not failed:
                    failed.append(True)
                    raise OSError('synthetic write failure')
                return original(path, data)
            with patch.object(UPGRADE, 'atomic_bytes', side_effect=write), self.assertRaises(OSError):
                self.run_upgrade(app, root)
            self.assertEqual((root / 'release/checks.py').read_bytes(), b'old checks.py')
            self.assertEqual(len(json.loads((root / 'release/registry.json').read_text())['sources']), 1)
            self.assertEqual((root / 'runs/old.json').read_text(), 'preserve history')


if __name__ == '__main__':
    unittest.main()

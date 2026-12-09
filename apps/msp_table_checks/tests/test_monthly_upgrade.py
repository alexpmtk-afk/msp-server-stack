import contextlib
import copy
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('monthly_upgrade', APP / 'upgrade_monthly_reports.py')
assert SPEC and SPEC.loader
UPGRADE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(UPGRADE)


class MonthlyUpgradeTests(unittest.TestCase):
    def test_fresh_installer_payload_imports_without_worktree_modules(self):
        spec = importlib.util.spec_from_file_location('monthly_fresh_install', APP / 'install.py')
        assert spec and spec.loader
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            for name in installer.FILES:
                if name.endswith('.py'):
                    (stage / name).write_bytes((APP / name).read_bytes())
            script = ('import importlib.util; '
                      's=importlib.util.spec_from_file_location("fresh", ' + repr(str(stage / 'runtime.py')) + '); '
                      'm=importlib.util.module_from_spec(s); s.loader.exec_module(m)')
            outcome = subprocess.run([sys.executable, '-I', '-c', script],
                                     capture_output=True, text=True, timeout=20)
            self.assertEqual(outcome.returncode, 0, outcome.stderr)

    def fixture(self, path):
        repo, root = path / 'repo', path / 'state'
        app = repo / 'apps/checks'
        app.mkdir(parents=True)
        (repo / 'deploy/table-checks').mkdir(parents=True)
        (root / 'release').mkdir(parents=True)
        (root / 'runs').mkdir()
        (root / 'runs/old.json').write_text('preserve history')
        for name in UPGRADE.EXISTING | UPGRADE.ADDED:
            (app / name).write_bytes(('new ' + name).encode())
        for name in UPGRADE.EXISTING:
            (root / 'release' / name).write_bytes(('old ' + name).encode())
        expected = {n: hashlib.sha256((root / 'release' / n).read_bytes()).hexdigest()
                    for n in UPGRADE.EXISTING}
        (repo / 'deploy/table-checks/release.json').write_text(json.dumps({
            'monthly_report_upgrade': {'before_code_sha256': expected}}))
        example = json.loads((APP / 'registry.example.json').read_text())
        (app / 'registry.example.json').write_text(json.dumps(example))
        configured = copy.deepcopy(example)
        configured['sources'] = [s for s in configured['sources'] if s['id'] not in UPGRADE.IDS]
        for source in configured['sources']:
            source['book'] = 'x' * 24
        (root / 'release/registry.json').write_text(json.dumps(configured))
        bindings = {s['id']: {'book': 'y' * 24, 'tab': s['tab'], 'gid': i + 10}
                    for i, s in enumerate(s for s in example['sources'] if s['id'] in UPGRADE.IDS)}
        (root / 'monthly-report-source-bindings.json').write_text(json.dumps(bindings))
        return app, root

    def run_upgrade(self, app, root, state='inactive'):
        with patch.object(UPGRADE, 'APP', app), patch.object(UPGRADE, 'ROOT', root), \
             patch.object(UPGRADE.subprocess, 'run', return_value=SimpleNamespace(stdout=state)), \
             contextlib.redirect_stdout(io.StringIO()):
            UPGRADE.main()

    def test_scoped_extension_idempotency_history_and_explicit_other_book(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, root = self.fixture(Path(tmp))
            self.run_upgrade(app, root)
            cfg = json.loads((root / 'release/registry.json').read_text())
            self.assertEqual(len(cfg['sources']), len(json.loads((app / 'registry.example.json').read_text())['sources']))
            self.assertEqual({s['book'] for s in cfg['sources'] if s['id'] in UPGRADE.IDS}, {'y' * 24})
            self.assertEqual({s['book'] for s in cfg['sources'] if s['id'] not in UPGRADE.IDS}, {'x' * 24})
            self.assertEqual((root / 'runs/old.json').read_text(), 'preserve history')
            receipt = root / 'upgrades/monthly-report-20261209/installation.json'
            saved = receipt.read_bytes()
            self.run_upgrade(app, root)
            self.assertEqual(receipt.read_bytes(), saved)

    def test_binding_mismatch_rejected_before_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, root = self.fixture(Path(tmp))
            path = root / 'monthly-report-source-bindings.json'
            bindings = json.loads(path.read_text())
            bindings['oz_finance_laser']['book'] = 'z' * 24
            path.write_text(json.dumps(bindings))
            with self.assertRaises(ValueError):
                self.run_upgrade(app, root)
            self.assertFalse((root / 'upgrades').exists())

    def test_code_drift_and_active_worker_rejected_before_write(self):
        for fault in ('drift', 'active'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as tmp:
                app, root = self.fixture(Path(tmp))
                if fault == 'drift':
                    (root / 'release/checks.py').write_bytes(b'changed elsewhere')
                with self.assertRaises(ValueError):
                    self.run_upgrade(app, root, 'active' if fault == 'active' else 'inactive')
                self.assertFalse((root / 'upgrades').exists())

    def test_interrupted_write_restores_old_files_and_removes_only_new_modules(self):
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
            self.assertEqual((root / 'release/runtime.py').read_bytes(), b'old runtime.py')
            total = len(json.loads((app / 'registry.example.json').read_text())['sources'])
            self.assertEqual(len(json.loads((root / 'release/registry.json').read_text())['sources']), total - len(UPGRADE.IDS))
            self.assertTrue(all(not (root / 'release' / n).exists() for n in UPGRADE.ADDED))
            self.assertEqual((root / 'runs/old.json').read_text(), 'preserve history')


if __name__ == '__main__':
    unittest.main()

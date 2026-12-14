import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from test_runtime import registry
from test_economy_reports import source

APP = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('dynamic_upgrade', APP / 'upgrade_dynamic_articles.py')
assert SPEC and SPEC.loader
UPGRADE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(UPGRADE)


class DynamicUpgradeTests(unittest.TestCase):
    def fixture(self, root):
        (root / 'release').mkdir()
        cfg = registry()
        for market in ('wb', 'oz'):
            for shop in ('ultra', 'laser', 'novok'):
                s = source(market, shop); s['id'] = 'economy_' + market + '_' + shop
                cfg['sources'].append(s)
        (root / 'release/registry.json').write_text(json.dumps(cfg))
        (root / 'release/economy_reports.py').write_bytes(b'# prior module\n')
        (root / 'runs').mkdir(); (root / 'runs/history.json').write_text('{"immutable":true}')
        return cfg, hashlib.sha256(b'# prior module\n').hexdigest()

    def test_scoped_upgrade_and_repeat_preserve_history_and_other_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); cfg, sha = self.fixture(root)
            result = UPGRADE.upgrade(root, sha, lambda: 'inactive')
            self.assertEqual(result['status'], 'INSTALLED')
            after = json.loads((root / 'release/registry.json').read_text())
            self.assertEqual(after['sources'][0], cfg['sources'][0])
            for s in after['sources'][1:]:
                self.assertEqual(s['article_policy'], 'current_rows_v1')
                self.assertTrue(all('articles' not in r for r in s['reports']))
            self.assertEqual((root / 'runs/history.json').read_text(), '{"immutable":true}')
            self.assertEqual(UPGRADE.upgrade(root, sha, lambda: 'inactive')['status'], 'ALREADY_INSTALLED')

    def test_worker_or_module_drift_blocks_without_writes(self):
        for fault in ('worker', 'module'):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp); cfg, sha = self.fixture(root)
                original = (root / 'release/registry.json').read_bytes()
                with self.assertRaises(ValueError):
                    UPGRADE.upgrade(root, '0' * 64 if fault == 'module' else sha,
                                    lambda: 'active' if fault == 'worker' else 'inactive')
                self.assertEqual((root / 'release/registry.json').read_bytes(), original)


if __name__ == '__main__': unittest.main()

"""Offline diagnostics regressions; no main(), Google or sender execution."""
import ast
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any
import unittest

BASE = Path(__file__).resolve().parent


def functions():
    path = os.environ.get('MSP_GREETING_DIAGNOSTIC_SOURCE')
    text = Path(path).read_text() if path else (BASE / 'fixtures' / 'diagnostics.py.txt').read_text()
    nodes: list[ast.stmt] = [n for n in ast.parse(text).body if isinstance(n, ast.FunctionDef) and n.name in ('greeting_overlay', 'group_delivery_matches')]
    scope: dict[str, Any] = {'hashlib': hashlib, 'json': json}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), '<diagnostic-helpers-only>', 'exec'), scope)
    return scope


class Diagnostics(unittest.TestCase):
    def setUp(self):
        self.f = functions()
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR'))
        self.root = Path(self.temp.name)
        (self.root / 'installation.json').write_text('{}')
        (self.root / 'repair-20261127.json').write_text('{}')
        self.sha = hashlib.sha256(b'{}').hexdigest()

    def tearDown(self):
        self.temp.cleanup()

    def overlay(self):
        value = {'policy': 'MSP_GROUP_NAMELESS_GREETING_V1_20261203',
                 'base_installation_sha256': self.sha, 'base_maintenance_sha256': self.sha,
                 'sha256_overrides': {'example.py': {'before_sha256': 'before', 'after_sha256': 'after'}},
                 'legacy_group_deliveries': []}
        (self.root / 'greeting-20261203.json').write_text(json.dumps(value))
        return value

    def test_current_summary_accepted_without_legacy(self):
        self.assertTrue(self.f['group_delivery_matches'](('SENT', '10', 'Привет!\nNEW'), '2026-12-03', 1, lambda n: 'Привет!\nNEW', []))

    def test_historical_delivery_requires_exact_pinned_evidence(self):
        text = 'HISTORICAL EXACT SAVED TEXT'
        row = {'day': '2026-11-27', 'message_id': '10', 'added_rows': 1,
               'summary_sha256': hashlib.sha256(text.encode()).hexdigest()}
        match = self.f['group_delivery_matches']
        self.assertTrue(match(('SENT', '10', text), '2026-11-27', 1, lambda n: 'NEW', [row]))
        for delivery, day, count in [(('SENT', '11', text), '2026-11-27', 1),
                                     (('SENT', '10', text), '2026-12-03', 1),
                                     (('SENT', '10', text), '2026-11-27', 2),
                                     (('SENT', '10', text + '!'), '2026-11-27', 1)]:
            with self.subTest(delivery=delivery, day=day, count=count):
                self.assertFalse(match(delivery, day, count, lambda n: 'NEW', [row]))
        self.assertFalse(match(('SENT', '10', text), '2026-11-27', 1, lambda n: 'NEW', []))

    def test_absent_overlay_does_not_change_base_hashes(self):
        hashes = {'example.py': 'before'}
        actual, legacy = self.f['greeting_overlay'](self.root, hashes)
        self.assertEqual(actual, hashes)
        self.assertEqual(legacy, [])

    def test_valid_overlay_preserves_input_and_unrelated_hash(self):
        self.overlay()
        hashes = {'example.py': 'before', 'unrelated.py': 'untouched'}
        actual, legacy = self.f['greeting_overlay'](self.root, hashes)
        self.assertEqual(actual, {'example.py': 'after', 'unrelated.py': 'untouched'})
        self.assertEqual(hashes['example.py'], 'before')

    def test_overlay_rejects_base_or_expected_previous_hash_drift(self):
        self.overlay()
        with self.assertRaises(AssertionError):
            self.f['greeting_overlay'](self.root, {'example.py': 'different'})
        (self.root / 'repair-20261127.json').write_text('{"changed":true}')
        with self.assertRaises(AssertionError):
            self.f['greeting_overlay'](self.root, {'example.py': 'before'})

    def test_overlay_cannot_add_unknown_target(self):
        self.overlay()
        with self.assertRaises(AssertionError):
            self.f['greeting_overlay'](self.root, {'unrelated.py': 'untouched'})


if __name__ == '__main__':
    unittest.main()

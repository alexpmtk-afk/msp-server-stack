"""Live advertising must own its reports, not duplicate legacy simulations."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('advertising_notifier_handoff', ROOT / 'apps/msp_signal_notify/notify.py')
assert SPEC is not None and SPEC.loader is not None
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)

class AdvertisingHandoffTests(unittest.TestCase):
    def test_live_settings_take_ownership_only_of_advertising(self):
        self.assertTrue(hasattr(m, 'advertising_live_owns'), 'No advertising live handoff')
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / 'settings.json'
            settings.write_text(json.dumps({'enabled': True, 'mode': 'live'}))
            for code in ('SIG-021', 'SIG-022'):
                self.assertTrue(m.advertising_live_owns(code, settings))
            self.assertFalse(m.advertising_live_owns('SIG-002', settings))
    def test_absent_settings_preserve_legacy(self):
        self.assertTrue(hasattr(m, 'advertising_live_owns'))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(m.advertising_live_owns('SIG-021', Path(tmp) / 'missing'))
    def test_corrupt_existing_settings_never_restore_false_simulation(self):
        self.assertTrue(hasattr(m, 'advertising_live_owns'))
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / 'settings.json'; settings.write_text('{')
            with self.assertRaises((ValueError, RuntimeError)):
                m.advertising_live_owns('SIG-021', settings)
    def test_scan_does_not_send_simulations_when_live_owns(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive, state = Path(tmp) / 'archive.db', Path(tmp) / 'state.db'
            with sqlite3.connect(archive) as c:
                c.execute('CREATE TABLE messages(chat_id TEXT,message_id INTEGER,text TEXT,last_received_utc TEXT)')
            m.run_once(archive, state, sender=lambda *a: self.fail('baseline send'))
            with sqlite3.connect(archive) as c:
                for mid, title in enumerate(('Превышен расход по РК', 'Аномально высокий ДРР'), 1):
                    c.execute('INSERT INTO messages VALUES(?,?,?,?)', (m.CHANNEL_ID, mid, title + '\n12345678_0.5', '2099-01-01T00:00:00Z'))
            with patch.object(m, 'advertising_live_owns', return_value=True, create=True):
                result = m.run_once(archive, state, sender=lambda *a: self.fail('Legacy advertising send'))
            self.assertEqual(result['sent'], 0)
            self.assertEqual(result['advertising_deferred'], 2)

if __name__ == '__main__': unittest.main()

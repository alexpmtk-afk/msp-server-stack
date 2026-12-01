"""New structured action fields remain compatible with old writers."""
import importlib.util
import inspect
import json
from contextlib import closing
from pathlib import Path
import tempfile
import subprocess
import sys
import unittest

spec = importlib.util.spec_from_file_location('registry_under_test', Path(__file__).with_name('registry.py'))
assert spec is not None and spec.loader is not None
registry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(registry)


class StructuredActionTests(unittest.TestCase):
    def test_preserves_fields_and_unknown_without_changing_legacy_job_key(self):
        self.assertIn('structured', inspect.signature(registry.record_action).parameters)
        with tempfile.TemporaryDirectory() as folder, closing(registry.connect(Path(folder) / 'registry.sqlite3')) as db:
            sid = registry.ingest_signal(db, {'message_id': 1, 'date_utc': '2026-11-17T05:00:00+00:00',
                'text': 'Нужно обнулить FBS для распродажи FBO\noz_laser_A.001'})[0]
            details = {'sku': '001234567', 'product_name': 'Изделие', 'stock_before': 0,
                       'stock_after': None, 'external_job_id': 'eb9444bc-4a79-4aae-a13f-124fc8b469d7',
                       'warehouse_id': 42, 'verification_at': '2026-11-17T08:00:00+03:00'}
            registry.record_action(db, sid, 'local-key', 'A.001', 'oz', 'laser', 'pending',
                                   'проверяем', 'fixture evidence', structured=details)
            row = db.execute('SELECT * FROM actions').fetchone()
            self.assertEqual(row['job_id'], 'local-key')
            self.assertEqual(json.loads(row['evidence_json'])['structured_details'], details)
            self.assertEqual(json.loads(row['evidence_json'])['evidence'], 'fixture evidence')
            db.commit()
            result = subprocess.run([sys.executable, str(Path(__file__).with_name('registry.py')),
                '--db', str(Path(folder) / 'registry.sqlite3'), 'record-action', '--id', str(sid),
                '--key', 'cli-key', '--offer', 'A.001', '--marketplace', 'oz', '--cabinet', 'laser',
                '--status', 'pending', '--detail', 'читаем', '--evidence', 'fixture',
                '--sku', '001234567', '--stock-before', '0'], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            cli = db.execute("SELECT evidence_json FROM actions WHERE source_key='manual:cli-key'").fetchone()[0]
            self.assertEqual(json.loads(cli)['structured_details'], {'sku': '001234567', 'stock_before': 0})
            count = db.execute('SELECT COUNT(*) FROM events').fetchone()[0]
            with self.assertRaises(ValueError):
                registry.record_action(db, sid, 'bad', 'A.001', 'oz', 'laser', 'pending', 'x', 'e',
                                       structured={'external_job_id': 'not-a-uuid'})
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], count)

    def test_legacy_signature_keeps_existing_contract(self):
        with tempfile.TemporaryDirectory() as folder, closing(registry.connect(Path(folder) / 'registry.sqlite3')) as db:
            sid = registry.ingest_signal(db, {'message_id': 2, 'date_utc': '2026-11-17T05:00:00+00:00',
                'text': 'Карточки с обнуленными остатками\noz_laser_123456_Изделие'})[0]
            registry.record_action(db, sid, 'old', 'A.001', 'oz', 'laser', 'failed', 'причина', 'evidence')
            self.assertEqual(db.execute('SELECT status FROM actions').fetchone()[0], 'failed')


if __name__ == '__main__':
    unittest.main()

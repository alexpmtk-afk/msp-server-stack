import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

ROOT = Path(__file__).parent

class Release(unittest.TestCase):
    def test_dry_prerequisites_no_db_schema_changes_and_install_backup(self):
        path = ROOT/'release.py'
        self.assertTrue(path.exists(), 'Release gate not implemented')
        spec = importlib.util.spec_from_file_location('advertising_test_release', path)
        release = importlib.util.module_from_spec(spec); spec.loader.exec_module(release)
        with tempfile.TemporaryDirectory() as directory:
            d = Path(directory)
            db, archive = d/'shared.sqlite3', d/'archive.sqlite3'
            from contextlib import closing
            with closing(sqlite3.connect(db)) as c:
                c.executescript('CREATE TABLE signals(id INTEGER); CREATE TABLE actions(id INTEGER); CREATE TABLE events(id INTEGER); CREATE TABLE subjects(id INTEGER); CREATE TABLE links(id INTEGER); INSERT INTO signals VALUES(42);')
            with closing(sqlite3.connect(archive)) as c:
                c.executescript('CREATE TABLE messages(chat_id TEXT,message_id INTEGER); INSERT INTO messages VALUES("-1003375632914",123);')
            settings = {'enabled': False, 'mode': 'live', 'cutoff_at': '2026-11-30T09:00:00Z', 'cutoff_message_id': 123, 'cabinet_blocks': {'LM':2, 'НМБ':3, 'UW':1}}
            before = db.read_bytes()
            for mode in (None, 'test', 'LIVE'):
                invalid = dict(settings)
                if mode is None:
                    invalid.pop('mode')
                else:
                    invalid['mode'] = mode
                with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, 'mode'):
                    release.prerequisites(invalid, db, archive)
            self.assertEqual(db.read_bytes(), before)
            report = release.prerequisites(settings, db, archive)
            self.assertTrue(report['ready'])
            self.assertEqual(db.read_bytes(), before)
            root, plugin = d/'runtime', d/'plugin'
            receipt = release.install(settings, root, plugin, db, archive, run_tests=False)
            self.assertFalse(receipt['activated'])
            self.assertTrue(Path(receipt['backup']) .is_file())
            with closing(sqlite3.connect(db)) as c:
                self.assertEqual(c.execute('SELECT id FROM signals').fetchall(), [(42,)])
                self.assertEqual(c.execute('SELECT COUNT(*) FROM advertising_items').fetchone()[0], 0)
            self.assertFalse(json.loads((root/'settings.json').read_text())['enabled'])
            self.assertEqual(receipt['files']['engine.py'], release.sha(root/'engine.py'))
            with self.assertRaises(FileExistsError):
                release.install(settings, root, plugin, db, archive, run_tests=False)

if __name__ == '__main__': unittest.main()

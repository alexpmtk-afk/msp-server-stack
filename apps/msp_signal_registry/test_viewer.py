import importlib.util
import sqlite3
from contextlib import closing
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('viewer', Path(__file__).with_name('viewer.py'))


class ViewerTests(unittest.TestCase):
    def load(self):
        self.assertTrue(Path(__file__).with_name('viewer.py').exists())
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_moscow_day_and_export_do_not_change_database(self):
        viewer = self.load()
        with tempfile.TemporaryDirectory() as folder, closing(sqlite3.connect(':memory:')) as db:
            db.row_factory = sqlite3.Row
            db.execute('CREATE TABLE rows(signal_id INTEGER, received_at TEXT, signal_type TEXT, internal_article TEXT, sku TEXT, product_name TEXT, status TEXT)')
            db.executemany('INSERT INTO rows VALUES(?,?,?,?,?,?,?)', [
                (1, '2026-11-16T21:30:00+00:00', 'SIG-016', 'A.001', '0012345', 'Изделие', None),
                (2, '2026-11-16T20:59:00+00:00', 'SIG-015', 'A.002', '0023456', '<b>текст</b>', 'pending'),
            ])
            db.execute('CREATE VIEW v_unified_signal_journal AS SELECT * FROM rows')
            db.commit()
            rows = viewer.read_rows(db, day='2026-11-17')
            self.assertEqual([r['signal_id'] for r in rows], [1])
            before = db.total_changes
            report = viewer.export_reports(db, Path(folder), today='2026-11-17')
            self.assertEqual(report['rows'], 2)
            self.assertEqual(report['today_rows'], 1)
            self.assertEqual(db.total_changes, before)
            self.assertIn('0012345', (Path(folder) / 'today.csv').read_text(encoding='utf-8-sig'))
            html = (Path(folder) / 'journal.html').read_text()
            self.assertIn('&lt;b&gt;текст&lt;/b&gt;', html)
            self.assertNotIn('<b>текст</b>', html)
            stat = (Path(folder) / 'journal.csv').stat().st_mtime_ns
            viewer.export_reports(db, Path(folder), today='2026-11-17')
            self.assertEqual((Path(folder) / 'journal.csv').stat().st_mtime_ns, stat)


if __name__ == '__main__':
    unittest.main()

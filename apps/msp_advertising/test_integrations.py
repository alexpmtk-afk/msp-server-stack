import importlib.util
import sys
import os
from pathlib import Path
import unittest
from contextlib import closing

ROOT = Path(__file__).parent

def load_io():
    path = ROOT/'integrations.py'
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location('advertising_test_integrations', path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def cell(value=None, formula=None, error=None):
    effective = {'errorValue': error} if error else {'numberValue' if type(value) in (int, float) else 'stringValue': value} if value is not None else {}
    return {'effectiveValue': effective, 'userEnteredValue': {'formulaValue': formula} if formula else dict(effective)}


def grid():
    headers = ['юр.лицо', 'ID РК', 'статус', 'контроль статуса', 'потратили (импорт)', 'заработали (импорт)', 'ДРР']
    values = ['LM', 21, 'активна', 'не трогать', 4000, 12000, .3]
    return {'sheets': [{'properties': {'sheetId': 1533871927, 'title': 'Общие данные'}, 'data': [{'rowData': [{'values': [cell(h) for h in headers]}, {'values': [cell(v) for v in values]}]}]}]}


class Integration(unittest.TestCase):
    def test_pause_snapshot_retains_month_sku_manual_controls_for_owned_resume(self):
        from test_daily_google import grid as period_grid
        io = load_io()
        assert io is not None
        data = period_grid()
        rows = data['sheets'][0]['data'][0]['rowData']
        rows[0]['values'][7:10] = [cell('sku (импорт)'),cell('комментарии '),cell('комментарии')]
        rows[1]['values'][7:10] = [cell(456),cell('исходный комментарий'),cell(None)]
        result = io.extract_row(data,21,{'LM':2})
        self.assertEqual(result.get('analysis_month'),'2026-11')
        self.assertTrue(result.get('analysis_period_verified'),'pause comparison period must include verified import controls')
        self.assertEqual(result.get('sku'),456)
        self.assertEqual(result.get('import_status'),'активна')
        self.assertEqual(result.get('resume_controls'),{'комментарии ':'исходный комментарий','комментарии':None})
        data['sheets'][1]['data'][0]['rowData'][0]['values'][3]=cell('дек-26 Затраты, ₽.')
        self.assertFalse(io.extract_row(data,21,{'LM':2}).get('analysis_period_verified'))
        rows[0]['values'][18] = cell(error={'type':'N_A'})
        self.assertIsNone(io.extract_row(data,21,{'LM':2}).get('analysis_month'))

    def test_full_named_grid_preserves_formula_text_error_and_unique_identity(self):
        io = load_io()
        self.assertIsNotNone(io, 'Google/archive integrations are not implemented')
        data = grid()
        data['sheets'][0]['data'][0]['rowData'][1]['values'][-1] = cell('Ошибка!', '=IFERROR(K2/L2;"Ошибка!")')
        row = io.extract_row(data, 21, {'LM': 2})
        self.assertEqual(row['expected_blockid'], 2)
        self.assertEqual(row['status_column'], 2)
        self.assertEqual(row['drr'], 'Ошибка!')
        self.assertIsNone(row['drr_error'])
        self.assertEqual(row['orders_sum'], 12000)
        self.assertIn('IFERROR', row['drr_formula'])
        data['sheets'][0]['data'][0]['rowData'][1]['values'][-1] = cell(error={'type': 'DIVIDE_BY_ZERO', 'message': 'division'})
        row = io.extract_row(data, 21, {'LM': 2})
        self.assertEqual(row['drr_error']['type'], 'DIVIDE_BY_ZERO')
        self.assertIsNone(row['drr'])
        data['sheets'][0]['data'][0]['rowData'].append(data['sheets'][0]['data'][0]['rowData'][1])
        with self.assertRaisesRegex(ValueError, 'campaign'):
            io.extract_row(data, 21, {'LM': 2})

    def test_google_writes_only_status_relocates_row_and_preserves_control(self):
        io = load_io()
        self.assertTrue(hasattr(io, 'Google'), 'Google writer not implemented')
        data, writes = grid(), []
        def request(url, headers, body=None):
            if '/drive/' in url:
                return {'id': io.BOOK, 'capabilities': {'canEdit': True}}
            if body is None:
                return data
            writes.append(body)
            return {'replies': [{}]}
        g = io.Google({'LM': 2}, request=request, headers={'Authorization': 'test'}, writer_headers=lambda: {'Authorization': 'test-write'})
        before = g.snapshot(21)
        data['sheets'][0]['data'][0]['rowData'].insert(1, {'values': []})
        g.apply(21, before)
        request_body = writes[0]['requests'][0]['updateCells']
        self.assertEqual(request_body['range'], {'sheetId': io.SHEET_ID, 'startRowIndex': 2, 'endRowIndex': 3, 'startColumnIndex': 2, 'endColumnIndex': 3})
        self.assertEqual(request_body['fields'], 'userEnteredValue')
        self.assertEqual(request_body['rows'], [{'values': [{'userEnteredValue': {'stringValue': io.e.PAUSED}}]}])
        self.assertEqual(len(writes), 1)
        data['sheets'][0]['data'][0]['rowData'][2]['values'][0] = cell('other cabinet')
        with self.assertRaises(ValueError):
            g.apply(21, before)
        self.assertEqual(len(writes), 1)

    def test_archive_cutoff_and_trusted_automatic_discussion_parent(self):
        import tempfile, sqlite3, json
        io = load_io()
        self.assertTrue(hasattr(io, 'scan_archive'), 'Archive ingress not implemented')
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory)/'archive.sqlite3'
            with closing(sqlite3.connect(archive)) as c, c:
                c.executescript('CREATE TABLE messages(chat_id TEXT,message_id INTEGER,date_utc TEXT,text TEXT); CREATE TABLE discussion(message_id INTEGER,channel_post_id INTEGER,automatic INTEGER,author_json TEXT,text TEXT);')
                c.execute('INSERT INTO messages VALUES(?,?,?,?)', (str(io.e.CHANNEL), 12, '2026-11-30T09:00:00Z', 'Превышен расход по РК\n21_4000'))
                c.execute('INSERT INTO discussion VALUES(?,?,?,?,?)', (512,12,1,json.dumps({'sender_chat_id':io.e.CHANNEL}),'Превышен расход по РК\n21_4000'))
            class Runtime:
                config = {'cutoff_message_id': 10}
                sources = []
                def admit(self, source):
                    self.sources.append(source)
            r = Runtime()
            io.scan_archive(r, archive)
            self.assertEqual(len(r.sources), 1)
            self.assertEqual(io.discussion_root(12, r.sources[0]['text'], archive), 512)
            with closing(sqlite3.connect(archive)) as c, c:
                c.execute('UPDATE discussion SET author_json=?', (json.dumps({'sender_chat_id':123}),))
            with self.assertRaises(ValueError):
                io.discussion_root(12, r.sources[0]['text'], archive)

    def test_bridge_campaign_identity_no_synthetic_sku(self):
        import tempfile, sqlite3, json
        io = load_io()
        self.assertTrue(hasattr(io, 'Bridge'), 'Registry bridge not implemented')
        io.REGISTRY_MODULE = Path(os.environ.get('ADVERTISING_REGISTRY_SOURCE', str(io.REGISTRY_MODULE)))
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory)/'registry.sqlite3'
            registry = io.load('advertising_fixture_registry', io.REGISTRY_MODULE)
            c = registry.connect(db); c.close()
            bridge = io.Bridge(db)
            source = {'id': 1, 'message_id': 12345, 'signal_type': 'SIG-021', 'source_json': json.dumps({'date_utc': '2026-11-30T09:00:00Z', 'text': 'Превышен расход по РК\n21_4000'})}
            item = {'source_id': 1, 'campaign_id': 21, 'episode_id': 9, 'business_state': 'paused', 'snapshot_json': json.dumps({'cabinet': 'LM', 'expected_blockid': 2}), 'result_json': json.dumps({'status': 'paused', 'detail': 'Пауза WB подтверждена', 'pause': {'blockid':2}, 'google_verified': True})}
            bridge.project(source, item)
            bridge.project(source, item)
            with closing(sqlite3.connect(db)) as c, c:
                self.assertEqual(c.execute('SELECT kind,value FROM subjects').fetchall(), [('advertising_campaign', '21')])
                self.assertEqual(c.execute('SELECT COUNT(*) FROM actions').fetchone()[0], 1)
                self.assertEqual(c.execute('SELECT offer_id FROM actions').fetchone()[0], '21')
                evidence = json.loads(c.execute('SELECT evidence_json FROM actions').fetchone()[0])
                self.assertEqual(json.loads(evidence['evidence'])['campaign_id'], 21)
                self.assertEqual(evidence['structured_details']['campaign_id'], '21')
                self.assertEqual(evidence['structured_details']['operation_kind'], 'advertising_pause')
                self.assertEqual(c.execute('SELECT cabinet FROM actions').fetchone()[0], '2')
                self.assertNotIn('sku', evidence)

if __name__ == '__main__':
    unittest.main()

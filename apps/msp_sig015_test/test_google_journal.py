"""Hermetic journal contract tests; never imports or calls live credentials."""
import sqlite3
import unittest
from datetime import datetime, timezone
from typing import Any

try:
    from . import google_journal as journal
except ImportError:
    import google_journal as journal


class MemorySheets:
    def __init__(self):
        self.rows = []
        self.source = [['oz', 'ultra', '000123', 'a', 'name', '9', '0', '2']]
        self.calls = 0
        self.lost = False
        self.partial = False
        self.bad_headers = False
        self.modern = False

    def metadata(self):
        return {'sheets': [{'properties': {'sheetId': 0, 'title': 'журнал'}},
                           {'properties': {'sheetId': 1707372995, 'title': 'обнуленные остатки'}}]}

    def get(self, area):
        if area == "'обнуленные остатки'!A:H":
            return {'values': [list(journal.SOURCE_HEADERS)] + self.source}
        if area == "'журнал'!A:J":
            headers: list[str] = list(journal.JOURNAL_HEADERS)
            if self.modern:
                headers[8:10] = ['остаток ФБО', 'действия']
            if self.bad_headers:
                headers[9] = 'неизвестный столбец'
            return {'values': [headers] + [r[:] for r in self.rows]}
        number = int(area.split('!A')[1].split(':')[0])
        row = self.rows[number - 2][:]
        if self.partial:
            row = row[:8]
        # Google omits trailing blank cells, including J.
        while row and row[-1] == '':
            row.pop()
        return {'values': [row]}

    def append(self, row):
        self.calls += 1
        self.rows.append(row[:])
        if self.lost:
            raise TimeoutError('response lost')
        n = len(self.rows) + 1
        return {'updates': {'updatedRows': 1, 'updatedRange': f"'журнал'!A{n}:J{n}"}}


class JournalTests(unittest.TestCase):
    def test_transport_writes_numeric_sku_for_append_and_update(self):
        import json
        requests=[]
        transport=journal.ServiceAccountSheets(token_provider=lambda write:'fixture-not-a-token')
        def http(url,**kwargs):
            requests.append((url,kwargs))
            return {'updates':{'updatedRange':"'журнал'!A609:J609",'updatedRows':1}}
        transport._http=http
        row=['23.11.26','wb','novok','800041043','DON.0203','name',4,2,0,'action']
        transport.append(row)
        self.assertIs(type(json.loads(requests[0][1]['data'])['values'][0][3]),int)
        self.assertEqual(json.loads(requests[0][1]['data'])['values'][0][3],800041043)
        self.assertEqual(row[3],'800041043')
        transport.update("'журнал'!A609:J609",row)
        values=[json.loads(k['data'])['values'][0][3] for _,k in requests if 'values' in json.loads(k['data'])]
        self.assertEqual(values,[800041043,800041043])
        formats=[json.loads(k['data']) for url,k in requests if url.endswith(':batchUpdate')]
        self.assertEqual(len(formats),2)
        for payload in formats:
            cell=payload['requests'][0]['repeatCell']
            self.assertEqual(cell['range'],dict(sheetId=0,startRowIndex=608,endRowIndex=609,startColumnIndex=3,endColumnIndex=4))
            self.assertEqual(cell['cell']['userEnteredFormat']['numberFormat'],dict(type='NUMBER',pattern='0'))

    def test_transport_readback_rejects_text_sku(self):
        transport=journal.ServiceAccountSheets(token_provider=lambda write:'fixture-not-a-token')
        def http(url,**kwargs):
            if '/values/' in url:return {'values':[['23.11.26','wb','novok','800041043']]}
            return {'sheets':[{'properties':{'sheetId':0},'data':[{'rowData':[{'values':[{'userEnteredValue':{'stringValue':'800041043'}}]}]}]}]}
        transport._http=http
        with self.assertRaises(ValueError):transport.get("'журнал'!A609:J609")

    def setUp(self):
        self.assertIsNotNone(journal, 'GoogleJournal implementation missing')
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.transport = MemorySheets()
        self.item: dict[str, Any] = {'item_key': 'signal:1:oz:ultra:000123', 'marketplace': 'oz',
                     'store': 'ultra', 'sku': '000123'}
        self.clock = lambda: datetime(2026, 11, 20, 22, 30, tzinfo=timezone.utc)
        self.adapter = journal.GoogleJournal(self.db, transport=self.transport, clock=self.clock)

    def test_approved_existing_J_action_preserves_I_fbo(self):
        self.transport.modern = True
        self.adapter = journal.GoogleJournal(self.db, transport=self.transport, clock=self.clock, action_column='J')
        snapshot = self.adapter.source_snapshot(self.item)
        evidence = dict(source_snapshot=dict(sheet_snapshot=snapshot), facts=['situation4'])
        result = self.adapter.append(self.item, evidence, journal.CASE4_ACTION)
        self.assertEqual(result['state'], 'confirmed')
        self.assertEqual(self.transport.rows[0][8], '2')
        self.assertEqual(self.transport.rows[0][9], journal.CASE4_ACTION)
        restarted = journal.GoogleJournal(self.db, transport=self.transport, clock=self.clock, action_column='J')
        self.assertEqual(restarted.append(self.item, evidence, journal.CASE4_ACTION)['state'], 'confirmed')
        self.assertEqual(self.transport.calls, 1)

    def test_append_verified_and_original_snapshot(self):
        snapshot = self.adapter.capture_source(self.item)
        result = self.adapter.append(self.item, {'journal_source_snapshot': snapshot,
                                               'final': {'company': 5, 'fbs': 3}}, 'action')
        self.assertEqual(result['state'], 'confirmed')
        self.assertEqual(self.transport.calls, 1)
        self.assertEqual(self.transport.rows[0], ['21.11.2026', 'oz', 'ultra', '000123',
                                                'a', 'name', '9', '0', 'action', ''])
        saved = self.adapter.status(self.item['item_key'])
        assert saved is not None
        self.assertEqual(saved['source_snapshot']['values'][5:7], ['9', '0'])
        self.assertEqual(saved['evidence']['final']['fbs'], 3)

    def test_restart_never_reappends(self):
        snapshot = self.adapter.source_snapshot(self.item)
        evidence = {'source_snapshot': {'sheet_snapshot': snapshot}}
        self.assertEqual(self.adapter.append(self.item, evidence, 'action')['state'], 'confirmed')
        restarted = journal.GoogleJournal(self.db, transport=self.transport, clock=self.clock)
        self.assertEqual(restarted.append(self.item, evidence, 'action')['state'], 'confirmed')
        self.assertEqual(self.transport.calls, 1)

    def test_response_lost_then_readonly_reconcile(self):
        evidence = {'source_snapshot': {'sheet_snapshot': self.adapter.source_snapshot(self.item)}}
        self.transport.lost = True
        result = self.adapter.append(self.item, evidence, 'action')
        self.assertEqual(result['state'], 'uncertain')
        restarted = journal.GoogleJournal(self.db, transport=self.transport, clock=self.clock)
        self.assertEqual(restarted.reconcile(self.item['item_key'])['state'], 'confirmed')
        self.assertEqual(self.transport.calls, 1)

    def test_header_drift_blocks_write(self):
        evidence = {'source_snapshot': {'sheet_snapshot': self.adapter.source_snapshot(self.item)}}
        self.transport.bad_headers = True
        result = self.adapter.append(self.item, evidence, 'action')
        self.assertEqual(result['state'], 'failed')
        self.assertEqual(self.transport.calls, 0)
        self.assertIn('header', result['reason'].lower())

    def test_missing_source_keeps_original_quantities_blank(self):
        self.transport.source = []
        snapshot = self.adapter.source_snapshot(self.item)
        self.assertEqual(snapshot['state'], 'unknown')
        self.assertIn('reason', snapshot)
        evidence = {'source_snapshot': {'sheet_snapshot': snapshot}, 'final': {'company': 99, 'fbs': 8}}
        result = self.adapter.append(self.item, evidence, 'action')
        self.assertEqual(result['state'], 'confirmed')
        self.assertEqual(self.transport.rows[0][6:8], ['', ''])
        self.assertIn('original_quantity_reason', result)

    def test_real_transport_raw_write_has_no_retry(self):
        calls = []
        class FailingOpener:
            def open(self, request, timeout):
                calls.append((request, timeout))
                raise TimeoutError('token-like-secret-must-not-leak')
        transport = journal.ServiceAccountSheets(opener=FailingOpener(),
                                                  token_provider=lambda write: 'not-a-real-token')
        with self.assertRaisesRegex(RuntimeError, '^Google transport unavailable: TimeoutError$'):
            transport.append(['date', 'oz', 'ultra', '123', '=text', 'name', '9', '0', 'action', ''])
        self.assertEqual(len(calls), 1)
        request, timeout = calls[0]
        self.assertEqual(request.method, 'POST')
        self.assertIn('valueInputOption=RAW', request.full_url)
        self.assertIn('insertDataOption=INSERT_ROWS', request.full_url)
        import json
        self.assertEqual(json.loads(request.data)['values'][0][3], 123)
        self.assertEqual(json.loads(request.data)['values'][0][9], '')
        self.assertLessEqual(timeout, 60)

    def test_new_original_signal_may_append_identical_business_row(self):
        evidence = {'source_snapshot': {'sheet_snapshot': self.adapter.source_snapshot(self.item)}}
        self.transport.rows.append(['21.11.2026', 'oz', 'ultra', '000123', 'a', 'name', '9', '0', 'action', ''])
        result = self.adapter.append(self.item, evidence, 'action')
        self.assertEqual(result['state'], 'confirmed')
        self.assertEqual(self.transport.calls, 1)
        second = dict(self.item, item_key='signal:2:oz:ultra:000123')
        snapshot = self.adapter.source_snapshot(second)
        self.assertEqual(self.adapter.append(second, {'source_snapshot': {'sheet_snapshot': snapshot}}, 'action')['state'], 'confirmed')
        self.assertEqual(self.transport.calls, 2)
        self.assertEqual(len(self.transport.rows), 3)

    def test_changed_action_cannot_reuse_success(self):
        evidence = {'source_snapshot': {'sheet_snapshot': self.adapter.source_snapshot(self.item)}}
        self.adapter.append(self.item, evidence, 'first action')
        self.assertEqual(self.adapter.append(self.item, evidence, 'different action')['state'], 'conflict')
        self.assertEqual(self.transport.calls, 1)
        saved = self.adapter.status(self.item['item_key'])
        assert saved is not None
        self.assertEqual(saved['state'], 'confirmed')

    def test_state_transitions_preserve_append_only_history(self):
        evidence = {'source_snapshot': {'sheet_snapshot': self.adapter.source_snapshot(self.item)}}
        self.transport.lost = True
        self.adapter.append(self.item, evidence, 'action')
        self.adapter.reconcile(self.item['item_key'])
        states = [row[0] for row in self.db.execute('SELECT state FROM sig015_google_journal_events WHERE item_key=? ORDER BY event_id', (self.item['item_key'],))]
        self.assertEqual(states[0], 'uncertain')
        self.assertEqual(states[-1], 'confirmed')
        self.assertGreaterEqual(len(states), 3)

    def test_situation4_rejects_noncanonical_action(self):
        evidence = {'facts': ['situation4'], 'source_snapshot': {'sheet_snapshot': self.adapter.source_snapshot(self.item)}}
        result = self.adapter.append(self.item, evidence, 'Программа Маркетплейсы не распределила остаток')
        self.assertEqual(result['state'], 'failed')
        self.assertEqual(self.transport.calls, 0)

    def test_partial_readback_never_confirms(self):
        evidence = {'source_snapshot': {'sheet_snapshot': self.adapter.source_snapshot(self.item)}}
        self.transport.partial = True
        self.assertEqual(self.adapter.append(self.item, evidence, 'action')['state'], 'uncertain')
        self.assertEqual(self.adapter.reconcile(self.item['item_key'])['state'], 'uncertain')
        self.assertEqual(self.transport.calls, 1)
        self.transport.partial = False
        self.assertEqual(self.adapter.reconcile(self.item['item_key'])['state'], 'confirmed')

    def test_duplicate_matching_rows_after_lost_response_conflict(self):
        evidence = {'source_snapshot': {'sheet_snapshot': self.adapter.source_snapshot(self.item)}}
        self.transport.lost = True
        self.adapter.append(self.item, evidence, 'action')
        self.transport.rows.append(self.transport.rows[0][:])
        self.assertEqual(self.adapter.reconcile(self.item['item_key'])['state'], 'conflict')
        self.assertEqual(self.transport.calls, 1)

    def test_situation4_exact_action_and_empty_J(self):
        evidence = {'facts': ['situation4'], 'source_snapshot': {'sheet_snapshot': self.adapter.source_snapshot(self.item)}}
        action = 'Программа «Маркетплейсы» не распределила остаток по карточке.'
        self.assertEqual(self.adapter.append(self.item, evidence, action)['state'], 'confirmed')
        self.assertEqual(self.transport.rows[0][8:], [action, ''])

    def test_snapshot_freezes_before_source_changes(self):
        before = self.adapter.source_snapshot(self.item)
        self.transport.source[0][5:7] = ['999', '777']
        self.assertEqual(self.adapter.source_snapshot(self.item), before)
        evidence = {'source_snapshot': {'sheet_snapshot': before}, 'final': {'company': 999, 'fbs': 777}}
        self.adapter.append(self.item, evidence, 'action')
        self.assertEqual(self.transport.rows[0][6:8], ['9', '0'])

    def test_ambiguous_source_is_unknown(self):
        self.transport.source.append(self.transport.source[0][:])
        snapshot = self.adapter.source_snapshot(self.item)
        self.assertEqual(snapshot['state'], 'unknown')
        self.assertEqual(snapshot['reason'], 'Source exact-match count: 2')

    def test_no_snapshot_does_not_read_current_source(self):
        self.transport.source[0][5:7] = ['999', '777']
        result = self.adapter.append(self.item, {'final': {'company': 999, 'fbs': 777}}, 'action')
        self.assertEqual(result['state'], 'confirmed')
        self.assertEqual(self.transport.rows[0][6:8], ['', ''])
        self.assertIn('No pre-action', result['original_quantity_reason'])

    def test_crash_after_claim_before_response_does_not_replay(self):
        evidence = {'source_snapshot': {'sheet_snapshot': self.adapter.source_snapshot(self.item)}}
        def crash(row):
            claimed = self.adapter.status(self.item['item_key'])
            assert claimed is not None
            self.assertEqual(claimed['state'], 'uncertain')
            self.assertFalse(self.db.in_transaction)
            raise KeyboardInterrupt()
        self.transport.append = crash
        with self.assertRaises(KeyboardInterrupt):
            self.adapter.append(self.item, evidence, 'action')
        restarted = journal.GoogleJournal(self.db, transport=self.transport, clock=self.clock)
        self.assertEqual(restarted.append(self.item, evidence, 'action')['state'], 'uncertain')
        self.assertEqual(self.transport.rows, [])

    def test_readback_nonempty_J_never_confirms(self):
        evidence = {'source_snapshot': {'sheet_snapshot': self.adapter.source_snapshot(self.item)}}
        original = self.transport.append
        def contaminated(row):
            response = original(row)
            self.transport.rows[-1][9] = 'unexpected comment'
            return response
        self.transport.append = contaminated
        self.assertEqual(self.adapter.append(self.item, evidence, 'action')['state'], 'uncertain')

    def test_source_SKU_leading_zero_is_not_numeric_alias(self):
        self.transport.source[0][2] = '123'
        self.assertEqual(self.adapter.source_snapshot(self.item)['state'], 'unknown')

    def test_numeric_item_SKU_is_rejected_without_coercion(self):
        self.item['sku'] = 123
        with self.assertRaises(ValueError):
            self.adapter.source_snapshot(self.item)
        self.assertEqual(self.transport.calls, 0)

    def test_caller_transaction_is_not_committed(self):
        self.db.execute('CREATE TABLE caller(value)')
        self.db.execute('INSERT INTO caller VALUES(1)')
        with self.assertRaises(ValueError):
            journal.GoogleJournal(self.db, transport=self.transport)
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.assertEqual(self.db.execute('SELECT * FROM caller').fetchall(), [])

    def test_real_connection_restart_reconciles_without_send(self):
        import os
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR', '/home/hermes/.hermes/cache/scratch')) as folder:
            path = Path(folder) / 'test.sqlite3'
            with sqlite3.connect(path) as db:
                adapter = journal.GoogleJournal(db, transport=self.transport, clock=self.clock)
                evidence = {'source_snapshot': {'sheet_snapshot': adapter.source_snapshot(self.item)}}
                self.transport.lost = True
                self.assertEqual(adapter.append(self.item, evidence, 'action')['state'], 'uncertain')
            db.close()
            with sqlite3.connect(path) as reopened:
                adapter = journal.GoogleJournal(reopened, transport=self.transport, clock=self.clock)
                self.assertEqual(adapter.reconcile(self.item['item_key'])['state'], 'confirmed')
            reopened.close()
            self.assertEqual(self.transport.calls, 1)

    def test_foreign_snapshot_cannot_supply_original_quantities(self):
        snapshot = self.adapter.source_snapshot(self.item)
        snapshot['spreadsheet_id'] = 'another-spreadsheet'
        result = self.adapter.append(self.item, {'source_snapshot': {'sheet_snapshot': snapshot}}, 'action')
        self.assertEqual(result['state'], 'failed')
        self.assertEqual(self.transport.calls, 0)


if __name__ == '__main__':
    unittest.main()

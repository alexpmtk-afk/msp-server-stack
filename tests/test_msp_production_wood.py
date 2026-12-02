"""Synthetic, offline wood importer contracts. Never read a live source or DB."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / 'apps/msp_production_sync/sync.py'
HEADERS = ['Кто заказчик', 'Производство', 'Артикул', 'Название товара',
           'Кол-во', 'сумма себестоимости', 'Приняли Факт', 'Осталось',
           'Дата размещения заказа', 'Подтвержденный срок', 'Комментарий ',
           'Инструкция к таблице'] + [''] * 12
SID = '1eeY3q1XpOG_OfimJRVmja3TLQzAwypaI_GaCqjUt0lw'


def load():
    assert MODULE.is_file(), 'canonical importer must exist'
    spec = importlib.util.spec_from_file_location('wood_importer_under_test', MODULE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def sync():
    return load()


def business(article='SYNTH/тест-Я'):
    return ['МП', 'Синтетическое производство', article, 'Тестовое изделие',
            '10', 'private-raw-cost', '12', '-2', '01.12.2026', '09.12.2026',
            'synthetic comment', 'instruction'] + [''] * 11 + ['last column']


def test_wood_mapping_template_filter_and_physical_coordinates(sync):
    template = ['МП', '', '', '', '', '999', '0', '0']
    records = sync.parse_source('wood', [HEADERS, business(), [], template, business('')])
    assert [r['source_row'] for r in records] == [2, 5]
    r = records[0]
    assert r['internal_article'] == 'SYNTH/тест-Я'
    assert r['delivered_qty_raw'] == '12'  # G, never cost F
    assert r['confirmed_at_iso'] == '2026-12-09'  # J
    assert r['placed_at_iso'] == '2026-12-01'
    assert r['remainder_qty_raw'] == '-2'
    assert r['requested_qty_decimal'] == '10'
    assert r['delivered_qty_decimal'] == '12'
    assert r['comment_text'] == 'synthetic comment'
    for key in ('order_number', 'invoice_number', 'desired_at_raw', 'responsible'):
        assert r[key] is None
    assert 'missing_order_number' not in json.loads(r['issues_json'])
    assert 'missing_article' in json.loads(records[1]['issues_json'])
    raw = json.loads(r['raw_cells_json'])
    assert len(raw) == 24
    assert raw[5] == 'private-raw-cost'
    assert raw[23] == 'last column'
    assert sync.SOURCES['wood']['min_rows'] == 1


@pytest.mark.parametrize('column,replacement', [(6, 'Отдали Факт'), (9, 'Желаемый срок'), (10, 'Комментарий'), (23, 'unexpected')])
def test_wood_headers_are_exact(sync, column, replacement):
    altered = HEADERS.copy()
    altered[column] = replacement
    with pytest.raises(ValueError, match='headers'):
        sync.parse_source('wood', [altered, business()])
    assert len(sync.parse_source('wood', [HEADERS[:12], business()])) == 1


def fake_sheets(sync, monkeypatch, *, title='Загрузка ', gid=0, sid=SID, columns=24, returned_range=None):
    from urllib.parse import unquote
    calls = []
    auth_calls = []
    monkeypatch.setattr(sync, 'google_access_token', lambda: auth_calls.append(1) or 'synthetic-token')
    class Response:
        def __init__(self, value):
            self.value = value
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def read(self, size):
            return json.dumps(self.value).encode()
    class Opener:
        def open(self, request, timeout):
            calls.append(request)
            assert request.headers['Authorization'] == 'Bearer synthetic-token'
            if '/values/' not in request.full_url:
                return Response({'spreadsheetId': sid, 'sheets': [{'properties': {
                    'sheetId': gid, 'title': title, 'hidden': True,
                    'gridProperties': {'rowCount': 999, 'columnCount': columns}}}]})
            cell_range = returned_range or unquote(request.full_url.split('/values/')[1].split('?')[0])
            return Response({'range': cell_range, 'majorDimension': 'ROWS',
                             'values': [HEADERS, business(), [], business('gap/Б')]})
    monkeypatch.setattr(sync, 'build_opener', lambda *args: Opener())
    monkeypatch.setenv('MSP_PRODUCTION_WOOD_SHEET_ID', SID)
    monkeypatch.setattr(sync, 'urlopen', lambda *a, **k: pytest.fail('wood must not use anonymous CSV'))
    return calls, auth_calls


def test_authenticated_exact_wood_identity_and_full_grid(sync, monkeypatch):
    calls, auth_calls = fake_sheets(sync, monkeypatch)
    rows = sync.fetch_csv('wood')
    from urllib.parse import unquote
    assert len(auth_calls) == 1
    assert len(calls) == 2
    assert SID in calls[0].full_url
    assert "'Загрузка '!A1:X999" in unquote(calls[1].full_url)
    assert 'valueRenderOption=FORMATTED_VALUE' in calls[1].full_url
    assert [r['source_row'] for r in sync.parse_source('wood', rows)] == [2, 4]


@pytest.mark.parametrize('bad', [{'title': 'Загрузка'}, {'gid': 1}, {'sid': 'wrong'},
                                  {'columns': 23}, {'returned_range': "'Загрузка '!A1:X12"}])
def test_wood_transport_rejects_identity_or_grid_mismatch(sync, monkeypatch, bad):
    fake_sheets(sync, monkeypatch, **bad)
    with pytest.raises(ValueError):
        sync.fetch_csv('wood')


def test_wood_config_must_match_approved_book(sync, monkeypatch):
    calls, auth_calls = fake_sheets(sync, monkeypatch)
    monkeypatch.setenv('MSP_PRODUCTION_WOOD_SHEET_ID', 'another_valid_synthetic_book_id')
    with pytest.raises(ValueError):
        sync.fetch_csv('wood')
    assert calls == []
    assert auth_calls == []


def test_identical_saves_do_not_duplicate_orders_or_revisions(sync):
    with sqlite3.connect(':memory:') as con:
        records = sync.parse_source('wood', [HEADERS, business(), [], business('')])
        first = sync.save(con, 'wood', records, '2026-12-02T00:00:00+00:00')
        second = sync.save(con, 'wood', records, '2026-12-02T00:01:00+00:00')
        assert first['inserted'] == 2
        assert second['inserted'] == second['changed'] == 0
        assert second['unchanged'] == 2
        assert con.execute('SELECT count(*) FROM v_production_wood').fetchone()[0] == 2
        assert con.execute("SELECT count(*) FROM production_row_revision WHERE source='wood'").fetchone()[0] == 2


def isolated_db(tmp_path):
    path = tmp_path / 'synthetic.sqlite'
    with sqlite3.connect(path) as con:
        for table in ('product_listing', 'sync_run', 'product_cost_current'):
            con.execute(f'CREATE TABLE {table}(id INTEGER)')
    return path


def test_main_archives_wood_snapshot_privately(sync, monkeypatch, tmp_path):
    path = isolated_db(tmp_path)
    rows = [HEADERS, business(), [], business('')]
    monkeypatch.setattr(sync, 'fetch_csv', lambda source: rows)
    original = sync.archive_source
    archive = tmp_path / 'private-snapshots'
    monkeypatch.setattr(sync, 'archive_source', lambda source, values: original(source, values, archive))
    for _ in range(2):
        assert sync.main(['--source', 'wood', '--db', str(path)]) == 0
    snapshots = list(archive.glob('wood-*.json'))
    assert len(snapshots) == 1
    assert json.loads(snapshots[0].read_text()) == {'source': 'wood', 'values': rows}
    assert snapshots[0].stat().st_mode & 0o777 == 0o600
    assert archive.stat().st_mode & 0o777 == 0o700
    with sqlite3.connect(path) as con:
        assert con.execute('SELECT count(*) FROM v_production_wood').fetchone()[0] == 2


@pytest.mark.parametrize('failure', ['transport', 'headers', 'empty', 'archive'])
def test_failed_wood_import_records_freshness_evidence_without_retiring_rows(sync, monkeypatch, tmp_path, capsys, failure):
    path = isolated_db(tmp_path)
    with sqlite3.connect(path) as con:
        sync.save(con, 'wood', sync.parse_source('wood', [HEADERS, business()]), '2026-12-01T00:00:00+00:00')
    def fetch(source):
        if failure == 'transport':
            raise RuntimeError('private exception must not leak')
        if failure == 'headers':
            return [['wrong'], business()]
        if failure == 'empty':
            return [HEADERS, ['МП', '', '', '', '', '999', '0', '0']]
        return [HEADERS, business()]
    monkeypatch.setattr(sync, 'fetch_csv', fetch)
    def archive(*args):
        raise OSError('private archive path must not leak')
    monkeypatch.setattr(sync, 'archive_source', archive)
    assert sync.main(['--source', 'wood', '--db', str(path)]) == 2
    assert 'private' not in capsys.readouterr().out
    with sqlite3.connect(path) as con:
        latest = con.execute("SELECT status,error_class,finished_at FROM production_import_run WHERE source='wood' ORDER BY run_id DESC LIMIT 1").fetchone()
        assert latest[0] == 'failed'
        assert latest[1] in ('RuntimeError', 'ValueError', 'OSError')
        assert latest[2]
        assert con.execute('SELECT count(*) FROM v_production_wood').fetchone()[0] == 1


def test_empty_preflight_is_not_a_valid_complete_snapshot(sync, monkeypatch, tmp_path):
    path = tmp_path / 'must-not-exist.sqlite'
    assert sync.parse_source('wood', [HEADERS]) == []  # legitimate parsed emptiness != accepted freshness
    monkeypatch.setattr(sync, 'fetch_csv', lambda source: [HEADERS])
    assert sync.main(['--source', 'wood', '--preflight', '--db', str(path)]) == 2
    assert not path.exists()


def test_wood_raw_formatted_cells_are_lossless(sync):
    row = business()
    row[5] = ' 1 234,50 '
    row[23] = ' trailing annotation '
    record = sync.parse_source('wood', [HEADERS, row])[0]
    assert json.loads(record['raw_cells_json']) == row


@pytest.mark.parametrize('source', ['sewing', 'metal'])
def test_legacy_mapping_and_missing_order_quality_preserved(sync, source):
    headers = list(sync.SOURCES[source]['headers'])
    if source == 'sewing':
        row = ['МП', 'SYNTH/Б', 'Test', '10', '2', '01.12.2026', 'ORD/Я',
               '08.12.2026', '09.12.2026', 'comment', 'responsible', 'extra']
        order_column = 6
    else:
        row = ['МП', 'Test site', 'SYNTH/Б', 'Test', '10', '2', '8',
               '01.12.2026', 'INV/Б', 'ORD/Я', '08.12.2026', 'comment', '09.12.2026']
        order_column = 9
    record = sync.parse_source(source, [headers, row])[0]
    assert record['internal_article'] == 'SYNTH/Б'
    assert record['order_number'] == 'ORD/Я'
    assert record['delivered_qty_decimal'] == '2'
    assert record['confirmed_at_iso'] == '2026-12-09'
    assert len(json.loads(record['raw_cells_json'])) == len(row)
    row[order_column] = ''
    assert 'missing_order_number' in json.loads(sync.parse_source(source, [headers, row])[0]['issues_json'])


def test_failure_never_creates_absent_or_mutates_unrelated_db(sync, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sync, 'fetch_csv', lambda source: (_ for _ in ()).throw(RuntimeError('synthetic')))
    missing = tmp_path / 'absent.sqlite'
    assert sync.main(['--source', 'wood', '--db', str(missing)]) == 2
    assert not missing.exists()
    unrelated = tmp_path / 'unrelated.sqlite'
    with sqlite3.connect(unrelated) as con:
        con.execute('CREATE TABLE unrelated(id INTEGER)')
    before = unrelated.read_bytes()
    assert sync.main(['--source', 'wood', '--db', str(unrelated)]) == 2
    assert unrelated.read_bytes() == before
    assert 'failure_journal_unavailable' in capsys.readouterr().out

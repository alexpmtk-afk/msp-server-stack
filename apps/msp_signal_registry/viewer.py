"""Read-only view and file exports of the single shared signal journal."""
from __future__ import annotations
import argparse
import csv
import hashlib
import html
import io
import json
import os
from pathlib import Path
import sqlite3
from contextlib import closing
from datetime import date, datetime
from zoneinfo import ZoneInfo

MSK = ZoneInfo('Europe/Moscow')
DB = Path('/opt/mcp/data/msp/msp_signal_registry.sqlite3')
EXPORTS = Path('/home/hermes/.local/share/msp/signal-registry/exports')
FIELDS = [
    ('received_at', 'Дата сигнала (МСК)'), ('signal_type', 'Сигнал'),
    ('signal_id', 'ID сигнала'), ('marketplace', 'Маркетплейс'), ('store_key', 'Магазин'),
    ('sku', 'SKU маркетплейса'), ('internal_article', 'Наш артикул'),
    ('product_name', 'Название'), ('campaign_id', 'ID РК'), ('action_id', 'ID действия'),
    ('operation_kind', 'Действие'), ('status', 'Результат'), ('before_json', 'Было'),
    ('after_json', 'Стало'), ('occurred_at', 'Время действия (МСК)'),
    ('verified_at', 'Время проверки'), ('external_job_id', 'UUID операции'),
    ('external_command_id', 'ID команды'), ('source_key', 'Локальный ключ'),
    ('detail', 'Пояснение'), ('verification_state', 'Основание проверки'),
    ('resolution_state', 'Сопоставление'), ('source_url', 'Исходное сообщение'),
    ('evidence_ref', 'Квитанция'),
]


def local_time(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        return str(value)  # Unknown timezone stays unknown.
    return parsed.astimezone(MSK).isoformat(timespec='seconds')


def read_rows(connection, day=None, signal_id=None, limit=None):
    if day is not None:
        date.fromisoformat(day)
    rows = [dict(row) for row in connection.execute('SELECT * FROM v_unified_signal_journal')]
    selected = []
    for row in rows:
        at = local_time(row.get('received_at'))
        if day is not None and (not at or at[:10] != day):
            continue
        if signal_id is not None and row.get('signal_id') != signal_id:
            continue
        selected.append(row)
    selected.sort(key=lambda row: (str(row.get('received_at') or ''), row.get('signal_id') or 0,
                                   str(row.get('internal_article') or row.get('campaign_id') or ''),
                                   row.get('action_id') or 0))
    return selected if limit is None else selected[-limit:]


def display(row, key):
    value = row.get(key)
    if key in ('before_json','after_json') and value is not None:
        parsed=json.loads(value)
        value=parsed.get('value') if isinstance(parsed,dict) and 'value' in parsed else parsed
    if key == 'marketplace' and isinstance(value,str):
        value={'oz':'Ozon','ozon':'Ozon','wb':'Wildberries'}.get(value,value)
    if key == 'store_key' and isinstance(value,str):
        value={'laser':'Лазер-мастер','ultra':'ИП Дмитриева (ULTRA)','novok':'ИП Новокшенов'}.get(value,value)
    if key == 'status' and value is None:
        value='Действие не зафиксировано'
    if key in ('received_at', 'occurred_at') and value:
        value = local_time(value)
    return '' if value is None else str(value)


def csv_bytes(rows):
    output = io.StringIO(newline='')
    writer = csv.writer(output, delimiter=';')
    writer.writerow([label for _, label in FIELDS])
    # Exported untrusted text must not become spreadsheet formulas.
    def safe(value):
        return "'"+value if value.startswith(('=','+','-','@','\t','\r')) else value
    writer.writerows([[safe(display(row, key)) for key, _ in FIELDS] for row in rows])
    return output.getvalue().encode('utf-8-sig')


def html_bytes(rows, title):
    heads = ''.join('<th>' + html.escape(label) + '</th>' for _, label in FIELDS)
    body = ''.join('<tr>' + ''.join('<td>' + html.escape(display(row, key)) + '</td>'
                                    for key, _ in FIELDS) + '</tr>' for row in rows)
    text = ('<!doctype html><html lang="ru"><meta charset="utf-8"><title>' + html.escape(title)
            + '</title><style>body{font:14px system-ui;margin:24px;color:#18212b}'
              'table{border-collapse:collapse}td,th{border:1px solid #ccd3da;padding:8px;text-align:left;vertical-align:top}'
              'th{background:#eef2f6;position:sticky;top:0}tr:nth-child(even){background:#fafbfc}'
              '.scroll{overflow:auto}h1{font-size:22px}</style><h1>' + html.escape(title)
            + '</h1><p>Общий журнал МСП. Пустое поле — неизвестно или неприменимо, не ноль. '
              'Отсутствие подтверждённого действия не означает отсутствие работы.</p>'
              '<div class="scroll"><table><thead><tr>' + heads + '</tr></thead><tbody>' + body
            + '</tbody></table></div></html>')
    return text.encode('utf-8')


def write_changed(path, data):
    if path.exists() and path.read_bytes() == data:
        return False
    temporary = path.with_name('.' + path.name + '.tmp-' + str(os.getpid()))
    with temporary.open('wb') as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())
    temporary.chmod(0o600)
    os.replace(temporary, path)
    return True


def export_reports(connection, directory=EXPORTS, today=None):
    today = today or datetime.now(MSK).date().isoformat()
    date.fromisoformat(today)
    root = Path(directory)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    rows = read_rows(connection)
    today_rows = [row for row in rows if (local_time(row.get('received_at')) or '')[:10] == today]
    daily = {}
    for row in rows:
        day = (local_time(row.get('received_at')) or '')[:10]
        if day:
            date.fromisoformat(day)
            daily.setdefault(day, []).append(row)
    files = {'journal.csv': csv_bytes(rows), 'journal.html': html_bytes(rows, 'Единый журнал сигналов МСП'),
             'today.csv': csv_bytes(today_rows), 'today.html': html_bytes(today_rows, 'Сигналы МСП за ' + today)}
    files.update({'journal-' + day + '.csv': csv_bytes(items) for day, items in daily.items()})
    changed = []
    for filename, data in files.items():
        if write_changed(root / filename, data):
            changed.append(filename)
    report = {'date_msk': today, 'rows': len(rows), 'today_rows': len(today_rows),
              'signals': len({row['signal_id'] for row in rows}),
              'today_signals': len({row['signal_id'] for row in today_rows}),
              'files': {name: {'path': str(root / name), 'sha256': hashlib.sha256(data).hexdigest()}
                        for name, data in files.items()}}
    write_changed(root / 'index.json', json.dumps(report, ensure_ascii=False, indent=2).encode('utf-8'))
    return dict(report, changed=changed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['journal', 'export'])
    parser.add_argument('--db', type=Path, default=DB)
    parser.add_argument('--date')
    parser.add_argument('--id', type=int)
    parser.add_argument('--limit', type=int)
    parser.add_argument('--output', type=Path, default=EXPORTS)
    args = parser.parse_args()
    with closing(sqlite3.connect(args.db.resolve().as_uri() + '?mode=ro', uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        if args.command == 'export':
            result = export_reports(connection, args.output, today=args.date)
        else:
            result = read_rows(connection, args.date, args.id, args.limit)
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

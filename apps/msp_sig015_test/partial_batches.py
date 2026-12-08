"""Durable, item-exact partial human-wait results. No business transports.

Schema installation is explicit (with backup); initialization never migrates a
production database. Legacy outbox is immutable and is never imported/replayed.
"""
import json
import sqlite3
from pathlib import Path
from contextlib import closing
try:
    from . import worker as base
except ImportError:
    import worker as base

RULE = 'MSP_HUMAN_WAIT_PARTIAL_BATCH_V1_20261204'
TABLE = 'sig015_stage_outbox'
DDL = '''
CREATE TABLE IF NOT EXISTS sig015_result_batches(
 batch_id TEXT PRIMARY KEY,signal_id INTEGER NOT NULL,ordinal INTEGER NOT NULL,
 source_json TEXT NOT NULL,waiting_json TEXT NOT NULL,created_at TEXT NOT NULL,
 UNIQUE(signal_id,ordinal));
CREATE TABLE IF NOT EXISTS sig015_result_claims(
 item_key TEXT PRIMARY KEY,batch_id TEXT NOT NULL REFERENCES sig015_result_batches(batch_id),
 completed_at TEXT NOT NULL,evidence_json TEXT NOT NULL,detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sig015_stage_outbox(
 outbox_key TEXT PRIMARY KEY,signal_id INTEGER NOT NULL,batch_id TEXT NOT NULL
 REFERENCES sig015_result_batches(batch_id),destination TEXT NOT NULL,
 part INTEGER NOT NULL,text TEXT NOT NULL,state TEXT NOT NULL,
 attempted_at TEXT,parent_id INTEGER,response_json TEXT,readback_json TEXT,
 verified_at TEXT,error TEXT,UNIQUE(batch_id,destination,part));
CREATE TRIGGER IF NOT EXISTS sig015_stage_text_immutable
 BEFORE UPDATE OF text ON sig015_stage_outbox WHEN NEW.text != OLD.text
 BEGIN SELECT RAISE(ABORT,'Immutable stage text'); END;
CREATE TRIGGER IF NOT EXISTS sig015_result_claims_immutable
 BEFORE UPDATE ON sig015_result_claims
 BEGIN SELECT RAISE(ABORT,'Immutable item coverage'); END;
'''


def schema(db):
    """Migration primitive; caller must own worker lock and backup first."""
    db.executescript(DDL)


def migrate(db_path, backup_path):
    """Explicit additive migration. Never overwrite an earlier backup."""
    db_path = Path(db_path).resolve()
    if not db_path.is_file():
        raise FileNotFoundError('Existing general registry required')
    backup_path = Path(backup_path)
    if backup_path.exists():
        raise ValueError('Backup already exists')
    with closing(sqlite3.connect(db_path.as_uri()+'?mode=rw', uri=True)) as db:
        with closing(sqlite3.connect(backup_path)) as backup:
            db.backup(backup)
            if backup.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('Backup integrity failure')
        schema(db)
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('Migration integrity failure')


def active(w, source):
    cutoff = w.settings.get('partial_human_cutoff')
    return bool(w.settings.get('partial_human_batches') is True and cutoff
                and base.stamp(source['received_at']) >= base.stamp(cutoff)
                and not w.db.execute('SELECT 1 FROM sig015_test_outbox WHERE signal_id=?',
                                     (source['id'],)).fetchone())


def exists(db, sid):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='sig015_result_batches'").fetchone()
                and db.execute('SELECT 1 FROM sig015_result_batches WHERE signal_id=?', (sid,)).fetchone())


def plan(w, source, *, failure_text=None):
    """Reserve exact ready items once, only after all technical work is done.

    BEGIN IMMEDIATE serializes planners; every claim, immutable text and both
    destinations commit together. A lost/unknown send never releases coverage.
    """
    if w.db.in_transaction:
        raise ValueError('Stage planner requires an independent transaction')
    w.db.execute('BEGIN IMMEDIATE')
    try:
        items = [dict(x) for x in w.db.execute(
            'SELECT * FROM sig015_test_items WHERE signal_id=? ORDER BY rowid', (source['id'],))]
        claimed = {r[0] for r in w.db.execute('''SELECT c.item_key FROM sig015_result_claims c
            JOIN sig015_result_batches b USING(batch_id) WHERE b.signal_id=?''', (source['id'],))}
        waiting = []
        ready = []
        for item in items:
            if item['state'] == 'done' and item['projected']:
                if item['item_key'] not in claimed:
                    ready.append(item)
                continue
            op = w.load_operation(item['item_key']) or {}
            if item['state'] != 'pending' or op.get('state') not in ('awaiting_human', 'waiting_clarification'):
                w.db.rollback()
                return
            decision = w.db.execute('SELECT * FROM sig015_exception_decisions WHERE item_key=?',
                                    (item['item_key'],)).fetchone()
            waiting.append(dict(item_key=item['item_key'], marketplace=item['marketplace'],
                store=item['store'], sku=item['sku'], state=op['state'],
                since=decision['created_at'] if decision else op.get('updated_at'),
                reason=decision['reason'] if decision else op.get('reason'),
                question_message_id=decision['message_id'] if decision else None))
        if not ready:
            w.db.rollback()
            return
        # No partial work without an actual human wait; keep ordinary final path.
        if not waiting and not exists(w.db, source['id']):
            w.db.rollback()
            return
        ordinal = w.db.execute('SELECT COALESCE(MAX(ordinal),0)+1 FROM sig015_result_batches WHERE signal_id=?',
                               (source['id'],)).fetchone()[0]
        batch = f"sig015-stage:{source['id']}:{ordinal}"
        w.db.execute('INSERT INTO sig015_result_batches VALUES(?,?,?,?,?,?)',
                     (batch, source['id'], ordinal, base.js(source), base.js(waiting), w.clock()))
        blocks = []
        for item in ready:
            detail = w.detail(item, json.loads(item['evidence_json']))
            w.db.execute('INSERT INTO sig015_result_claims VALUES(?,?,?,?,?)',
                (item['item_key'], batch, item['completed_at'], item['evidence_json'], detail))
            blocks.append(detail)
        if failure_text is not None:
            blocks = [failure_text]
            if waiting:
                blocks.append(f'Ожидаются решения человека по {len(waiting)} позициям; сигнал не завершён.')
        elif waiting:
            blocks.append('Ожидает решения человека; сигнал не завершён:\n' + '\n'.join(
                f"{x['marketplace']}/{x['store']}/{x['sku']}: {x['state']}; с {x['since']}; причина: {x['reason'] or 'требуется уточнение'}"
                for x in waiting))
        else:
            blocks.append('Связанный итог оставшихся позиций. Ранее переданные результаты не повторяются.')
        parts = ['\n\n'.join(blocks)] if failure_text is not None else w.report_chunks(blocks, source['id'])
        for destination in ('owner', 'discussion'):
            for part, text in enumerate(parts, 1):
                w.db.execute('''INSERT INTO sig015_stage_outbox
                    (outbox_key,signal_id,batch_id,destination,part,text,state) VALUES(?,?,?,?,?,?,'pending')''',
                    (f'{batch}:{destination}:{part}', source['id'], batch, destination, part, text))
        w.registry.event(w.db, key=batch, kind='sig015_partial_batch_planned', sid=source['id'],
                         at=w.clock(), payload=dict(rule=RULE, batch_id=batch,
                         item_keys=[x['item_key'] for x in ready], waiting=waiting, source=source))
        w.db.commit()
    except BaseException:
        w.db.rollback()
        raise


def deliver(w, source):
    for row in w.db.execute('SELECT batch_id FROM sig015_result_batches WHERE signal_id=? ORDER BY ordinal',
                            (source['id'],)).fetchall():
        w.deliver(source, stage_batch=row['batch_id'])


def complete(db, sid):
    """A partial batch never makes a whole signal a daily-reuse anchor."""
    if not exists(db, sid):
        return False
    items = db.execute('SELECT item_key,state,projected FROM sig015_test_items WHERE signal_id=?', (sid,)).fetchall()
    for key, state, projected in items:
        if state != 'done' or not projected:
            return False
        claim = db.execute('SELECT batch_id FROM sig015_result_claims WHERE item_key=?', (key,)).fetchone()
        if not claim:
            return False
        rows = db.execute('SELECT destination,part,state,verified_at FROM sig015_stage_outbox WHERE batch_id=?',
                          (claim[0],)).fetchall()
        if not rows or any(r[2] != 'sent' or not r[3] for r in rows):
            return False
        owner = sorted(r[1] for r in rows if r[0] == 'owner')
        discussion = sorted(r[1] for r in rows if r[0] == 'discussion')
        if not owner or owner != discussion or owner != list(range(1, len(owner)+1)):
            return False
    return bool(items)

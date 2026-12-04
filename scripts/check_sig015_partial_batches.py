#!/usr/bin/env python3
"""Read-only partial-batch release checks. No transport/credentials imported."""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import sqlite3
from contextlib import closing

RULE = 'MSP_HUMAN_WAIT_PARTIAL_BATCH_V1_20261204'
FILES = ('worker.py', 'live.py', 'human_exception.py', 'daily_reuse.py',
         'runtime.py', 'connection_retry.py', 'partial_batches.py')


def verify(root, runtime=None):
    root = Path(root)
    skill = root / 'apps/hermes/msp_signals_skill'
    for name in ('HUMAN_WAIT_PARTIAL_BATCHES', 'SIG015_ZERO_STOCK_CARDS',
                 'SIG015_DAILY_RESULT_REUSE', 'SIGNAL_REGISTRY', 'SIG015_RELEASE_READINESS'):
        assert RULE in (root / 'docs/signals' / (name+'.md')).read_text(), name
    assert RULE in (skill / 'SKILL.md').read_text()
    assert RULE in (skill/'references/sig015-release-readiness.md').read_text()
    for source, reference in (
        ('HUMAN_WAIT_PARTIAL_BATCHES.md', 'human-wait-partial-batches.md'),
        ('SIG015_ZERO_STOCK_CARDS.md', 'sig015-zero-stock-cards.md'),
        ('SIG015_DAILY_RESULT_REUSE.md', 'sig015-daily-result-reuse.md')):
        if source == 'SIG015_ZERO_STOCK_CARDS.md':
            # This reference also carries historical/manual guidance of its own.
            assert RULE in (skill/'references'/reference).read_text(), reference
        else:
            assert (root/'docs/signals'/source).read_bytes() == (skill/'references'/reference).read_bytes(), reference
    config = json.loads((root/'config/msp-data/semantics/sig015_zero_stock_cards.json').read_text())['partial_human_batches']
    assert config['rule'] == RULE and config['implemented_handlers'] == ['SIG-015']
    for name in ('exact_item_claims', 'legacy_outbox_immutable', 'unknown_never_replay',
                 'all_technical_checks_preserved', 'original_parent_only',
                 'whole_signal_reuse_requires_all_items_and_deliveries'):
        assert config[name] is True, name
    hashes = {}
    for name in FILES:
        path = root/'apps/msp_sig015_test'/name
        assert not path.is_symlink()
        content = path.read_bytes()
        ast.parse(content, filename=str(path))
        hashes[name] = hashlib.sha256(content).hexdigest()
        if runtime:
            actual = Path(runtime)/name
            assert not actual.is_symlink() and actual.read_bytes() == content, name
    result = dict(rule=RULE, success=True, network=False, runtime_sha256=hashes,
                  installed=bool(runtime), agents_update='blocked_by_instruction_file_guard')
    if runtime:
        settings = json.loads((Path(runtime)/'settings.json').read_text())
        assert settings['partial_human_batches'] is True and settings['partial_human_cutoff']
        with closing(sqlite3.connect(Path(settings['registry_db']).resolve().as_uri()+'?mode=ro', uri=True)) as db:
            for table in ('sig015_result_batches', 'sig015_result_claims', 'sig015_stage_outbox'):
                assert db.execute('SELECT 1 FROM sqlite_master WHERE type=\'table\' AND name=?', (table,)).fetchone(), table
            result['integrity'] = db.execute('PRAGMA integrity_check').fetchone()[0]
            assert result['integrity'] == 'ok'
            assert not db.execute('PRAGMA foreign_key_check').fetchall()
        result['cutoff'] = settings['partial_human_cutoff']
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument('--runtime', type=Path)
    args = p.parse_args()
    print(json.dumps(verify(args.root, args.runtime), ensure_ascii=False))


if __name__ == '__main__':
    main()

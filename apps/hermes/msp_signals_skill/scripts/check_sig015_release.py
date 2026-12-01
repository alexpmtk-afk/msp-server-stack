#!/usr/bin/env python3
"""Offline SIG015 release verification. Never connects to live services."""
import argparse,ast,json,sys,unittest
from pathlib import Path


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[4])
    p.add_argument('--system',action='store_true',help='Exclude the Hermes-native Gateway fixture only')
    p.add_argument('--contracts-only',action='store_true',help='Validate release sources without recursively running unit tests')
    args=p.parse_args();root=args.root.resolve();sys.path.insert(0,str(root))
    rule='SIG015_DAILY_IDENTICAL_RESULT_REUSE_V1_20261201'
    agents=(root/'AGENTS.md').read_text()
    assert rule in agents and 'SIG015_JOURNAL_EVERY_SOURCE_CARD_V1_20261201' in agents
    assert all(term in agents for term in ('assumed_zero','targets','owner+discussion'))
    for name in ('SIG015_ZERO_STOCK_CARDS.md','SIG015_SHARED_FBS_BALANCE.md','SIG015_DAILY_RESULT_REUSE.md','REVIEWED_RULES_2026-10-05.md','SIMULATED_NOTIFICATIONS.md'):
        assert rule in (root/'docs/signals'/name).read_text(),name
    skill=root/'apps/hermes/msp_signals_skill'
    assert rule in (skill/'SKILL.md').read_text()
    for stem in ('DAILY_RESULT_REUSE','SHARED_FBS_BALANCE'):
        ref={'DAILY_RESULT_REUSE':'sig015-daily-result-reuse.md','SHARED_FBS_BALANCE':'sig015-shared-fbs-balance.md'}[stem]
        assert (root/'docs/signals'/('SIG015_'+stem+'.md')).read_bytes()==(skill/'references'/ref).read_bytes(),ref
    for source,ref in [('REVIEWED_RULES_2026-10-05.md','reviewed-rules.md'),('SIMULATED_NOTIFICATIONS.md','simulated-notifications.md')]:
        assert (root/'docs/signals'/source).read_bytes()==(skill/'references'/ref).read_bytes(),ref
    sem=json.loads((root/'config/msp-data/semantics/sig015_zero_stock_cards.json').read_text())
    assert sem['journal_every_source_card']['all_source_skus_required']
    assert sem['journal_every_source_card']['confirmed_situation8_overrides_situation4_text_guard']
    daily=sem['daily_identical_result_reuse']
    assert daily['anchors']==['today_first_signal','yesterday_last_signal'] and daily['index_calendar_days_msk']==3
    for key in ('all_prior_same_card_items_must_be_done','anchor_and_intermediate_deliveries_must_be_verified','reject_assumed_zero_including_nested_rows','compare_exact_balance_targets_and_rows','canonicalize_quantities_not_identifiers'):
        assert daily[key],key
    runtime=root/'apps/msp_sig015_test'
    for name in ('daily_journal.py','google_journal.py'):
        tree=ast.parse((runtime/name).read_text())
        assert any(isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=='valid_case_action' for n in ast.walk(tree)),name
    if args.contracts_only:
        print(json.dumps(dict(offline=True,contracts=True,live_calls=0)))
        return 0
    names=['apps.msp_sig015_test.'+f.stem for f in sorted(runtime.glob('test_*.py')) if not(args.system and f.name=='test_human_gateway.py')]
    result=unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromNames(names))
    print(json.dumps(dict(offline=True,tests=result.testsRun,success=result.wasSuccessful(),system=args.system,live_calls=0)))
    return 0 if result.wasSuccessful() else 1


if __name__=='__main__':raise SystemExit(main())

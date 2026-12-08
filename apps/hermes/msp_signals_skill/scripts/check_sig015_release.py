#!/usr/bin/env python3
"""Offline SIG015 release verification. Never connects to live services."""
import argparse,ast,hashlib,json,sys,unittest
from pathlib import Path


def verify_read_optimizations(root,installed_dir=None):
    """Validate the additive read phases without imports, DBs or network."""
    root=Path(root);skill=root/'apps/hermes/msp_signals_skill'
    semantics=json.loads((root/'config/msp-data/semantics/sig015_zero_stock_cards.json').read_text())
    phases=(
        ('persistent_read_transport','SIG015_PERSISTENT_READ_TRANSPORT_V1_20261202','SIG015_PERSISTENT_READ_TRANSPORT.md','sig015-persistent-read-transport.md',
         dict(metadata_ttl_seconds=300,remote_readonly_and_schema_required=True,mutation_path_unchanged=True,automatic_transport_replay=False)),
        ('stock_read_throughput','SIG015_STOCK_READ_THROUGHPUT_V1_20261202','SIG015_READ_THROUGHPUT.md','sig015-read-throughput.md',
         dict(stock_lane_per_rolling_60_seconds=20,unchanged_legacy_lane_per_rolling_60_seconds=10,combined_max_per_rolling_60_seconds=30,distribution_slice_reads=24,stop_starting_new_reads_after_seconds=120,persistent_budget_no_reset=True)),
        ('initial_read_reuse','SIG015_INITIAL_READ_REUSE_V1_20261203','SIG015_INITIAL_READ_REUSE.md','sig015-initial-read-reuse.md',
         dict(strict_identity_and_qrsite_scope=True,inner_source_id_required=True,reuse_unknown_retry_inflight_control=False,fresh_ozon_control_required=True,fresh_each_precommand_inspection=True,preserve_original_timestamps=True,new_measurement=False,cache_hit_network_attempts=0,started_scans_not_converted=True)),
        ('company_read_reuse','SIG015_COMPANY_INITIAL_REUSE_V1_20261203','SIG015_COMPANY_READ_REUSE.md','sig015-company-read-reuse.md',
         dict(same_signal_article_company_block_scope=True,verified_initial_observation_only=True,unknown_retry_mutation_reuse=False,fresh_precommand_postcommand_reads=True,preserve_original_read_at=True,copy_not_new_anchor=True,lookup_max_candidates=100,cache_hits_consume_network_slice=False,max_slice_logical_steps=256)),
    )
    rules=[]
    for key,rule,guide,reference,required in phases:
        config=semantics[key];text=(root/'docs/signals'/guide).read_bytes()
        if config.get('rule')!=rule or config.get('guide')!='docs/signals/'+guide:raise ValueError('Optimization contract: '+key)
        for field,value in required.items():
            if type(config.get(field)) is not type(value) or config[field]!=value:raise ValueError('Optimization contract: '+key+'.'+field)
        if (skill/'references'/reference).read_bytes()!=text:raise ValueError('Optimization reference mismatch: '+reference)
        if rule.encode() not in text or rule not in (skill/'SKILL.md').read_text():raise ValueError('Optimization rule missing: '+rule)
        rules.append(rule)
    runtime=root/'apps/msp_sig015_test';hashes={}
    for name in ('runtime.py','live.py','distribution_balance.py','persistent_reads.py','stock_read_budget.py','initial_read_reuse.py','read_retry.py','company_read_reuse.py'):
        source=runtime/name
        if source.is_symlink():raise ValueError('Unexpected runtime symlink: '+name)
        data=source.read_bytes();ast.parse(data,filename=str(source));hashes[name]=hashlib.sha256(data).hexdigest()
        if installed_dir is not None:
            actual=Path(installed_dir)/name
            if actual.is_symlink() or actual.read_bytes()!=data:raise ValueError('Installed runtime differs: '+name)
    if installed_dir is not None:
        settings=json.loads((Path(installed_dir)/'settings.json').read_text())
        for flag in ('persistent_read_transport','stock_read_budget','initial_read_reuse','company_read_reuse','stock_read_retry'):
            if settings.get(flag) is not True:raise ValueError('Installed runtime flag: '+flag)
        if type(settings.get('distribution_slice_reads')) is not int or settings['distribution_slice_reads']!=24:raise ValueError('Installed runtime slice differs')
    return dict(rules=rules,runtime_sha256=hashes,installed_runtime_verified=installed_dir is not None)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[4])
    p.add_argument('--system',action='store_true',help='Exclude the Hermes-native Gateway fixture only')
    p.add_argument('--contracts-only',action='store_true',help='Validate release sources without recursively running unit tests')
    p.add_argument('--installed-runtime',type=Path,help='Read-only exact code and feature check of an installed runtime')
    args=p.parse_args();root=args.root.resolve();sys.path.insert(0,str(root))
    optimization=verify_read_optimizations(root,args.installed_runtime)
    from scripts.check_sig015_partial_batches import verify as verify_partial_batches
    partial=verify_partial_batches(root,args.installed_runtime)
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
        print(json.dumps(dict(offline=True,contracts=True,live_calls=0,read_optimizations=optimization,partial_batches=partial)))
        return 0
    names=['apps.msp_sig015_test.'+f.stem for f in sorted(runtime.glob('test_*.py')) if not(args.system and f.name=='test_human_gateway.py')]
    result=unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromNames(names))
    print(json.dumps(dict(offline=True,tests=result.testsRun,success=result.wasSuccessful(),system=args.system,live_calls=0)))
    return 0 if result.wasSuccessful() else 1


if __name__=='__main__':raise SystemExit(main())

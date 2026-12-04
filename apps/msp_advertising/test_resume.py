"""Owned-pause recovery: isolated SQLite and injected senders only."""
import copy
import importlib.util
import json
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from test_daily import load_daily, Google, row

ROOT = Path(__file__).parent


def load_resume():
    path = ROOT / 'resume.py'
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location('owned_resume_test', path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ResumeTests(unittest.TestCase):
    def setUp(self):
        self.daily = load_daily()
        assert self.daily is not None
        fixed=patch.object(self.daily.e,'now',lambda:'2026-12-02T10:00:00+03:00')
        fixed.start();self.addCleanup(fixed.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'shared.db'
        self.daily.e.Store.initialize(self.path)
        self.daily.initialize(self.path)
        self.store = self.daily.e.Store(self.path)
        self.original = row(analysis_month='2026-12', analysis_period_verified=True, sku=456,
                            observed_at='2026-12-02T10:00:00+03:00',
                            import_status='активна', fbo_available=4, resume_controls={'комментарии': None})
        self.google = Google([self.original])
        self.calls = []
        self.stamp = datetime.fromisoformat('2026-12-03T09:45:00+03:00')
        self.config = dict(enabled=True, mode='live', resume_enabled=True,
                           resume_authorized_at='2026-12-02T00:00:00+03:00',
                           resume_policy='MSP_ADVERTISING_OWNED_RESUME_V1_20261202')

    def pause(self):
        e = self.daily.e
        runtime = e.Runtime(self.store, self.google,
                            lambda cid: dict(status='paused', campaign_id=cid, blockid=2),
                            None, None, dict(cutoff_at='2026-11-30T00:00:00Z', cutoff_message_id=3028))
        runtime.admit(dict(chat_id=e.CHANNEL, message_id=3029,
                           date_utc='2026-12-02T10:00:00+03:00',
                           text='Аномально высокий ДРР\n21_0.3'))
        runtime.process(self.store.rows('SELECT * FROM advertising_sources')[0], self.store.items()[0])
        self.google.rows[0].update(drr=.09, orders_sum=45000, import_status='на паузе')

    def runner(self):
        m = load_resume()
        self.assertIsNotNone(m, 'owned-pause resume module missing')
        assert m is not None
        m.initialize(self.path)
        def resume(cid, **kwargs):
            self.calls.append((cid, kwargs))
            self.assertTrue(self.store.rows("SELECT key FROM advertising_effects WHERE kind='mcp_resume' AND state='claimed'"))
            return dict(status='resumed', campaign_id=cid, blockid=2)
        def apply(cid, expected, target):
            self.google.rows[0]['status'] = target
            return {'updated': True}
        setattr(self.google, 'apply_resume', apply)
        return m.ResumeRunner(self.store, self.google, resume, self.config,
                              budget_root=Path(self.tmp.name)/'probe', clock=lambda:self.stamp)

    def test_only_confirmed_owned_pause_is_resumed_once_with_durable_history(self):
        self.pause()
        worker = self.runner()
        result = worker.run('2026-12-03', (2026, 12))
        self.assertEqual(result['counts'].get('resumed'), 1)
        self.assertEqual(self.calls, [(21, {'expected_blockid':2, 'authorized':True})])
        self.assertEqual(self.google.rows[0]['status'], 'активна')
        watch = self.store.rows('SELECT * FROM advertising_resume_watch')[0]
        self.assertEqual(watch['state'], 'resumed')
        self.assertEqual(json.loads(watch['pause_snapshot_json'])['drr'], .3)
        self.assertEqual(json.loads(watch['last_snapshot_json'])['drr'], .09)
        worker.run('2026-12-04', (2026,12))
        self.assertEqual(len(self.calls), 1)

    def test_unrelated_pauses_manual_test_and_pre_authorization_are_not_enrolled(self):
        self.google.rows[0]['status']='отключена временно'
        self.store.claim('manual-test:21:20261130','manual_mcp_pause_test')
        self.store.receipt('manual-test:21:20261130','done',dict(status='paused',campaign_id=21,blockid=2))
        worker=self.runner();worker.run('2026-12-03',(2026,12))
        self.assertEqual(self.calls,[])
        self.assertEqual(self.store.rows('SELECT * FROM advertising_resume_watch'),[])
        self.google.rows[0]['status']='активна';self.pause()
        self.config['resume_authorized_at']='2099-01-01T00:00:00+03:00'
        self.runner().run('2026-12-03',(2026,12))
        self.assertEqual(self.calls,[])
        self.assertEqual(self.store.rows('SELECT * FROM advertising_resume_watch'),[])

    def test_metric_month_sku_errors_and_manual_statuses_cannot_resume(self):
        self.pause();worker=self.runner();worker.enroll()
        watch=self.store.rows('SELECT * FROM advertising_resume_watch')[0]
        base=copy.deepcopy(self.google.rows[0])
        for change in (dict(drr=.26),dict(drr=.3),dict(drr=None),dict(drr=True),
                       dict(drr=float('nan')),dict(spend=0),dict(orders_sum=0),
                       dict(analysis_month='2027-01'),dict(analysis_period_verified=False),dict(drr_formula='=OTHER_BASE'),dict(sku=789),dict(cabinet='UW'),
                       dict(status='отключена'),dict(status='приостановлена, ожидает ФБО'),
                       dict(import_status=None),dict(import_status='завершена'),
                       dict(resume_controls={'комментарии':'не включать'}),
                       dict(drr_error={'type':'N_A'})):
            with self.subTest(change=change):
                self.assertIsNotNone(worker.eligibility(watch,dict(base,**change),'2026-12-03',(2026,12)))
        self.assertEqual(self.calls,[])

    def test_unknown_resume_is_never_replayed_even_next_day(self):
        self.pause();worker=self.runner()
        calls=[]
        def lost(*a,**kw):calls.append(a);raise TimeoutError()
        worker.call=lost
        result=worker.run('2026-12-03',(2026,12))
        self.assertEqual(result['counts'].get('unknown'),1)
        self.stamp=datetime.fromisoformat('2026-12-04T09:45:00+03:00')
        worker.run('2026-12-04',(2026,12))
        self.assertEqual(len(calls),1)
        self.assertEqual(self.google.rows[0]['status'],'отключена временно')

    def test_same_vendor_budget_as_morning_probe_is_observed(self):
        self.pause();worker=self.runner()
        worker.budget_root.mkdir()
        (worker.budget_root/'vendor-2.json').write_text(json.dumps({'next_at':self.stamp.timestamp()+3600}))
        result=worker.run('2026-12-03',(2026,12))
        self.assertEqual(self.calls,[])
        self.assertEqual(result['items'][0]['reason'],'vendor_cooldown')
        self.assertEqual(self.store.rows('SELECT state FROM advertising_resume_watch')[0]['state'],'watching')

    def test_manual_hold_remains_revoked_if_table_later_looks_paused_again(self):
        self.pause();worker=self.runner();self.google.rows[0]['status']='отключена'
        worker.run('2026-12-03',(2026,12))
        self.google.rows[0]['status']='отключена временно'
        worker.run('2026-12-04',(2026,12))
        self.assertEqual(self.calls,[])
        self.assertEqual(self.store.rows('SELECT state FROM advertising_resume_watch')[0]['state'],'manual_hold')

    def test_confirmed_resume_survives_google_failure_without_replay(self):
        self.pause();worker=self.runner()
        def fail(*a):raise OSError('fixture Google down')
        setattr(self.google,'apply_resume',fail)
        result=worker.run('2026-12-03',(2026,12))
        self.assertEqual(result['counts'].get('resumed'),1)
        self.assertFalse(result['items'][0]['google_verified'])
        worker.run('2026-12-04',(2026,12))
        self.assertEqual(len(self.calls),1)

    def test_disabled_resume_makes_no_watch_or_sender_changes(self):
        self.pause();self.config['resume_enabled']=False
        worker=self.runner();before=self.store.effect_states()
        self.assertEqual(worker.run('2026-12-03',(2026,12))['status'],'disabled')
        self.assertEqual(self.calls,[]);self.assertEqual(self.store.effect_states(),before)

    def test_daily_run_uses_owned_resume_after_period_and_complete_inventory(self):
        assert self.daily is not None
        self.pause();worker=self.runner()
        self.google.calls.clear()
        def resume(day,month):
            self.assertEqual(len(self.store.rows('SELECT * FROM advertising_daily_observations')),1)
            self.assertEqual(self.google.calls[0][0],'prepare')
            return worker.run(day,month)
        self.assertIn('resume',__import__('inspect').signature(self.daily.DailyWorker).parameters,
                      'production daily worker has no owned resume stage')
        daily=self.daily.DailyWorker(self.store,self.google,lambda cid:self.fail('Unexpected pause'),
                                     self.config,clock=lambda:self.stamp,resume=resume)
        result=daily.run()
        self.assertEqual(result['resume']['counts'].get('resumed'),1)
        observed=self.store.rows('SELECT reason FROM advertising_daily_observations')[0]
        self.assertNotIn('never automatic resume',observed['reason'])
        daily.run();self.assertEqual(len(self.calls),1)

    def test_production_entry_forwards_the_recovery_stage_not_just_enabled_flag(self):
        assert self.daily is not None
        from test_daily_entry import load_entry
        import types
        self.pause();worker=self.runner();self.google.calls.clear()
        parts={'config':dict(self.config,first_day='2026-12-02'),
               'io':types.SimpleNamespace(REGISTRY=self.path,e=self.daily.e,pause_campaign=lambda cid:self.fail('Unexpected pause')),
               'daily':self.daily,'google':self.google,'resume_runner':worker.run}
        entry=load_entry();assert entry is not None
        result=entry.execute('run','2026-12-03',Path(self.tmp.name),clock=lambda:self.stamp,parts=parts)
        self.assertEqual(result.get('status'),'completed')
        self.assertEqual(result.get('resume',{}).get('counts',{}).get('resumed'),1)

    def test_existing_fbo_requirement_is_preserved_but_original_without_fbo_mode_is_allowed(self):
        self.pause();worker=self.runner();worker.enroll()
        watch=self.store.rows('SELECT * FROM advertising_resume_watch')[0]
        self.google.rows[0]['fbo_available']=0
        self.assertEqual(worker.eligibility(watch,self.google.rows[0],'2026-12-03',(2026,12)),
                         'original_fbo_requirement_not_met')
        original=json.loads(watch['pause_snapshot_json']);original['status']='активна, без ФБО'
        watch['pause_snapshot_json']=json.dumps(original)
        self.assertIsNone(worker.eligibility(watch,self.google.rows[0],'2026-12-03',(2026,12)))

    def test_quality_context_is_checked_and_saved_before_resume_not_used_as_invented_cause(self):
        self.pause();worker=self.runner();seen=[]
        def quality(snapshot,day,stamp):
            self.assertEqual(self.calls,[]);seen.append(snapshot['sku'])
            return {'fresh':False,'issues':['fixture incomplete'],'records':[]}
        worker.quality_check=quality
        worker.run('2026-12-03',(2026,12))
        self.assertEqual(seen,[456])
        records=self.store.rows("SELECT payload_json FROM advertising_history WHERE stage='resume_quality_context'")
        self.assertEqual(len(records),1)
        self.assertFalse(json.loads(records[0]['payload_json'])['fresh'])
        self.assertEqual(len(self.calls),1)


    def test_bad_reply_identity_never_updates_google(self):
        self.pause();worker=self.runner()
        worker.call=lambda *a,**kw:dict(status='resumed',campaign_id=21,blockid=3)
        result=worker.run('2026-12-03',(2026,12))
        self.assertEqual(result['counts'].get('unknown'),1)
        self.assertEqual(self.google.rows[0]['status'],'отключена временно')

    def test_process_death_after_resume_claim_cannot_create_a_second_command(self):
        self.pause();worker=self.runner()
        worker.call=lambda *a,**kw:(_ for _ in ()).throw(KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):worker.run('2026-12-03',(2026,12))
        replacement=self.runner()
        self.stamp=datetime.fromisoformat('2026-12-04T09:45:00+03:00')
        replacement.run('2026-12-04',(2026,12))
        self.assertEqual(self.calls,[])
        self.assertEqual(self.store.rows('SELECT state FROM advertising_resume_watch')[0]['state'],'submitting')

    def test_wrong_cabinet_pause_is_not_added_to_owned_list(self):
        self.pause();worker=self.runner()
        with self.store.connect() as c:
            c.execute("UPDATE advertising_effects SET receipt_json=? WHERE kind='mcp_pause'",(json.dumps(dict(status='paused',campaign_id=21,blockid=3)),))
        worker.run('2026-12-03',(2026,12))
        self.assertEqual(self.calls,[])
        self.assertEqual(self.store.rows('SELECT * FROM advertising_resume_watch'),[])


if __name__ == '__main__':
    unittest.main()

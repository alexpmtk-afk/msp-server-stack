"""Campaign projection keeps the existing journal and non-advertising outputs."""
import importlib.util
import json
import os
from pathlib import Path
import types
import unittest

ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('advertising_projection_test', ROOT / 'projection.py')
assert spec is not None and spec.loader is not None
p = importlib.util.module_from_spec(spec); spec.loader.exec_module(p)
BASE = Path(os.environ.get('ADVERTISING_JOURNAL_SOURCE', '/home/hermes/.local/share/msp/signal-registry/journal.py'))

class PatchContractTests(unittest.TestCase):
    def test_drift_rejected(self):
        with self.assertRaises(ValueError): p.patch_source('unrelated source')
    def test_marker_rejected(self):
        with self.assertRaises(ValueError): p.patch_source('MSP_ADVERTISING_LIVE_V1_20261130: keep campaign identity')

@unittest.skipUnless(BASE.is_file(), 'Installed canonical journal dependency not available in this environment')
class ActualProjectionTests(unittest.TestCase):
    def setUp(self):
        self.old = types.ModuleType('advertising_old_journal')
        text = BASE.read_text()
        exec(compile(text, str(BASE), 'exec'), self.old.__dict__)
        self.new = types.ModuleType('advertising_new_journal')
        exec(compile(p.patch_source(text), '<advertising-candidate>', 'exec'), self.new.__dict__)
    def source(self, code='SIG-021'):
        signal = {'id': 1, 'type': code, 'text': '🚨 Превышен расход по РК\nРК wb\n12345678_4000', 'source_url': 'fixture'}
        evidence = {'structured_details': {'campaign_id': '12345678', 'pause_status': 'paused', 'sheet_status': 'отключена временно', 'metrics': {'spend': 4000, 'drr': 0.2, 'orders_amount': 20000}}}
        action = {'id': 1, 'signal_id': 1, 'source_key': 'advertising:fixture', 'marketplace': 'wb', 'cabinet': '3', 'offer_id': '12345678', 'evidence_json': json.dumps(evidence), 'occurred_at': None, 'observed_at': None, 'detail': 'fixture', 'job_id': None, 'status': 'updated'}
        return {'signals': [signal], 'subjects': [], 'actions': [action]}
    def test_campaign_link_and_verified_response_not_fabricated_sku(self):
        source = self.source()
        subjects = self.new._subjects(source, [], 'fixture-time')
        self.assertEqual(len(subjects), 1)
        self.assertEqual(subjects[0]['store_key'], 'novok')
        self.assertEqual(subjects[0]['campaign_id'], '12345678')
        actions = self.new._actions(source, subjects, [], [])
        self.assertEqual(actions[0]['subject_key'], subjects[0]['item_key'])
        self.assertEqual(actions[0]['operation_kind'], 'advertising_pause')
        self.assertEqual(actions[0]['verification_state'], 'wb_response_confirmed')
        self.assertIsNone(actions[0]['sku'])
        self.assertIsNone(actions[0]['external_job_id'])
    def test_unrelated_results_unchanged(self):
        source = self.source('OTHER-FIXTURE')
        old_subjects = self.old._subjects(source, [], 'fixture-time')
        new_subjects = self.new._subjects(source, [], 'fixture-time')
        self.assertEqual(old_subjects, new_subjects)
        self.assertEqual(self.old._actions(source, old_subjects, [], []), self.new._actions(source, new_subjects, [], []))

if __name__ == '__main__': unittest.main()

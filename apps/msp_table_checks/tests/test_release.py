import copy
import importlib.util
import json
from pathlib import Path
import unittest

APP = Path(__file__).resolve().parents[1]
REPO = APP.parents[1]
SPEC = importlib.util.spec_from_file_location('table_release_verifier', APP / 'verify_installed.py')
assert SPEC and SPEC.loader
RELEASE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RELEASE)


class ReleaseTests(unittest.TestCase):
    def test_exact_published_payload_matches_manifest(self):
        manifest = json.loads((REPO / 'deploy/table-checks/release.json').read_text())
        RELEASE.verify_payload(manifest)

    def test_example_has_no_private_book_and_requires_configuration(self):
        config = json.loads((APP / 'registry.example.json').read_text())
        self.assertEqual(config['sources'][0]['book'], '')
        spec = importlib.util.spec_from_file_location('_example_checks', APP / 'checks.py')
        assert spec and spec.loader
        checks = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(checks)
        with self.assertRaises(ValueError):
            checks.validate(config)
        configured = copy.deepcopy(config)
        for source in configured['sources']:
            source['book'] = 'x' * 24
        checks.validate(configured)

    def test_both_calendars_preserve_weekends_and_later_hour_slots(self):
        timer = (APP / 'systemd/msp-table-checks.timer').read_text()
        self.assertIn('OnCalendar=*-*-* 08:30:00 Europe/Moscow', timer)
        self.assertIn('Persistent=false', timer)
        timer = (APP / 'systemd/msp-reviews-complaints.timer').read_text()
        self.assertIn('OnCalendar=*-*-* 09:10/5:00 Europe/Moscow', timer)
        self.assertIn('OnCalendar=*-*-* 10..23:00/5:00 Europe/Moscow', timer)
        self.assertNotIn('09..23:10/5', timer)

    def test_semantics_and_template_have_same_metrics_and_threshold(self):
        config = json.loads((APP / 'registry.example.json').read_text())
        semantic = json.loads((REPO / 'config/msp-data/semantics/table_metric_checks.json').read_text())
        expected = {m['field']: m['minimum_positive_values'] for m in semantic['metrics']}
        self.assertEqual({m['field']: m['min_values'] for m in config['sources'][0]['metrics']}, expected)
        self.assertFalse(semantic['success_notification'])
        self.assertFalse(semantic['check_every_row'])
        self.assertFalse(semantic['background_model_calls'])
        self.assertEqual(len(config['sources'][0]['scopes']), 6)


if __name__ == '__main__':
    unittest.main()

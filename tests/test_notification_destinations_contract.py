"""Offline contract checks; no Telegram sends or runtime changes."""
import json
import unittest
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]


class NotificationDestinationsContract(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((ROOT / 'config/msp-data/semantics/notification_destinations.json').read_text())

    def test_owner_link_identifies_topic_not_message(self):
        target = self.data['destinations']['cabinet_mp']
        parts = urlparse(target['evidence_url']).path.strip('/').split('/')
        self.assertEqual(target['chat_id'], '-100' + parts[1])
        self.assertEqual(target['message_thread_id'], int(parts[2]))
        self.assertEqual(target['evidence_message_id'], int(parts[3]))
        self.assertEqual(target['message_thread_id'], 1214)
        self.assertNotEqual(target['message_thread_id'], target['evidence_message_id'])

    def test_registration_does_not_switch_runtime(self):
        target = self.data['destinations']['cabinet_mp']
        self.assertEqual(target['registration_status'], 'approved')
        self.assertEqual(target['runtime_cutover'], 'not_requested')
        self.assertFalse(target['delivery_verified'])
        self.assertFalse(target['interactive_dialog_enabled_by_this_rule'])
        self.assertEqual(self.data['destinations']['remote_server']['message_thread_id'], 758)
        self.assertEqual(self.data['migration']['selected_routes'], [])
        for key in ('automatic_bulk_redirect', 'replay_historical_messages', 'retry_uncertain_sends', 'enable_background_llm'):
            self.assertFalse(self.data['migration'][key])

    def test_contract_is_discoverable(self):
        self.assertTrue((ROOT / self.data['canonical_document']).is_file())
        for name in ('AGENTS.md', 'apps/hermes/msp_signals_skill/SKILL.md'):
            self.assertIn(self.data['rule_id'], (ROOT / name).read_text())
        self.assertIn('communication/CABINET_MP_DESTINATION.md', (ROOT / 'docs/REMOTE_INTERACTION.md').read_text())


if __name__ == '__main__':
    unittest.main()

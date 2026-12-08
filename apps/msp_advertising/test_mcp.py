"""Hermetic mutation adapter acceptance: no credentials or live calls."""
import importlib.util
import io
import json
from pathlib import Path
import sys
import unittest
import urllib.error

ROOT = Path(__file__).resolve().parent

def candidate():
    path = ROOT / 'mcp.py'
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location('advertising_mcp_test_candidate', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

class Response:
    def __init__(self, body, content_type='application/json'):
        self.body = body
        self.headers = {'Content-Type': content_type}
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self, limit): return self.body[:limit]

class FakeClient:
    def __init__(self):
        self.ident = 0
        self.session = 'fixture-session'
        self.protocol = '2025-06-18'
        self.secrets = {'ANDREY_MCP_TOKEN': 'fixture-secret'}
        self.sent = []
        self.failure = None
        self.is_error = False
        self.payload = {'status': 'paused', 'campaign_id': 123, 'blockid': 3}
    def initialize(self): return {}
    def tools(self):
        return [{'name': 'wb_campaign_pause', 'inputSchema': {'type': 'object', 'properties': {'campaign_id': {'type': 'integer', 'minimum': 1, 'maximum': 9223372036854775807}}, 'required': ['campaign_id'], 'additionalProperties': False}, 'annotations': {'readOnlyHint': False}}]
    def redact(self, value):
        return json.loads(json.dumps(value).replace('fixture-secret', '[REDACTED]'))
    def _open(self, request):
        self.sent.append(json.loads(request.data))
        if self.failure: raise self.failure
        value = {'jsonrpc': '2.0', 'id': self.ident, 'result': {'isError': self.is_error, 'structuredContent': self.payload}}
        return Response(json.dumps(value).encode())

class PauseAdapterTests(unittest.TestCase):
    def setUp(self):
        self.module = candidate()
    def test_confirmed_pause_is_one_mutation(self):
        self.assertIsNotNone(self.module, 'WB pause adapter not implemented')
        client = FakeClient()
        result = self.module.pause_campaign(123, client_factory=lambda: client, pace=lambda: None)
        self.assertEqual(result['status'], 'paused')
        self.assertEqual(result['blockid'], 3)
        self.assertEqual(len(client.sent), 1)
        self.assertEqual(client.sent[0]['params']['arguments'], {'campaign_id': 123})
    def test_invalid_ids_never_create_client(self):
        self.assertIsNotNone(self.module)
        for value in [True, 0, -1, '123', 9223372036854775808]:
            with self.subTest(value=value):
                result = self.module.pause_campaign(value, client_factory=lambda: self.fail('Created client for invalid ID'))
                self.assertEqual(result['status'], 'failed')
                self.assertFalse(result['sender_entered'])
    def test_429_is_never_replayed(self):
        self.assertIsNotNone(self.module)
        c = FakeClient()
        c.failure = urllib.error.HTTPError('https://qrbott.ru/mcp', 429, 'limited', {'Retry-After': '90'}, io.BytesIO(b'{"detail":"limit","retry_after":90}'))
        r = self.module.pause_campaign(123, client_factory=lambda: c, pace=lambda: None)
        self.assertEqual(len(c.sent), 1)
        self.assertEqual(r['retry_after'], 90)
        self.assertNotEqual(r['status'], 'paused')
    def test_transport_unknown_no_replay(self):
        self.assertIsNotNone(self.module)
        c = FakeClient(); c.failure = TimeoutError('fixture-secret')
        r = self.module.pause_campaign(123, client_factory=lambda: c, pace=lambda: None)
        self.assertEqual(r['status'], 'unknown')
        self.assertEqual(len(c.sent), 1)
        self.assertNotIn('fixture-secret', json.dumps(r))
    def test_mismatched_identity_is_not_success(self):
        self.assertIsNotNone(self.module)
        c = FakeClient(); c.payload['campaign_id'] = 999
        r = self.module.pause_campaign(123, client_factory=lambda: c, pace=lambda: None)
        self.assertEqual(r['status'], 'unknown')
    def test_structured_errors_preserved_and_redacted(self):
        self.assertIsNotNone(self.module)
        c = FakeClient(); c.is_error = True
        c.payload = {'status_code': 409, 'detail': 'conflict fixture-secret'}
        r = self.module.pause_campaign(123, client_factory=lambda: c, pace=lambda: None)
        self.assertEqual(r['status_code'], 409)
        self.assertEqual(r['status'], 'failed')
        self.assertNotIn('fixture-secret', json.dumps(r))
    def test_422_means_unchanged_not_success(self):
        self.assertIsNotNone(self.module)
        c = FakeClient(); c.is_error = True
        c.payload = {'status_code': 422, 'detail': 'unchanged'}
        r = self.module.pause_campaign(123, client_factory=lambda: c, pace=lambda: None)
        self.assertEqual(r['status'], 'unchanged')
    def test_error_flag_cannot_confirm_pause(self):
        self.assertIsNotNone(self.module)
        c = FakeClient(); c.is_error = True
        r = self.module.pause_campaign(123, client_factory=lambda: c, pace=lambda: None)
        self.assertNotEqual(r['status'], 'paused')
    def test_missing_tool_is_preflight_failure(self):
        self.assertIsNotNone(self.module)
        c = FakeClient(); c.tools = lambda: []
        r = self.module.pause_campaign(123, client_factory=lambda: c, pace=lambda: None)
        self.assertEqual(r['status'], 'failed')
        self.assertFalse(r['sender_entered'])
        self.assertEqual(c.sent, [])

if __name__ == '__main__': unittest.main()

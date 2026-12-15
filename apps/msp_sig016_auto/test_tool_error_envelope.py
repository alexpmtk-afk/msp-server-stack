"""Synthetic offline errors; no credentials, network or live mutations."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

spec = importlib.util.spec_from_file_location('envelope_client', Path(__file__).parent / 'qrsite_client.py')
assert spec is not None and spec.loader is not None
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)


class ToolErrorEnvelope(unittest.TestCase):
    def failure(self, result):
        c = object.__new__(client.Client)
        c.secrets = {'token': 'fixture-secret'}
        c.tools = Mock(return_value=[{'name': 'stocks_1c'}])
        c.rpc = Mock(return_value=result)
        with self.assertRaises(client.SafeError) as caught:
            c.call('stocks_1c', {})
        c.rpc.assert_called_once_with('tools/call', {'name': 'stocks_1c', 'arguments': {}})
        return caught.exception

    def test_business_shape_does_not_authorize_tracebacks_or_headers(self):
        for detail in ('Traceback (most recent call last): qr_SYNTHETIC_fake',
                       'Authorization: Bearer qr_SYNTHETIC_fake',
                       'X-Api-Key: qr_SYNTHETIC_fake'):
            err = self.failure({'isError': True, 'content': [{'type': 'text', 'text': json.dumps({'status_code': 500, 'detail': detail})}]})
            self.assertTrue(err.details['opaque'])
            self.assertNotIn('SYNTHETIC', str(err))
            self.assertNotIn('Traceback', str(err))
        err = self.failure({'isError': True, 'content': [{'type': 'text', 'text': json.dumps({'status_code': 404, 'detail': 'Не найдены карточки qr_SYNTHETIC_fake'})}]})
        self.assertIn('Не найдены карточки [REDACTED]', str(err))

    def test_wrapped_business_error_keeps_prior_redacted_details(self):
        problem = {'error': {'status_code': 404, 'detail': 'Не найдены карточки fixture-secret'}}
        err = self.failure({'isError': True, 'content': [{'type': 'text', 'text': json.dumps(problem)}]})
        self.assertIn('QRsite 404: Не найдены карточки [REDACTED]', str(err))
        self.assertFalse(err.details['opaque'])
        self.assertTrue(err.details['uncertain'])
        self.assertEqual(err.details['status_code'], 404)
        self.assertNotIn('fixture-secret', str(err))

    def test_wrapped_metadata_is_allowlisted_and_uuid_strict(self):
        job = '12345678-1234-4234-8234-123456789abc'
        problem = {'error': {'status': 429, 'message': 'RATE_LIMITED',
                   'type': 'RateLimitError', 'retry_after': 120, 'job_id': job,
                   'headers': {'Authorization': 'fixture-secret'},
                   'detail': 'Traceback qr_SYNTHETIC_fake_token_not_a_secret'}}
        err = self.failure({'isError': True, 'content': [{'type': 'text', 'text': json.dumps(problem)}]})
        for key, value in {'status_code': 429, 'error_code': 'RATE_LIMITED',
                           'error_type': 'RateLimitError', 'retry_after': 120,
                           'job_id': job}.items():
            self.assertEqual(err.details.get(key), value)
        self.assertTrue(err.details['opaque'])
        for forbidden in ('Authorization', 'fixture-secret', 'Traceback', 'SYNTHETIC'):
            self.assertNotIn(forbidden, str(err))
        for value in ('prefix-' + job, job + '-suffix', '{' + job + '}', 'qr_SYNTHETIC'):
            bad = self.failure({'isError': True, 'structuredContent': {'job_id': value}})
            self.assertNotIn('job_id', bad.details)
        for field in ('error', 'message', 'code'):
            self.assertEqual(self.failure({'isError': True, field: 'PERMISSION_DENIED'}).details.get('error_code'), 'PERMISSION_DENIED')
        bad = self.failure({'isError': True, 'code': 'qr_SYNTHETIC', 'type': 'Traceback', 'retry_after': -1, 'status': True})
        self.assertEqual(set(bad.details), {'boundary', 'opaque', 'uncertain', 'payload_sha256'})

    def test_cli_exposes_safe_error_meta(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        err = self.failure({'isError': True})
        output = StringIO()
        with patch.object(client, 'execute', side_effect=err), patch('sys.argv', ['qrsite', 'call', 'stocks_1c']), redirect_stdout(output):
            self.assertEqual(client.main(), 1)
        value = json.loads(output.getvalue())
        self.assertFalse(value['success'])
        self.assertEqual(value['error_meta'], err.details)
        self.assertIsInstance(value['error'], str)

    def test_unstructured_error_is_opaque_uncertain_fingerprinted_not_dumped(self):
        result = {'isError': True, 'content': [{'type': 'text', 'text': 'Traceback qr_SYNTHETIC_fake_token_not_a_secret'}]}
        err = self.failure(result)
        self.assertEqual(err.details['boundary'], 'tools/call')
        self.assertTrue(err.details['opaque'])
        self.assertTrue(err.details['uncertain'])
        self.assertRegex(err.details['payload_sha256'], r'^[0-9a-f]{64}$')
        self.assertIn(err.details['payload_sha256'], str(err))
        for forbidden in ('Traceback', 'SYNTHETIC', 'technical', 'техническ'):
            self.assertNotIn(forbidden, str(err))
        self.assertEqual(err.details, self.failure(result).details)
        other = self.failure({'isError': True})
        self.assertNotEqual(err.details['payload_sha256'], other.details['payload_sha256'])


    def test_http_throttling_preserves_retry_after_without_mutation_replay(self):
        import io
        import urllib.error
        from email.message import Message
        from unittest.mock import patch
        c=object.__new__(client.Client)
        c.secrets={'ANDREY_MCP_TOKEN':'fixture-secret'}; c.session=None; c.protocol='2025-06-18'
        headers=Message(); headers['Retry-After']='180'
        c._open=Mock(side_effect=urllib.error.HTTPError('https://example.invalid',429,'throttled',headers,io.BytesIO(b'{}')))
        with patch.object(client,'pace'),self.assertRaises(client.SafeError) as caught:
            c.request('/mcp',True,{'method':'tools/call','params':{'name':'marketplaces_stock_fbs_zero'}})
        self.assertEqual(c._open.call_count,1)
        self.assertEqual(caught.exception.details['status_code'],429)
        self.assertEqual(caught.exception.details['retry_after'],180)
        self.assertNotIn('fixture-secret',str(caught.exception))


if __name__ == '__main__':
    unittest.main()

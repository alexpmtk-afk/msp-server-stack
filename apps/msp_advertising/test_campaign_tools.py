import importlib.util
import json
from pathlib import Path
import unittest
import io
import urllib.error
from email.message import Message
from test_mcp import FakeClient


def candidate():
    p=Path(__file__).with_name('campaign_tools.py')
    if not p.exists():return None
    s=importlib.util.spec_from_file_location('campaign_tools_candidate',p)
    assert s is not None and s.loader is not None
    m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m


class StatusClient(FakeClient):
    def __init__(self):
        super().__init__()
        self.failure: Exception | None = None
        self.payload={'campaign_id':123,'blockid':3,'campaign_status_id':11,'status':'paused','status_label':'На паузе'}
    def tools(self):
        t=super().tools()[0];t['name']='wb_campaign_status';t['annotations']={'readOnlyHint':True,'destructiveHint':False};return [t]


class CampaignToolsTests(unittest.TestCase):
    def test_structured_error_code_cannot_confirm_resume(self):
        m=candidate();assert m is not None
        c=StatusClient();c.payload.update(status='resumed',status_code=500)
        def tools():
            t=StatusClient().tools()[0];t['name']='wb_campaign_resume';t['annotations']={'readOnlyHint':False,'destructiveHint':True};return [t]
        c.tools=tools
        r=m.resume_campaign(123,expected_blockid=3,authorized=True,client_factory=lambda:c,pace=lambda:None)
        self.assertEqual(r['status'],'unknown')

    def test_resume_http_500_preserves_uncertain_mutation(self):
        m=candidate();assert m is not None
        c=StatusClient();c.failure=urllib.error.HTTPError('https://qrbott.ru/mcp',500,'server',Message(),io.BytesIO(b''))
        def tools():
            t=StatusClient().tools()[0];t['name']='wb_campaign_resume';t['annotations']={'readOnlyHint':False,'destructiveHint':True};return [t]
        c.tools=tools
        r=m.resume_campaign(123,expected_blockid=3,authorized=True,client_factory=lambda:c,pace=lambda:None)
        self.assertEqual(r['status'],'unknown');self.assertEqual(len(c.sent),1)

    def test_vendor_429_is_one_call_and_preserves_retry_after(self):
        m=candidate();assert m is not None
        c=StatusClient();headers=Message();headers['Retry-After']='7200';c.failure=urllib.error.HTTPError('https://qrbott.ru/mcp',429,'limited',headers,io.BytesIO(b''))
        r=m.status_campaign(123,expected_blockid=3,client_factory=lambda:c,pace=lambda:None)
        self.assertEqual(len(c.sent),1);self.assertEqual(r['retry_after'],7200)

    def test_status_timeout_never_retries_or_echoes_secret(self):
        m=candidate();assert m is not None
        c=StatusClient();c.failure=TimeoutError('fixture-secret')
        r=m.status_campaign(123,expected_blockid=3,client_factory=lambda:c,pace=lambda:None)
        self.assertEqual(r['status'],'unknown');self.assertEqual(len(c.sent),1)
        self.assertNotIn('fixture-secret',json.dumps(r))

    def test_status_requires_explicit_safe_annotations(self):
        m=candidate();assert m is not None
        c=StatusClient();c.tools=lambda:[{'name':'wb_campaign_status','inputSchema':{'type':'object'},'annotations':{}}]
        r=m.status_campaign(123,expected_blockid=3,client_factory=lambda:c,pace=lambda:None)
        self.assertFalse(r['sender_entered']);self.assertEqual(c.sent,[])

    def test_status_uses_one_fixed_read_and_checks_identity(self):
        m=candidate();self.assertIsNotNone(m,'New campaign read adapter is missing')
        assert m is not None
        client=StatusClient();r=m.status_campaign(123,expected_blockid=3,client_factory=lambda:client,pace=lambda:None)
        self.assertEqual(r['status'],'paused');self.assertEqual(r['campaign_status_id'],11)
        self.assertEqual(len(client.sent),1);self.assertEqual(client.sent[0]['params'],{'name':'wb_campaign_status','arguments':{'campaign_id':123}})
        client.payload['blockid']=2
        r=m.status_campaign(123,expected_blockid=3,client_factory=lambda:client,pace=lambda:None)
        self.assertEqual(r['status'],'unknown')

    def test_resume_is_gated_and_sends_only_one_authorized_command(self):
        m=candidate();assert m is not None
        self.assertTrue(hasattr(m,'resume_campaign'),'Resume adapter is missing')
        r=m.resume_campaign(123,expected_blockid=3,client_factory=lambda:self.fail('Unauthorized client created'))
        self.assertEqual(r['status'],'failed');self.assertFalse(r['sender_entered'])
        client=StatusClient();client.payload.update(status='resumed',campaign_status_id=9,changed=True)
        def tools():
            t=StatusClient().tools()[0];t['name']='wb_campaign_resume';t['annotations']={'readOnlyHint':False,'destructiveHint':True};return [t]
        client.tools=tools
        r=m.resume_campaign(123,expected_blockid=3,authorized=True,client_factory=lambda:client,pace=lambda:None)
        self.assertEqual(r['status'],'resumed');self.assertEqual(len(client.sent),1)
        self.assertEqual(client.sent[0]['params']['name'],'wb_campaign_resume')


if __name__=='__main__':unittest.main()

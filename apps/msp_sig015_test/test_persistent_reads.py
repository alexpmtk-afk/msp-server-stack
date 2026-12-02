"""Read-session reuse must preserve independent reads and all write barriers."""
import importlib.util,unittest,sys,io,json,os,inspect,tempfile
from unittest import mock
from pathlib import Path
from typing import Any


class FakeClient:
    def __init__(self):self.initialized=0;self.listed=0;self.called=[]
    def initialize(self):self.initialized+=1
    def tools(self)->list[dict[str,Any]]:
        self.listed+=1
        return [dict(name='marketplaces_stock_get',annotations=dict(readOnlyHint=True),inputSchema=dict(type='object',properties=dict(marketplace=dict(type='string'),blockid=dict(type='integer'),product_id=dict(type='integer')),required=['marketplace','blockid','product_id'],additionalProperties=False))]
    def call(self,name,params):
        self.tools();self.called.append((name,params));return dict(content=[dict(type='text',text='{"fixture":true}')])


class BrokerTests(unittest.TestCase):
    def test_fast_lane_rejects_changed_sdk_before_import_or_credentials(self):
        from apps.msp_sig015_test import persistent_reads as p
        self.assertIn('stock_budget',inspect.signature(p.protected_client).parameters,'Stock budget is not wired into the protected client')
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'client.py';path.write_text("raise AssertionError('Changed SDK was executed')\n")
            with mock.patch.object(p,'CLIENT',path):
                with self.assertRaisesRegex(RuntimeError,'Unreviewed'):p.protected_client(stock_budget=True)

    def test_existing_page_limit_is_not_bypassed(self):
        from apps.msp_sig015_test.persistent_reads import Broker
        def forbidden():self.fail('Credentials loaded for invalid page size')
        with self.assertRaises(ValueError):Broker(client_factory=forbidden).read('stocks_1c',dict(page_size=51))

    def test_remote_readonly_annotation_is_required(self):
        from apps.msp_sig015_test.persistent_reads import Broker
        class Revoked(FakeClient):
            def tools(self):
                tools=super().tools();tools[0]['annotations']['readOnlyHint']=False;return tools
        c=Revoked()
        with self.assertRaises(PermissionError):Broker(client_factory=lambda:c).read('marketplaces_stock_get',dict(marketplace='ozon',blockid=1,product_id=77))
        self.assertEqual(c.called,[])

    def test_request_context_is_rebound_and_never_accepts_arbitrary_environment(self):
        from apps.msp_sig015_test.persistent_reads import Broker,serve
        seen=[]
        class Context(FakeClient):
            def call(self,name,params):seen.append(os.environ.get('MSP_DIAG_SIGNAL_ID'));return super().call(name,params)
        old=os.environ.get('MSP_DIAG_SIGNAL_ID');out=io.StringIO()
        frames=[dict(id=n,name='marketplaces_stock_get',params=dict(marketplace='ozon',blockid=1,product_id=77),context=dict(MSP_DIAG_SIGNAL_ID=str(n),UNTRUSTED_ENV='forbidden')) for n in (1,2)]
        serve(broker=Broker(client_factory=Context),source=io.StringIO(''.join(json.dumps(f)+'\n' for f in frames)),target=out)
        self.assertEqual(seen,['1','2']);self.assertEqual(os.environ.get('MSP_DIAG_SIGNAL_ID'),old)
        self.assertNotEqual(os.environ.get('UNTRUSTED_ENV'),'forbidden')

    def test_child_error_frame_does_not_disclose_error_body(self):
        from apps.msp_sig015_test.persistent_reads import Broker,serve
        class Bad(FakeClient):
            def call(self,name,params):raise RuntimeError('private-placeholder-secrets')
        out=io.StringIO();request=dict(id=1,name='marketplaces_stock_get',params=dict(marketplace='ozon',blockid=1,product_id=77))
        serve(broker=Broker(client_factory=Bad),source=io.StringIO(json.dumps(request)+'\n'),target=out)
        self.assertNotIn('private-placeholder',out.getvalue());self.assertFalse(json.loads(out.getvalue())['ok'])

    def test_write_and_unknown_methods_are_rejected_before_credentials(self):
        from apps.msp_sig015_test.persistent_reads import Broker,PipeReads
        def forbidden():self.fail('Credential loader called for forbidden method')
        b=Broker(client_factory=forbidden);p=PipeReads()
        for name in ('marketplaces_stock_exception_remove','marketplaces_stock_update','marketplaces_dimensions_update','orgobot_price_decide','unknown'):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):b.read(name,{})
                with self.assertRaises(ValueError):p(name,{})
        self.assertIsNone(p.process)

    def test_expired_schema_refreshes_without_reinitializing(self):
        from apps.msp_sig015_test.persistent_reads import Broker
        now=[0.0];c=FakeClient();b=Broker(client_factory=lambda:c,clock=lambda:now[0])
        args=dict(marketplace='ozon',blockid=1,product_id=77)
        b.read('marketplaces_stock_get',args);now[0]=301;b.read('marketplaces_stock_get',args)
        self.assertEqual(c.initialized,1);self.assertEqual(c.listed,2)

    def test_schema_rejects_smuggled_parameters_before_tool_call(self):
        from apps.msp_sig015_test.persistent_reads import Broker
        import jsonschema
        c=FakeClient();b=Broker(client_factory=lambda:c)
        with self.assertRaises(jsonschema.ValidationError):b.read('marketplaces_stock_get',dict(marketplace='ozon',blockid=1,product_id=77,stock=99))
        self.assertEqual(c.called,[]);self.assertIsNone(b.client)

    def test_error_resets_session_and_is_not_replayed(self):
        from apps.msp_sig015_test.persistent_reads import Broker,safe_error
        clients=[]
        class Bad(FakeClient):
            def call(self,name,params):self.called.append((name,params));raise RuntimeError('QRsite HTTP 403 private-placeholder')
        def factory():c=Bad();clients.append(c);return c
        b=Broker(client_factory=factory)
        with self.assertRaises(RuntimeError) as caught:b.read('marketplaces_stock_get',dict(marketplace='ozon',blockid=1,product_id=77))
        self.assertEqual(len(clients),1);self.assertEqual(len(clients[0].called),1);self.assertIsNone(b.client)
        self.assertEqual(safe_error(caught.exception),'MCP read failed HTTP403')
        self.assertNotIn('private-placeholder',safe_error(caught.exception))

    def test_reuses_session_and_schema_but_never_caches_stock_answers(self):
        self.assertIsNotNone(importlib.util.find_spec('apps.msp_sig015_test.persistent_reads'),'Persistent read transport is not implemented')
        from apps.msp_sig015_test.persistent_reads import Broker
        client=FakeClient();broker=Broker(client_factory=lambda:client)
        args=dict(marketplace='ozon',blockid=1,product_id=77)
        for _ in range(3):broker.read('marketplaces_stock_get',args)
        self.assertEqual(client.initialized,1);self.assertEqual(client.listed,1)
        self.assertEqual(len(client.called),3)


class PipeTests(unittest.TestCase):
    def test_deadline_kills_child_without_repeating_request(self):
        from apps.msp_sig015_test.persistent_reads import PipeReads
        reader=PipeReads(command=[sys.executable,'-c','import time;time.sleep(30)'],timeout=.1)
        with self.assertRaises(RuntimeError):reader('stocks_1c',{})
        self.assertIsNone(reader.process);self.assertEqual(reader.stats['process_starts'],1)

    def test_response_id_mismatch_does_not_get_accepted(self):
        from apps.msp_sig015_test.persistent_reads import PipeReads
        code="import sys,json;sys.stdin.readline();print(json.dumps(dict(id=999,ok=True,result={})),flush=True)"
        reader=PipeReads(command=[sys.executable,'-c',code])
        with self.assertRaises(RuntimeError):reader('stocks_1c',{})
        self.assertIsNone(reader.process)

    def test_real_child_pipe_reuses_metadata_and_shuts_down(self):
        from apps.msp_sig015_test import persistent_reads as p
        self.assertTrue(hasattr(p,'PipeReads'),'Persistent protected child process is missing')
        root=str(Path(__file__).resolve().parents[2])
        code=f"import sys;sys.path.insert(0,{root!r});from apps.msp_sig015_test.persistent_reads import Broker,serve;from apps.msp_sig015_test.test_persistent_reads import FakeClient;serve(broker=Broker(client_factory=FakeClient))"
        reader=p.PipeReads(command=[sys.executable,'-c',code])
        try:
            for _ in range(2):
                result=reader('marketplaces_stock_get',dict(marketplace='ozon',blockid=1,product_id=77))
                self.assertIn('content',result)
            self.assertEqual(reader.stats['last_child']['initializations'],1)
            self.assertEqual(reader.stats['last_child']['metadata_fetches'],1)
            process=reader.process
        finally:reader.close()
        self.assertIsNotNone(process.poll())


class RuntimeTransportTests(unittest.TestCase):
    def test_budget_settings_require_boolean_transport_and_bounded_slice(self):
        from apps.msp_sig015_test import runtime
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'settings.json'
            for params in (dict(stock_read_budget='yes'),dict(stock_read_budget=True,persistent_read_transport=False),dict(distribution_slice_reads=True),dict(distribution_slice_reads=25),dict(distribution_slice_reads=0)):
                path.write_text(json.dumps(params))
                with self.assertRaises(ValueError):runtime.settings_for(path)

    def test_runtime_passes_stock_budget_to_protected_child(self):
        from apps.msp_sig015_test import runtime
        passed=[]
        class Reader:
            stats={}
            def __init__(self,**kwargs):passed.append(kwargs)
            def close(self):pass
        with runtime.transport_for(dict(persistent_read_transport=True,stock_read_budget=True),lambda *a:None,reader_factory=Reader):pass
        self.assertEqual(passed,[dict(stock_budget=True)])

    def test_runtime_uses_reused_reads_but_keeps_command_transport(self):
        from apps.msp_sig015_test import runtime
        self.assertTrue(hasattr(runtime,'transport_for'),'Runtime integration is missing')
        reads=[];writes=[];closed=[]
        class Reader:
            stats={}
            def __call__(self,name,params):reads.append((name,params));return dict(structuredContent=dict(quantity=4))
            def close(self):closed.append(True)
        def fallback(name,params):writes.append((name,params));return dict(job_id='test-existing-path')
        with runtime.transport_for(dict(persistent_read_transport=True),fallback,reader_factory=Reader) as (rpc,stats):
            self.assertEqual(rpc('stocks_1c',dict(offer_id='literal/1')),dict(quantity=4))
            self.assertEqual(rpc('marketplaces_stock_exception_remove',dict(request_key='same-key')),dict(job_id='test-existing-path'))
        self.assertEqual(len(reads),1);self.assertEqual(len(writes),1);self.assertEqual(closed,[True])


if __name__=='__main__':unittest.main()

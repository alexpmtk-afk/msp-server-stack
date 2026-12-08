"""Fixed WB campaign reads over the existing protected one-shot transport.

No generic allowlist expansion, no automatic retry of a tools/call. The caller
owns durable admission/vendor quota; the morning reader persists both.
"""
import importlib.util
import json
import math
from pathlib import Path
import urllib.error
import urllib.request


def _transport():
    spec = importlib.util.spec_from_file_location('campaign_existing_transport', Path(__file__).with_name('mcp.py'))
    if spec is None or spec.loader is None:
        raise ImportError('Existing campaign transport unavailable')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _call(tool, campaign_id, expected_blockid, *, client_factory=None, pace=None, qrsite_scope=None):
    if tool not in ('wb_campaign_status', 'wb_campaign_resume'):
        return {'status': 'failed', 'sender_entered': False, 'detail': 'Unreviewed campaign method'}
    if type(campaign_id) is not int or not 1 <= campaign_id <= 9223372036854775807 or type(expected_blockid) is not int or expected_blockid <= 0:
        return {'status': 'failed', 'sender_entered': False, 'detail': 'Invalid campaign identity'}
    entered = False
    try:
        helper = _transport()
        if client_factory is None:
            module = helper._client_module()
            client_factory = module.Client
            if pace is None:
                pace = module.pace
        client = client_factory()
        client.initialize()
        tools = [t for t in client.tools() if t.get('name') == tool]
        if len(tools) != 1:
            raise ValueError('Campaign tool unavailable or ambiguous')
        annotation = tools[0].get('annotations', {})
        is_read = tool == 'wb_campaign_status'
        if annotation.get('readOnlyHint') is not is_read or annotation.get('destructiveHint') is not (not is_read):
            raise ValueError('Campaign read safety contract mismatch')
        args = {'campaign_id': campaign_id}
        if qrsite_scope is not None:
            args['qrsite_scope'] = qrsite_scope
        import jsonschema
        jsonschema.validate(args, tools[0]['inputSchema'])
        client.ident += 1
        body = {'jsonrpc': '2.0', 'id': client.ident, 'method': 'tools/call', 'params': {'name': tool, 'arguments': args}}
        headers = {'Authorization': 'Bearer ' + client.secrets['ANDREY_MCP_TOKEN'], 'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json', 'MCP-Protocol-Version': client.protocol}
        if client.session:
            headers['Mcp-Session-Id'] = client.session
        request = urllib.request.Request('https://qrbott.ru/mcp', headers=headers, data=json.dumps(body).encode(), method='POST')
        if pace is not None:
            pace()
        entered = True
        with client._open(request) as response:
            raw = response.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                raise ValueError('MCP response too large')
            rpc = client.redact(helper._decode(raw, response.headers.get('Content-Type', ''), client.ident))
        if not isinstance(rpc.get('result'), dict) or rpc.get('error'):
            return {'status': 'unknown', 'sender_entered': True, 'detail': 'MCP result unconfirmed'}
        result = rpc['result']
        payload = helper._payload(result)
        output = dict(payload)
        code = payload.get('status_code', payload.get('http_code'))
        if result.get('isError') or payload.get('error') or payload.get('success') is False or (type(code) is int and code >= 400):
            output['status'] = ('unchanged' if code == 422 else 'unknown' if not is_read and
                                (type(code) is not int or code >= 500) else 'failed')
        elif (type(payload.get('campaign_id')) is not int or payload['campaign_id'] != campaign_id or
              type(payload.get('blockid')) is not int or payload['blockid'] != expected_blockid):
            output.update(status='unknown', detail='Campaign identity not verified')
        elif not is_read:
            if payload.get('status') not in ('resumed', 'active') or (payload.get('status') == 'active' and payload.get('changed') is not False):
                output.update(status='unknown', detail='Campaign resume not confirmed')
        elif (
              type(payload.get('campaign_status_id')) is not int or payload['campaign_status_id'] < 1 or
              not isinstance(payload.get('status'), str) or not payload['status'] or
              not isinstance(payload.get('status_label'), str) or not payload['status_label']):
            output.update(status='unknown', detail='Campaign status identity or response not verified')
        elif payload['campaign_status_id'] in {4, 7, 9, 11} and payload['status'] != {4: 'ready', 7: 'completed', 9: 'active', 11: 'paused'}[payload['campaign_status_id']]:
            output.update(status='unknown', detail='Campaign status fields contradict')
        output.update(requested_campaign_id=campaign_id, sender_entered=True, raw_mcp=result)
        return output
    except urllib.error.HTTPError as error:
        state = ('unchanged' if error.code == 422 else 'unknown' if tool == 'wb_campaign_resume' and entered and
                 error.code not in (400, 401, 403, 404, 409, 429) else 'failed')
        output = {'status': state, 'sender_entered': entered, 'http_code': error.code, 'status_code': error.code}
        try:
            raw_retry = error.headers.get('Retry-After') if error.headers is not None else None
            if isinstance(raw_retry, str):
                retry = float(raw_retry)
                if math.isfinite(retry) and retry >= 0:
                    output['retry_after'] = retry
        except (TypeError, ValueError, AttributeError):
            pass
        error.close()
        return output
    except (Exception, SystemExit) as error:
        return {'status': 'unknown' if entered else 'failed', 'sender_entered': entered, 'error_type': type(error).__name__, 'detail': 'Campaign MCP call unconfirmed' if entered else 'Campaign MCP preflight failed'}


def status_campaign(campaign_id, *, expected_blockid, **kwargs):
    return _call('wb_campaign_status', campaign_id, expected_blockid, **kwargs)


def resume_campaign(campaign_id, *, expected_blockid, authorized=False, **kwargs):
    """Explicit admission only; caller MUST persist once-only command claim first."""
    if authorized is not True:
        return {'status': 'failed', 'sender_entered': False, 'detail': 'Explicit resume authorization required'}
    return _call('wb_campaign_resume', campaign_id, expected_blockid, **kwargs)

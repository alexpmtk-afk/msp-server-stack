"""One-shot WB campaign pause over the existing authenticated MCP transport.

Do not add this mutation to the generic client's retrying request path. Read-only
initialization/discovery may use its policy; the actual pause enters the sender
at most once. All post-entry unknown outcomes require reconciliation.
"""
import importlib.util
import json
from pathlib import Path
import sys
import urllib.error
import urllib.request

TOOL = 'wb_campaign_pause'
CLIENT = Path('/home/hermes/.hermes/plugins/qrsite/client.py')


def _client_module():
    spec = importlib.util.spec_from_file_location('msp_advertising_existing_qrsite', CLIENT)
    if spec is None or spec.loader is None:
        raise ImportError('Existing protected QRsite client unavailable')
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _decode(raw, content_type, ident):
    text = raw.decode('utf-8')
    if 'text/event-stream' not in content_type:
        result = json.loads(text)
        if result.get('id') != ident:
            raise ValueError('Mismatched RPC response')
        return result
    for event in text.replace('\r\n', '\n').split('\n\n'):
        body = '\n'.join(line[5:].lstrip() for line in event.splitlines() if line.startswith('data:'))
        if body:
            result = json.loads(body)
            if result.get('id') == ident:
                return result
    raise ValueError('Missing matching MCP response')


def _payload(result):
    structured = result.get('structuredContent')
    if isinstance(structured, dict):
        return structured
    for block in result.get('content', []):
        if isinstance(block, dict) and block.get('type') == 'text':
            try:
                value = json.loads(block.get('text', ''))
            except (ValueError, TypeError):
                continue
            if isinstance(value, dict):
                return value
    return {}


def _normalise(result, campaign_id):
    payload = _payload(result)
    output = dict(payload)
    code = payload.get('status_code', payload.get('http_code'))
    status = payload.get('status')
    if code == 422:
        status = 'unchanged'
    elif code in (400, 401, 403, 404, 409, 429):
        status = 'failed'
    elif result.get('isError'):
        status = 'unknown'
    elif status == 'paused':
        if type(payload.get('campaign_id')) is not int or payload['campaign_id'] != campaign_id or type(payload.get('blockid')) is not int or payload['blockid'] <= 0:
            status = 'unknown'
            output['detail'] = 'MCP pause confirmation identity is not verified'
    elif status not in ('unchanged', 'unknown'):
        status = 'unknown'
    output.update(status=status, requested_campaign_id=campaign_id, sender_entered=True, raw_mcp=result)
    return output


def pause_campaign(campaign_id, *, client_factory=None, pace=None):
    """Return an evidence envelope, never replay a possible campaign mutation."""
    if type(campaign_id) is not int or not 1 <= campaign_id <= 9223372036854775807:
        return {'status': 'failed', 'detail': 'Invalid campaign_id', 'sender_entered': False}
    client = None
    entered = False
    try:
        if client_factory is None:
            module = _client_module()
            client_factory = module.Client
            if pace is None:
                pace = module.pace
        client = client_factory()
        client.initialize()
        matches = [tool for tool in client.tools() if tool.get('name') == TOOL]
        if len(matches) != 1:
            raise ValueError('WB campaign pause tool unavailable or ambiguous')
        import jsonschema
        schema = matches[0].get('inputSchema')
        if not isinstance(schema, dict) or not schema:
            raise ValueError('WB campaign pause schema unavailable')
        jsonschema.validate({'campaign_id': campaign_id}, schema)
        if matches[0].get('annotations', {}).get('readOnlyHint') is True:
            raise ValueError('WB campaign pause contract mismatch')
        client.ident += 1
        body = {'jsonrpc': '2.0', 'id': client.ident, 'method': 'tools/call', 'params': {'name': TOOL, 'arguments': {'campaign_id': campaign_id}}}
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
            rpc = client.redact(_decode(raw, response.headers.get('Content-Type', ''), client.ident))
        if not isinstance(rpc.get('result'), dict) or rpc.get('error'):
            return {'status': 'unknown', 'detail': 'MCP protocol result unconfirmed', 'sender_entered': True, 'raw_mcp': rpc}
        return _normalise(rpc['result'], campaign_id)
    except urllib.error.HTTPError as error:
        # Even an HTTP error is a durable outcome; never resend automatically.
        output = {'status': 'failed' if error.code in (400, 401, 403, 404, 409, 429) else 'unchanged' if error.code == 422 else 'unknown', 'http_code': error.code, 'status_code': error.code, 'sender_entered': entered}
        try:
            problem = json.loads(error.read(65536))
            output['raw_mcp'] = client.redact(problem) if client is not None else {}
            if isinstance(problem, dict) and client is not None:
                for key in ('detail', 'retry_after'):
                    if key in problem:
                        output[key] = client.redact(problem[key])
        except (ValueError, TypeError, AttributeError):
            pass
        retry = error.headers.get('Retry-After') if error.headers else None
        if retry is not None:
            try:
                output['retry_after'] = float(retry)
            except (ValueError, TypeError):
                pass
        return output
    except (Exception, SystemExit) as error:
        # Never log exception text/locals: third-party errors may contain secrets.
        return {'status': 'unknown' if entered else 'failed', 'sender_entered': entered, 'error_type': type(error).__name__, 'detail': 'MCP pause outcome unknown; verify campaign before retry' if entered else 'MCP pause preflight failed; no mutation sent'}

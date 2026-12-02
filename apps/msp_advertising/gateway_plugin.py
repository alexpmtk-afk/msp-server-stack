"""Advertising handler on the existing Telegram application; one durable worker."""
import asyncio
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import traceback

ROOT = Path('/home/hermes/.local/share/msp/advertising')
GROUP = -17860
WORKER = 'msp_advertising_worker'
REVISION = 2


def atomic_json(path, payload):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
    temp.chmod(0o600)
    os.replace(temp, path)


def attach(application, runtime, io, root):
    from telegram import Update
    from telegram.ext import ApplicationHandlerStop, TypeHandler
    for h in list(application.handlers.get(GROUP, [])):
        if getattr(h.callback, '_msp_advertising', False):
            application.remove_handler(h, group=GROUP)
    callback = io.e.build_handler(runtime, ApplicationHandlerStop)
    callback._msp_advertising = True
    application.add_handler(TypeHandler(Update, callback, block=True), group=GROUP)
    for task in asyncio.all_tasks():
        if task.get_name() == WORKER and not task.done():
            task.cancel()
    async def pump():
        cycle = 0
        while True:
            error, frames = None, []
            try:
                await asyncio.to_thread(io.scan_archive, runtime)
                await asyncio.to_thread(runtime.tick)
            except Exception as exc:
                error = type(exc).__name__
                frames = [{'file': f.filename, 'line': f.lineno, 'function': f.name} for f in traceback.extract_tb(exc.__traceback__)]
            cycle += 1
            atomic_json(root/'worker-health.json', {'pid': os.getpid(), 'revision': REVISION, 'updated_at': io.e.now(), 'cycle': cycle, 'worker_count': sum(t.get_name() == WORKER and not t.done() and not t.cancelling() for t in asyncio.all_tasks()), 'error_type': error, 'frames': frames})
            await asyncio.sleep(2)
    task = asyncio.get_running_loop().create_task(pump(), name=WORKER)
    application.bot_data[WORKER] = task
    return task


def wire_advertising_owned_resume_v2(application, adapter):
    from hermes_constants import get_hermes_home
    if get_hermes_home().resolve() != Path('/home/hermes/.hermes').resolve():
        return
    config = json.loads((ROOT/'settings.json').read_text())
    if config.get('enabled') is not True or config.get('mode') != 'live':
        return
    spec = importlib.util.spec_from_file_location('msp_advertising_integrations_v1', ROOT/'integrations.py')
    if spec is None or spec.loader is None:
        raise ImportError('Missing advertising integrations')
    io = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = io
    spec.loader.exec_module(io)
    transport = io.load('msp_advertising_existing_transport', '/home/hermes/.local/share/msp/sig032-approval/flow.py')
    def parent(post):
        sources = runtime.store.rows('SELECT source_json FROM advertising_sources WHERE message_id=?', (post,))
        return io.discussion_root(post, json.loads(sources[0]['source_json'])['text'])
    runtime = io.e.Runtime(io.e.Store(io.REGISTRY), io.Google(config['cabinet_blocks']), io.pause_campaign, transport.api, parent, config, io.Bridge())
    task = attach(application, runtime, io, ROOT)
    hashes = {n: hashlib.sha256((ROOT/n).read_bytes()).hexdigest() for n in ('engine.py','integrations.py','mcp.py')}
    atomic_json(ROOT/'gateway-ready.json', {'pid': os.getpid(), 'revision': REVISION, 'loaded_at': io.e.now(), 'handler_count': sum(getattr(h.callback, '_msp_advertising', False) for h in application.handlers.get(GROUP, [])), 'worker': task.get_name(), 'model_calls_enabled': False, 'uses_existing_telegram_receiver': True, 'hashes': hashes, 'plugin_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), 'settings': config})


# The adapter keeps (plugin, factory.__qualname__) after disable/enable. A new
# implementation must have a new qualname; attach replaces only our own hooks.
wire_advertising_v1 = wire_advertising_owned_resume_v2

def register(ctx):
    ctx.register_platform_handler('telegram', wire_advertising_owned_resume_v2)

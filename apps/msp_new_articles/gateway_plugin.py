"""Attach new-article ingress/callbacks to the existing Hermes Telegram receiver."""
import asyncio
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import traceback

ROOT = Path('/home/hermes/.local/share/msp/new-articles')
GROUP = -17850
WORKER = 'msp_new_articles_worker'
REVISION = 3


class _MspFastGate:
    def due(self):return True
    def completed(self):pass
    def failed(self):pass


def _msp_idle_gate(component,**paths):
    try:
        spec=importlib.util.spec_from_file_location('_msp_idle_polling_v1','/home/hermes/.local/share/msp/polling/msp_idle_polling.py')
        if spec is None or spec.loader is None:raise ImportError('Missing idle helper')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        return module.make_gate(component,**paths)
    except Exception:return _MspFastGate()


def atomic_json(path, value):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2))
    temp.chmod(0o600)
    os.replace(temp, path)


def attach(application, runtime, io, root):
    from telegram import Update
    from telegram.ext import ApplicationHandlerStop, TypeHandler
    for handler in list(application.handlers.get(GROUP, [])):
        if getattr(handler.callback, '_msp_new_articles', False):
            application.remove_handler(handler, group=GROUP)
    callback = io.e.build_handler(runtime, ApplicationHandlerStop)
    callback._msp_new_articles = True
    application.add_handler(TypeHandler(Update, callback, block=True), group=GROUP)
    for task in asyncio.all_tasks():
        if task.get_name() == WORKER and not task.done():
            task.cancel()
    async def pump():
        cycle = 0
        idle_gate=_msp_idle_gate('new-articles',registry=runtime.store.path,settings=root/'settings.json')
        while True:
            error, frames = None, []
            try:
                if await asyncio.to_thread(getattr(runtime,'import_pending',lambda:False)) or await asyncio.to_thread(idle_gate.due):
                    await asyncio.to_thread(io.scan_archive, runtime)
                    await asyncio.to_thread(runtime.tick)
                    idle_gate.completed()
            except Exception as exc:
                idle_gate.failed()
                error = type(exc).__name__
                frames = [{'file': f.filename, 'line': f.lineno, 'function': f.name} for f in traceback.extract_tb(exc.__traceback__)]
            cycle += 1
            atomic_json(root/'worker-health.json', {'pid': os.getpid(), 'revision': REVISION, 'updated_at': io.e.now(), 'cycle': cycle, 'worker_count': sum(t.get_name() == WORKER and not t.done() and not t.cancelling() for t in asyncio.all_tasks()), 'error_type': error, 'frames': frames})
            await asyncio.sleep(2)
    task = asyncio.get_running_loop().create_task(pump(), name=WORKER)
    application.bot_data[WORKER] = task
    return task


def wire_new_articles_nomenclature_v3(application, adapter):
    from hermes_constants import get_hermes_home
    if get_hermes_home().resolve() != Path('/home/hermes/.hermes').resolve():
        return
    config = json.loads((ROOT/'settings.json').read_text())
    if not config['enabled']:
        return
    spec = importlib.util.spec_from_file_location('msp_new_articles_integrations_v1', ROOT/'integrations.py')
    if spec is None or spec.loader is None:
        raise ImportError('Missing new articles integrations')
    io = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = io
    spec.loader.exec_module(io)
    transport = io.load('msp_new_articles_existing_transport', '/home/hermes/.local/share/msp/sig032-approval/flow.py')
    runtime = io.Runtime(io.e.Store(io.REGISTRY), transport.api, io.Google, io.Bridge(), io.discussion_root, config)
    task = attach(application, runtime, io, ROOT)
    hashes = {name: hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in ('engine.py', 'integrations.py','nomenclature.py')}
    atomic_json(ROOT/'gateway-ready.json', {'pid': os.getpid(), 'revision': REVISION, 'loaded_at': io.e.now(), 'handler_count': sum(getattr(h.callback, '_msp_new_articles', False) for h in application.handlers.get(GROUP, [])), 'worker': task.get_name(), 'model_calls_enabled': False, 'uses_existing_telegram_receiver': True, 'hashes': hashes, 'plugin_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), 'settings': config})


def register(ctx):
    ctx.register_platform_handler('telegram', wire_new_articles_nomenclature_v3)

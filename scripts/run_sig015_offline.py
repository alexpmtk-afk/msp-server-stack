#!/usr/bin/env python3
"""Run SIG015 offline fixtures with sockets and production data/credentials denied."""
import argparse
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

GUARD = '''import os,sys
from pathlib import Path

def deny(event,args):
    if event.startswith('socket.'):
        raise PermissionError('OFFLINE_SOCKET_DENIED')
    if event == 'open' and args and isinstance(args[0],(str,bytes,os.PathLike)):
        path = os.fsdecode(args[0])
        forbidden = ('/opt/mcp/data/', '/.config/hermes-github/', '/.hermes/.env',
                     'credentials.json', 'service-account.json', '/qrsite/credentials')
        if any(x in path for x in forbidden):
            raise PermissionError('OFFLINE_PRODUCTION_READ_DENIED')
sys.addaudithook(deny)
'''


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument('--runtime', type=Path, help='Import installed core first; fixtures remain in source checkout')
    p.add_argument('--system', action='store_true', help='Exclude only Hermes-native Gateway fixture')
    p.add_argument('--allow-asyncio-unix-pair', action='store_true', help='Native Gateway fixture only: allow AF_UNIX creation, never connections')
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    root = args.root.resolve()
    sys.path.insert(0, str(root))
    pkg = None
    if args.runtime:
        pkg = importlib.import_module('apps.msp_sig015_test')
        pkg.__path__ = [str(args.runtime.resolve()), str(root/'apps/msp_sig015_test')]
    with tempfile.TemporaryDirectory(prefix='sig015-offline-') as directory:
        hook = Path(directory)/'sitecustomize.py'
        guard = GUARD
        if args.allow_asyncio_unix_pair:
            guard = guard.replace("if event.startswith('socket.'):", "if event.startswith('socket.') and not (event == 'socket.__new__' and args[1] == 1):")
        hook.write_text(guard)
        os.environ['PYTHONPATH'] = directory+os.pathsep+str(root)+os.pathsep+os.environ.get('PYTHONPATH', '')
        # Also apply to this process; spawned interpreters load the same hook.
        exec(compile(guard, str(hook), 'exec'), {})
        if args.runtime:
            assert pkg is not None
            # Pin the installed core first, then resolve release fixtures.
            # Old installed test_daily_reuse must not hide a new regression.
            for name in ('worker', 'live', 'human_exception', 'daily_reuse', 'runtime', 'connection_retry', 'partial_batches'):
                importlib.import_module('apps.msp_sig015_test.'+name)
            pkg.__path__ = [str(root/'apps/msp_sig015_test'), str(args.runtime.resolve())]
        names = ['apps.msp_sig015_test.'+path.stem for path in sorted((root/'apps/msp_sig015_test').glob('test_*.py'))
                 if not (args.system and path.name == 'test_human_gateway.py')]
        result = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromNames(names))
        loaded = {}
        for name in ('worker', 'live', 'human_exception', 'daily_reuse', 'runtime', 'connection_retry', 'partial_batches'):
            mod = sys.modules.get('apps.msp_sig015_test.'+name)
            if mod and mod.__file__:
                loaded[name] = mod.__file__
        fixtures = {name: sys.modules['apps.msp_sig015_test.'+name].__file__
                    for name in ('test_partial_batches', 'test_daily_reuse')}
        if args.runtime:
            assert all(Path(path).parent == args.runtime.resolve() for path in loaded.values())
            for path in fixtures.values():
                assert path is not None
                assert Path(path).parent == root/'apps/msp_sig015_test'
        receipt = dict(success=result.wasSuccessful(), tests=result.testsRun,
            failures=len(result.failures), errors=len(result.errors), system=args.system,
            socket_and_production_credentials_denied=not args.allow_asyncio_unix_pair,
            network_connections_and_credentials_denied=True, asyncio_unix_pair_allowed=args.allow_asyncio_unix_pair, core_loaded_from=loaded,
            fixture_loaded_from=fixtures, runtime=str(args.runtime) if args.runtime else None)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(receipt, ensure_ascii=False, indent=2)+'\n')
    print(json.dumps(receipt, ensure_ascii=False))
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())

"""Run real SIG016 recovery tests with network/credential guards."""
import argparse
import builtins
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1])
p.add_argument('--all',action='store_true')
p.add_argument('--output',type=Path)
a=p.parse_args()
root=a.root.resolve()
sys.path.insert(0,str(root))

def audit(event,args):
    if event in ('socket.connect','socket.getaddrinfo','subprocess.Popen'):
        raise PermissionError('SIG016 offline effect guard')
    if event=='open' and args and isinstance(args[0],(str,bytes)):
        value=os.fsdecode(args[0])
        if '/secrets/' in value or value.endswith(('.env','auth.json')):
            raise PermissionError('SIG016 offline credential guard')
sys.addaudithook(audit)
with tempfile.TemporaryDirectory(prefix='sig016-offline-') as tmp:
    os.environ['MSP_DIAG_DB']=str(Path(tmp)/'diagnostics.sqlite3')
    os.environ['HERMES_HOME']=str(Path(tmp)/'hermes')
    # Use checked-in diagnostic implementation when available; the loader's
    # fail-open no-op fallback otherwise never touches production state.
    diag=root/'apps/msp_diagnostics/journal.py'
    if diag.exists():os.environ['MSP_DIAG_IMPLEMENTATION']=str(diag)
    loader=unittest.defaultTestLoader
    suite=loader.discover(str(root/'apps/msp_sig016_auto'),top_level_dir=str(root)) if a.all else loader.loadTestsFromNames(['apps.msp_sig016_auto.test_recovery','apps.msp_sig016_auto.test_tool_error_envelope'])
    result=unittest.TextTestRunner(verbosity=2).run(suite)
    evidence=dict(success=result.wasSuccessful(),tests_run=result.testsRun,failures=len(result.failures),errors=len(result.errors),skipped=len(result.skipped),network_guard=True,credential_guard=True,root=str(root))
    if a.output:
        a.output.parent.mkdir(parents=True,exist_ok=True)
        a.output.write_text(json.dumps(evidence,indent=2)+'\n')
    print(json.dumps(evidence))
sys.exit(0 if result.wasSuccessful() else 1)

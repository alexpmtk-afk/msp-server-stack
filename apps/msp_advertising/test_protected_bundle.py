import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from test_protected_reader import load,ROOT

class Bundle(unittest.TestCase):
    def test_build_is_deterministic_pinned_and_one_physical_line(self):
        m=load('protected_bundle');self.assertIsNotNone(m,'Reproducible owner package builder is missing')
        seed=dict(enabled=True,path='/var/lib/msp-advertising-probe-21-20261205/result.json',sha256='1'*64,metadata_sha256='2'*64,sdk_sha256=hashlib.sha256((ROOT/'diagnostics.py').read_bytes()).hexdigest(),scope=dict(op='diagnose',day='2026-12-05',cabinet='wb_laser_master',campaign_id=21,start='2026-11-28',end='2026-12-04'))
        with tempfile.TemporaryDirectory() as td:
            first=m.build(ROOT,seed,Path(td)/'one');second=m.build(ROOT,seed,Path(td)/'two')
            self.assertEqual((Path(td)/'one/payload.tar').read_bytes(),(Path(td)/'two/payload.tar').read_bytes())
            command=(Path(td)/'one/install-command.txt').read_text()
            self.assertEqual(len(command.splitlines()),1);self.assertLess(len(command.encode()),16384)
            self.assertEqual(hashlib.sha256(command.encode()).hexdigest(),first['command_sha256'])
            subprocess.run(['/bin/bash','-n','-c',command],check=True)
            bootstrap=load('protected_bootstrap')
            bootstrap.validate_archive((Path(td)/'one/payload.tar').read_bytes(),first['archive_sha256'],first['manifest_sha256'])
            with self.assertRaises(FileExistsError):m.build(ROOT,seed,Path(td)/'one')
    def test_seed_cannot_copy_arbitrary_private_config_into_payload(self):
        m=load('protected_bundle');self.assertIsNotNone(m)
        with tempfile.TemporaryDirectory() as td,self.assertRaises(ValueError):
            m.build(ROOT,{'token':True},Path(td)/'out')

if __name__=='__main__':unittest.main()

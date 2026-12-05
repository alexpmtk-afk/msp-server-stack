"""Installer transactions are tested in an isolated prefix, never systemd/root."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from test_protected_reader import load,ROOT

class Installer(unittest.TestCase):
    def test_import_waits_for_root_snapshot_pin(self):
        m=load('protected_install');self.assertIsNotNone(m)
        with tempfile.TemporaryDirectory() as td:
            stage=Path(td)
            (stage/'protected_reader.py').write_text("raise RuntimeError('UNVERIFIED_CODE_WAS_EXECUTED')")
            (stage/'manifest.json').write_text(json.dumps({'files':{'protected_reader.py':'0'*64}}))
            with self.assertRaises((ValueError,PermissionError)):
                m.install(stage,prefix=stage/'host',uid=os.geteuid(),runner=lambda *a,**k:None)
    def test_complete_prefix_transaction_under_restrictive_umask_and_no_reinstall(self):
        m=load('protected_install');self.assertIsNotNone(m)
        with tempfile.TemporaryDirectory() as td:
            prefix=Path(td)/'host';stage=Path(td)/'stage';stage.mkdir()
            for path in ('usr/local/lib','var/lib','etc/systemd/system'):(prefix/path).mkdir(parents=True,exist_ok=True)
            reader=load('protected_reader')
            for name in reader.FILES:
                p=stage/name;p.write_bytes(b'{"enabled":false}' if name=='seed.json' else (ROOT/name).read_bytes());p.chmod(0o644)
            (stage/'manifest.json').write_text(json.dumps({'files':{name:hashlib.sha256((stage/name).read_bytes()).hexdigest() for name in reader.FILES}}))
            release=hashlib.sha256((stage/'manifest.json').read_bytes()).hexdigest();calls=[]
            def runner(argv,**kwargs):
                calls.append(argv)
                out=json.dumps(dict(status='READY',protocol=1,release=release,source_verified_live=True,mutations=0)) if '/usr/sbin/runuser' in argv else ('enabled' if 'is-enabled' in argv else ('123' if '--property=MainPID' in argv else ''))
                return SimpleNamespace(stdout=out,returncode=0)
            old=os.umask(0o077)
            try:result=m.install(stage,prefix=prefix,uid=os.geteuid(),runner=runner)
            finally:os.umask(old)
            self.assertEqual(result['status'],'SYNTHETIC_PREFIX_ONLY')
            for name in reader.FILES:self.assertEqual((prefix/'usr/local/lib/msp-wb-advertising-reader'/name).stat().st_mode&0o777,0o644)
            self.assertTrue(any('enable' in c for c in calls));count=len(calls)
            with self.assertRaises(FileExistsError):m.install(stage,prefix=prefix,uid=os.geteuid(),runner=runner)
            self.assertEqual(len(calls),count)
    def test_scoped_payload_refuses_unknown_existing_targets_before_any_write(self):
        m=load('protected_install');self.assertIsNotNone(m,'Root-owned installer is missing')
        with tempfile.TemporaryDirectory() as td:
            prefix=Path(td)/'host';stage=Path(td)/'stage';stage.mkdir()
            for name in load('protected_reader').FILES:
                p=stage/name
                p.write_bytes(b'{"enabled":false}' if name=='seed.json' else (ROOT/name).read_bytes());p.chmod(0o644)
            (stage/'manifest.json').write_text(json.dumps({'files':{name:hashlib.sha256((stage/name).read_bytes()).hexdigest() for name in load('protected_reader').FILES}}))
            target=prefix/'usr/local/lib/msp-wb-advertising-reader';target.mkdir(parents=True)
            marker=target/'keep';marker.write_text('UNKNOWN EXISTING INSTALL')
            calls=[]
            with self.assertRaises((ValueError,FileExistsError,PermissionError)):
                m.install(stage,prefix=prefix,uid=os.geteuid(),runner=lambda *a,**k:calls.append(a))
            self.assertEqual(marker.read_text(),'UNKNOWN EXISTING INSTALL');self.assertEqual(calls,[])
            self.assertFalse((prefix/'etc/systemd/system/msp-wb-advertising-reader.socket').exists())
    def test_units_have_no_timer_no_credentials_copy_and_fixed_socket(self):
        s=ROOT/'msp-wb-advertising-reader.service';p=ROOT/'msp-wb-advertising-reader.socket'
        self.assertTrue(s.exists() and p.exists(),'Socket/service installation is missing')
        unit=s.read_text();socket=p.read_text()
        for item in ('User=root','ProtectHome=true','ProtectSystem=strict','NoNewPrivileges=true','Restart=no','MemoryMax=256M','StateDirectoryMode=0700'):self.assertIn(item,unit)
        self.assertIn('ListenStream=/run/msp-wb-advertising-reader.sock',socket)
        self.assertIn('SocketMode=0600',socket);self.assertIn('SocketUser=hermes',socket)
        self.assertNotIn('OnCalendar=',unit+socket)
    def test_nonroot_installer_refuses_without_systemctl(self):
        from unittest.mock import patch
        m=load('protected_install');self.assertIsNotNone(m)
        with patch.object(m.os,'geteuid',return_value=1001),patch.object(m.subprocess,'run') as runner:
            self.assertEqual(m.main(),2);runner.assert_not_called()

if __name__=='__main__':unittest.main()

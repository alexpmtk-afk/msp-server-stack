"""Exercise the complete installer on an unprivileged filesystem fixture."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

BASE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('token_recovery_install', BASE / 'install.py')
assert spec and spec.loader
installer = importlib.util.module_from_spec(spec); spec.loader.exec_module(installer)


class Installer(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR'))
        self.root = Path(self.temp.name)
        self.source = self.root / 'package'; self.source.mkdir(mode=0o700)
        self.live = self.root / 'usr/local/lib/msp-cabinet-token-checks'; self.live.mkdir(parents=True)
        self.state = self.root / 'var/lib/msp-cabinet-token-checks'; self.state.mkdir(parents=True)
        self.before = {}
        for name in installer.FILES:
            self.before[name] = ('VALUE = "old-'+name+'"\n').encode()
            (self.live / name).write_bytes(self.before[name])
            (self.source / name).write_text('VALUE = "new-'+name+'"\n')
        for rel in installer.UNCHANGED:
            path = self.root / rel; path.parent.mkdir(parents=True, exist_ok=True); path.write_text('unchanged\n')
        (self.state / 'collector.lock').touch()
        self.original = (json.dumps({'rule':'MSP_CABINET_TOKEN_CHECKS_V1_20261130', 'manifest':{}})+'\n').encode()
        (self.state / 'installation.json').write_bytes(self.original)
        self.manifest = {'rule':installer.RULE,
                         'files':{name:{'before':installer.digest(self.before[name]), 'after':installer.digest((self.source/name).read_bytes())} for name in installer.FILES},
                         'unchanged':{p:installer.digest((self.root/p).read_bytes()) for p in installer.UNCHANGED},
                         'installation_before':installer.digest(self.original)}
        (self.source / 'manifest.json').write_text(json.dumps(self.manifest))
        self.history = []
        for rel in ('var/lib/msp-cabinet-token-checks/private', 'var/lib/msp-cabinet-token-checks/public',
                    'home/hermes/.local/share/msp/cabinet-token-checks'):
            directory=self.root/rel;directory.mkdir(parents=True,exist_ok=True)
            path=directory/'2026-12-04.json';path.write_text('{"status":"SENT","message_id":1234}')
            self.history.append((path,path.read_bytes()))
    def tearDown(self): self.temp.cleanup()
    def apply(self): return installer.apply(self.root,self.source,uid=os.getuid())
    def unchanged(self):
        for name in installer.FILES:self.assertEqual((self.live/name).read_bytes(), self.before[name])
        self.assertEqual((self.state/'installation.json').read_bytes(),self.original)
        for path,data in self.history:self.assertEqual(path.read_bytes(),data)
    def test_complete_real_filesystem_transaction_and_idempotence(self):
        result=self.apply()
        self.assertEqual(result['status'],'INSTALLED_AWAITING_CALENDAR_CHECK')
        self.assertEqual(result['provider_calls'],0);self.assertEqual(result['telegram_sends'],0)
        for name in installer.FILES:self.assertEqual((self.live/name).read_bytes(),(self.source/name).read_bytes())
        for path,data in self.history:self.assertEqual(path.read_bytes(),data)
        receipt=(self.state/'recovery-20261204.json').read_bytes()
        self.assertEqual(self.apply(),result)
        self.assertEqual((self.state/'recovery-20261204.json').read_bytes(),receipt)
    def test_drift_blocks_before_any_write(self):
        (self.source/'runtime.py').write_text('tampered=True\n')
        with self.assertRaises(ValueError):self.apply()
        self.unchanged()
    def test_world_writable_payload_is_refused(self):
        (self.source/'runtime.py').chmod(0o666)
        with self.assertRaises(ValueError):self.apply()
        self.unchanged()
    def test_symlink_target_is_refused(self):
        target=self.live/'runtime.py';target.unlink();target.symlink_to(self.source/'runtime.py')
        with self.assertRaises(ValueError):self.apply()
        self.assertTrue(target.is_symlink())
    def test_busy_collector_is_not_interrupted(self):
        with (self.state/'collector.lock').open('r+') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):self.apply()
        self.unchanged()
    def test_write_failure_rolls_back_both_code_files_and_receipt(self):
        original=installer.atomic; failed=False
        def fail(path,data,mode=0o644):
            nonlocal failed
            if path==self.live/'runtime.py' and not failed:
                failed=True;raise OSError('fixture write failure')
            return original(path,data,mode)
        with patch.object(installer,'atomic',side_effect=fail):
            with self.assertRaises(OSError):self.apply()
        self.unchanged()
        self.assertFalse((self.state/'recovery-20261204.json').exists())
    def test_failure_after_receipt_replace_cannot_leave_false_success(self):
        original=installer.atomic;failed=False
        def fail(path,data,mode=0o644):
            nonlocal failed
            result=original(path,data,mode)
            if path==self.state/'recovery-20261204.json' and not failed:
                failed=True;raise OSError('fixture directory fsync failure')
            return result
        with patch.object(installer,'atomic',side_effect=fail):
            with self.assertRaises(OSError):self.apply()
        self.unchanged()
        self.assertFalse((self.state/'recovery-20261204.json').exists())


if __name__=='__main__':unittest.main()

import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile
import unittest
from unittest.mock import patch
from test_protected_reader import load,ROOT

class Bootstrap(unittest.TestCase):
    def package(self,extra=None,tamper=False,link=False):
        names={'protected_reader.py','protected_client.py','diagnostics.py','protected_install.py','msp-wb-advertising-reader.service','msp-wb-advertising-reader.socket','seed.json'}
        files={name:b'# SYNTHETIC_OFFLINE' for name in names}
        manifest=json.dumps({'files':{name:hashlib.sha256(raw).hexdigest() for name,raw in files.items()}}).encode()
        if tamper:files['protected_reader.py']=b'# TAMPERED'
        files['manifest.json']=manifest
        out=io.BytesIO()
        with tarfile.open(fileobj=out,mode='w',format=tarfile.USTAR_FORMAT) as tar:
            for name,raw in sorted(files.items()):
                item=tarfile.TarInfo(name);item.size=len(raw);tar.addfile(item,io.BytesIO(raw))
            if extra:
                item=tarfile.TarInfo(extra)
                if link:item.type=tarfile.SYMTYPE;item.linkname='/etc/shadow'
                tar.addfile(item)
        raw=out.getvalue();return raw,hashlib.sha256(raw).hexdigest(),hashlib.sha256(manifest).hexdigest()
    def test_exact_manifest_before_any_application_import(self):
        m=load('protected_bootstrap');self.assertIsNotNone(m,'Pinned root bootstrap missing')
        raw,a,b=self.package();self.assertEqual(set(m.validate_archive(raw,a,b)),m.NAMES)
        for a1,b1 in (('0'*64,b),(a,'0'*64)):
            with self.assertRaises(ValueError):m.validate_archive(raw,a1,b1)
        raw,a,b=self.package(tamper=True)
        with self.assertRaises(ValueError):m.validate_archive(raw,a,b)
    def test_duplicates_links_extra_and_path_traversal_are_denied(self):
        m=load('protected_bootstrap');self.assertIsNotNone(m)
        for name,link in (('../escape',False),('/etc/escape',False),('protected_reader.py',False),('unexpected.py',False),('unexpected.py',True)):
            raw,a,b=self.package(extra=name,link=link)
            with self.subTest(name=name),self.assertRaises(ValueError):m.validate_archive(raw,a,b)
    def test_nonroot_cannot_read_or_stage(self):
        m=load('protected_bootstrap');self.assertIsNotNone(m)
        with patch.object(m.os,'geteuid',return_value=1001),patch.object(m.os,'open') as op,patch.object(m.tempfile,'mkdtemp') as temp:
            with self.assertRaises(PermissionError):m.launch('/not-read','0'*64,'0'*64)
            op.assert_not_called();temp.assert_not_called()

if __name__=='__main__':unittest.main()

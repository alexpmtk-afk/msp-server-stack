import hashlib
import importlib.util
import io
import os
from pathlib import Path
import shlex
import tarfile
import tempfile
import unittest
from unittest.mock import patch

BASE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('token_recovery_build',BASE/'build.py')
assert spec and spec.loader
builder=importlib.util.module_from_spec(spec);spec.loader.exec_module(builder)


class Package(unittest.TestCase):
    def test_build_is_reproducible_and_all_files_are_verified(self):
        data=builder.archive_bytes()
        self.assertEqual(data,builder.archive_bytes())
        files=builder.verify_archive(data,hashlib.sha256(data).hexdigest())
        self.assertEqual(set(files),set(builder.NAMES))
    def test_hash_mismatch_is_refused(self):
        with self.assertRaises(ValueError):builder.verify_archive(builder.archive_bytes(),'0'*64)
    def test_unsafe_archive_members_are_refused_even_with_matching_hash(self):
        output=io.BytesIO()
        with tarfile.open(fileobj=output,mode='w') as archive:
            info=tarfile.TarInfo('../install.py');info.size=1
            archive.addfile(info,io.BytesIO(b'x'))
        payload=output.getvalue()
        with self.assertRaises(ValueError):builder.verify_archive(payload,hashlib.sha256(payload).hexdigest())
    def test_single_line_bootstrap_uses_pinned_bytes_not_replaced_source(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as tmp:
            root=Path(tmp);source=root/'payload.tar';stage=root/'snapshot';stage.mkdir(mode=0o700)
            payload=builder.archive_bytes();source.write_bytes(payload)
            command=builder.root_command(source,hashlib.sha256(payload).hexdigest())
            self.assertNotIn('\n',command)
            def freeze(**kwargs): source.write_bytes(b'changed after snapshot');return str(stage)
            old_mask=os.umask(0o077)
            try:
                with patch('tempfile.mkdtemp',side_effect=freeze),patch('subprocess.run') as run:
                    exec(shlex.split(command)[-1],{})
                    run.assert_called_once()
                    self.assertEqual(run.call_args.args[0],['/usr/bin/python3','-I','-B',str(stage/'install.py')])
                self.assertEqual((stage/'verified-payload.tar').read_bytes(),payload)
                for name,data in builder.verify_archive(payload,hashlib.sha256(payload).hexdigest()).items():
                    self.assertEqual((stage/name).read_bytes(),data)
            finally:os.umask(old_mask)
    def test_bootstrap_refuses_tampering_before_extract_or_execute(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as tmp:
            source=Path(tmp)/'payload.tar';source.write_bytes(b'tampered')
            code=shlex.split(builder.root_command(source,'0'*64))[-1]
            old_mask=os.umask(0o077)
            try:
                with patch('tempfile.mkdtemp') as freeze,patch('subprocess.run') as run:
                    with self.assertRaises(AssertionError):exec(code,{})
                    freeze.assert_not_called();run.assert_not_called()
            finally:os.umask(old_mask)


if __name__=='__main__':unittest.main()

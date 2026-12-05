"""Inert pinned-archive verifier; embedded in the administrator launcher."""
import hashlib
import io
import json
import os
import stat
import tarfile
import tempfile

NAMES={'protected_reader.py','protected_client.py','diagnostics.py','protected_install.py','msp-wb-advertising-reader.service','msp-wb-advertising-reader.socket','seed.json','manifest.json'}
MAX_BYTES=262144

def validate_archive(raw,archive_digest,manifest_digest):
    if len(raw)>MAX_BYTES or hashlib.sha256(raw).hexdigest()!=archive_digest:raise ValueError('Archive pin mismatch')
    files={}
    with tarfile.open(fileobj=io.BytesIO(raw),mode='r:') as tar:
        for item in tar:
            if item.name not in NAMES or item.name in files or not item.isfile() or not 0<=item.size<=65536:raise ValueError('Unsafe archive member')
            value=tar.extractfile(item).read(65537)
            if len(value)!=item.size:raise ValueError('Archive size mismatch')
            files[item.name]=value
    if set(files)!=NAMES:raise ValueError('Incomplete payload')
    if hashlib.sha256(files['manifest.json']).hexdigest()!=manifest_digest:raise ValueError('Manifest pin mismatch')
    manifest=json.loads(files['manifest.json'])
    if not isinstance(manifest,dict) or set(manifest)!={'files'} or set(manifest['files'])!=NAMES-{'manifest.json'}:raise ValueError('Manifest scope mismatch')
    for name,digest in manifest['files'].items():
        if hashlib.sha256(files[name]).hexdigest()!=digest:raise ValueError('Program pin mismatch')
    return files

def write_snapshot_file(path,data,mode):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode)
    try:
        os.fchmod(fd,mode)
        with os.fdopen(fd,'wb',closefd=False) as out:out.write(data);out.flush()
        os.fsync(fd)
    finally:os.close(fd)

def launch(source,archive_digest,manifest_digest):
    if os.geteuid()!=0:raise PermissionError('Administrator required')
    os.umask(0o077)
    fd=os.open(source,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size>MAX_BYTES:raise ValueError('Invalid input archive')
        with os.fdopen(fd,'rb',closefd=False) as stream:raw=stream.read(MAX_BYTES+1)
    finally:os.close(fd)
    files=validate_archive(raw,archive_digest,manifest_digest)
    stage=tempfile.mkdtemp(prefix='msp-advertising-reader-payload-',dir='/var/lib')
    write_snapshot_file(os.path.join(stage,'payload.tar'),raw,0o600)
    for name,data in files.items():write_snapshot_file(os.path.join(stage,name),data,0o644)
    for path in (stage,'/var/lib'):
        directory=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:os.fsync(directory)
        finally:os.close(directory)
    os.execv('/usr/bin/python3',['/usr/bin/python3','-I','-B',os.path.join(stage,'protected_install.py')])

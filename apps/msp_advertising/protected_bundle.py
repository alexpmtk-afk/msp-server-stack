"""Build an inert reproducible root package as an unprivileged user; never run it."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import tarfile

NAMES={'protected_reader.py','protected_client.py','diagnostics.py','protected_install.py','msp-wb-advertising-reader.service','msp-wb-advertising-reader.socket'}

def sha(raw):return hashlib.sha256(raw).hexdigest()

def build(source,seed,out):
    fields={'enabled','path','sha256','metadata_sha256','sdk_sha256','scope'}
    if not isinstance(seed,dict) or set(seed)!=fields or seed['enabled'] is not True:raise ValueError('Exact nonsecret accepted-read seed required')
    if set(seed['scope'])!={'op','day','cabinet','campaign_id','start','end'}:raise ValueError('Exact seed scope required')
    for key in ('sha256','metadata_sha256','sdk_sha256'):
        value=seed[key]
        if not isinstance(value,str) or len(value)!=64 or any(c not in '0123456789abcdef' for c in value):raise ValueError('SHA256 required')
    files={name:(source/name).read_bytes() for name in sorted(NAMES)}
    if sha(files['diagnostics.py'])!=seed['sdk_sha256']:raise ValueError('Accepted SDK drift')
    files['seed.json']=json.dumps(seed,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    manifest=json.dumps({'files':{name:sha(raw) for name,raw in sorted(files.items())}},sort_keys=True,separators=(',',':')).encode()
    files['manifest.json']=manifest
    buf=io.BytesIO()
    with tarfile.open(fileobj=buf,mode='w',format=tarfile.USTAR_FORMAT) as tar:
        for name,raw in sorted(files.items()):
            info=tarfile.TarInfo(name);info.size=len(raw);info.mode=0o644;info.uid=0;info.gid=0;info.mtime=0
            tar.addfile(info,io.BytesIO(raw))
    raw=buf.getvalue()
    if len(raw)>262144:raise ValueError('Payload limit')
    out.mkdir(mode=0o700)
    archive=out.absolute()/'payload.tar'
    def write(path,data):
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        try:
            with os.fdopen(fd,'wb',closefd=False) as stream:stream.write(data);stream.flush()
            os.fsync(fd)
        finally:os.close(fd)
    write(archive,raw);write(out/'manifest.json',manifest)
    program=(source/'protected_bootstrap.py').read_text()+'\nlaunch('+repr(str(archive))+','+repr(sha(raw))+','+repr(sha(manifest))+')\n'
    inline='exec(bytes.fromhex('+repr(program.encode().hex())+').decode())'
    command='/usr/bin/python3 -I -B -c '+shlex.quote(inline)
    if len(command.splitlines())!=1 or len(command.encode())>=16384:raise ValueError('Bounded one-line command required')
    write(out/'install-command.txt',command.encode())
    receipt=dict(archive_sha256=sha(raw),manifest_sha256=sha(manifest),command_sha256=sha(command.encode()),bootstrap_sha256=sha((source/'protected_bootstrap.py').read_bytes()),files={name:sha(value) for name,value in files.items()},installed=False,provider_calls=0)
    write(out/'package.json',json.dumps(receipt,sort_keys=True,indent=2).encode())
    fd=os.open(out,os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(fd)
    finally:os.close(fd)
    return receipt

def main():
    if os.geteuid()==0:raise PermissionError('Build unprivileged; root executes only a verified snapshot')
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--seed',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
    args=p.parse_args();result=build(Path(__file__).parent,json.loads(args.seed.read_text()),args.out)
    print(json.dumps({key:result[key] for key in ('archive_sha256','manifest_sha256','command_sha256','installed','provider_calls')}))

if __name__=='__main__':main()

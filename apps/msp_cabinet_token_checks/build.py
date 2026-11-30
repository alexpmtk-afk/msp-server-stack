"""Build a reproducible secret-free offline package and one-line root bootstrap."""
import hashlib
import io
import json
from pathlib import Path
import shlex
import tarfile

HERE=Path(__file__).resolve().parent
REPO=HERE.parents[1]
FILES=('install.py','runtime.py','token_checks.py','identity_probe.py','native_user_upgrade.py','test_checks.py','transport.json','service','timer','observer.json')

def sha(data):return hashlib.sha256(data).hexdigest()

def archive(files):
    output=io.BytesIO()
    with tarfile.open(fileobj=output,mode='w',format=tarfile.USTAR_FORMAT) as tar:
        for name,raw in sorted(files.items()):
            info=tarfile.TarInfo(name);info.size=len(raw);info.mode=0o644
            info.uid=info.gid=0;info.uname=info.gname='root';info.mtime=0
            tar.addfile(info,io.BytesIO(raw))
    return output.getvalue()

def main():
    files={name:(HERE/name).read_bytes() for name in FILES}
    for suffix in ('service','timer'):
        assert files[suffix]==(REPO/'systemd/system'/('msp-cabinet-token-checks.'+suffix)).read_bytes()
    manifest=(json.dumps({name:sha(raw) for name,raw in sorted(files.items())},sort_keys=True,indent=2)+'\n').encode()
    files['MANIFEST.json']=manifest
    raw=archive(files);assert raw==archive(files)
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        members=tar.getmembers()
        assert {m.name for m in members}==set(files) and len(members)==len(files)
        for m in members:
            assert m.isfile() and '/' not in m.name and '..' not in m.name and not m.issym() and not m.islnk()
            handle=tar.extractfile(m);assert handle is not None
            assert handle.read()==files[m.name]
    out=REPO/'packages/cabinet-token-checks-20261130-v3';out.mkdir(parents=True,exist_ok=True)
    path=out/'payload.tar';path.write_bytes(raw)
    (out/'MANIFEST.json').write_bytes(manifest)
    script=('set -euo pipefail; umask 022; d=$(mktemp -d /var/lib/msp-token-stage.XXXXXX); '
            'chmod 755 "$d"; install -o root -g root -m 600 '+shlex.quote(str(path))+' "$d/payload.tar"; '
            'cd "$d"; printf "'+sha(raw)+'  payload.tar\\n" | sha256sum -c -; '
            'tar --no-same-owner --no-same-permissions -xf payload.tar; '
            'printf "'+sha(manifest)+'  MANIFEST.json\\n" | sha256sum -c -; '
            'sync -f "$d"; /usr/bin/python3 -I -B "$d/install.py"')
    command='sudo /bin/bash -c '+shlex.quote(script)
    assert '\n' not in command and len(shlex.split(command))==4
    (out/'ROOT_COMMAND.txt').write_text(command+'\n')
    result={'status':'PREPARED_ROOT_REQUIRED','files':len(files),'archive_sha256':sha(raw),'manifest_sha256':sha(manifest),
            'reproducible':True,'safe_regular_members':True,'installed':False,'live_token_checks_performed':False,
            'command_file':str(out/'ROOT_COMMAND.txt')}
    (out/'package.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result))

if __name__=='__main__':main()

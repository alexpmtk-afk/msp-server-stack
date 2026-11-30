"""Reproducible narrow repair package; never a second installation."""
import hashlib
import io
import json
from pathlib import Path
import shlex
import sys
import tarfile
sys.path.insert(0,str(Path(__file__).resolve().parent))
from build import archive

HERE=Path(__file__).resolve().parent

def main():
    candidate=(HERE/'service').read_bytes()
    text=candidate.decode()
    lines=[line for line in text.splitlines() if not line.startswith(('ExecStart=','ExecStartPost=','ExecStartPre='))]
    lines += ['ExecStart=!/usr/bin/python3 -I -B /usr/local/lib/msp-cabinet-token-checks/identity_probe.py root',
              'ExecStartPost=/usr/bin/python3 -I -B /usr/local/lib/msp-cabinet-token-checks/identity_probe.py user',
              'PrivateNetwork=true','RemainAfterExit=yes']
    probe=('\n'.join(lines)+'\n').encode()
    files={'native_user_upgrade.py':(HERE/'native_user_upgrade.py').read_bytes(),
           'identity_probe.py':(HERE/'identity_probe.py').read_bytes(),'candidate.service':candidate,'identity.service':probe}
    sha=lambda raw:hashlib.sha256(raw).hexdigest()
    manifest=(json.dumps({n:sha(v) for n,v in sorted(files.items())},sort_keys=True,indent=2)+'\n').encode()
    files['MANIFEST.json']=manifest
    payload=archive(files);assert payload==archive(files)
    with tarfile.open(fileobj=io.BytesIO(payload)) as tar:
        members=tar.getmembers();assert len(members)==len(files) and {m.name for m in members}==set(files)
        for m in members:
            assert m.isfile() and '/' not in m.name and '..' not in m.name
            f=tar.extractfile(m);assert f is not None and f.read()==files[m.name]
    out=HERE.parents[1]/'packages/cabinet-token-native-user-20261130';out.mkdir(parents=True,exist_ok=True)
    path=out/'payload.tar';path.write_bytes(payload);(out/'MANIFEST.json').write_bytes(manifest)
    script=('set -euo pipefail; umask 022; d=$(mktemp -d /var/lib/msp-token-native.XXXXXX); chmod 755 "$d"; '
            'install -o root -g root -m 600 '+shlex.quote(str(path))+' "$d/payload.tar"; cd "$d"; '
            'printf "'+sha(payload)+'  payload.tar\\n" | sha256sum -c -; '
            'tar --no-same-owner --no-same-permissions -xf payload.tar; '
            'printf "'+sha(manifest)+'  MANIFEST.json\\n" | sha256sum -c -; sync -f "$d"; '
            '/usr/bin/python3 -I -B "$d/native_user_upgrade.py"')
    command='sudo /bin/bash -c '+shlex.quote(script);assert '\n' not in command
    (out/'ROOT_COMMAND.txt').write_text(command+'\n')
    metadata={'kind':'repair_existing_only','status':'PREPARED_NOT_APPLIED','archive_sha256':sha(payload),
              'manifest_sha256':sha(manifest),'reproducible':True,'safe_regular_members':True,
              'runtime_identity_probe_before_commit':True,'cached_only_acceptance':True,
              'new_marketplace_requests':0,'new_telegram_messages':0,'secrets_copied':False,
              'root_sandbox_acceptance_observed':False}
    (out/'package.json').write_text(json.dumps(metadata,indent=2)+'\n')
    print(json.dumps(metadata))

if __name__=='__main__':main()

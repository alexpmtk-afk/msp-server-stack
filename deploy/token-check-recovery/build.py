"""Build a reproducible data-only archive and a hash-pinned root snapshot command."""
import argparse
import hashlib
import io
from pathlib import Path
import shlex
import tarfile

BASE = Path(__file__).resolve().parent
NAMES = ('install.py', 'manifest.json', 'runtime.py', 'token_checks.py')


def archive_bytes():
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w', format=tarfile.USTAR_FORMAT) as archive:
        for name in NAMES:
            path = BASE / ('candidate/' + name if name in ('runtime.py','token_checks.py') else name)
            data = path.read_bytes()
            info = tarfile.TarInfo(name); info.size = len(data); info.mode = 0o600; info.mtime = 0
            info.uid = info.gid = 0; info.uname = info.gname = ''
            archive.addfile(info, io.BytesIO(data))
    return out.getvalue()


def verify_archive(data, sha):
    if len(data) > 262144 or hashlib.sha256(data).hexdigest() != sha: raise ValueError('Archive checksum')
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as archive:
        members=archive.getmembers()
        if len(members)!=len(NAMES) or {m.name for m in members}!=set(NAMES):raise ValueError('Unexpected archive members')
        if any(not m.isfile() or not 0<m.size<=131072 for m in members):raise ValueError('Unsafe archive member')
        result={}
        for member in members:
            stream=archive.extractfile(member)
            if stream is None:raise ValueError('Missing regular-file contents')
            result[member.name]=stream.read()
    for name in ('install.py','runtime.py','token_checks.py'):compile(result[name],name,'exec')
    return result


def root_command(path, sha):
    # One physical line, no user-owned Python execution under root. Root reads
    # bounded archive bytes once, freezes them, pins their SHA and extracts a
    # strict flat regular-file allowlist before executing the verified installer.
    code = ('import os,stat,hashlib,io,tarfile,tempfile,subprocess;from pathlib import Path;'
            'os.umask(0o077);'
            f'fd=os.open({str(path)!r},os.O_RDONLY|os.O_NOFOLLOW);'
            'f=os.fdopen(fd,"rb");s=os.fstat(f.fileno());'
            'assert stat.S_ISREG(s.st_mode) and s.st_size<=262144,"Archive shape";'
            'b=f.read(262145);f.close();'
            f'assert len(b)<=262144 and hashlib.sha256(b).hexdigest()=={sha!r},"Archive SHA mismatch";'
            'd=Path(tempfile.mkdtemp(prefix="msp-token-recovery-20261204-",dir="/var/lib"));'
            '(d/"verified-payload.tar").write_bytes(b);'
            't=tarfile.open(fileobj=io.BytesIO(b),mode="r:");m=t.getmembers();'
            f'assert len(m)=={len(NAMES)} and {{x.name for x in m}}==set({NAMES!r}),"Archive members";'
            'assert all(x.isfile() and 0<x.size<=131072 for x in m),"Archive member shape";'
            '[(d/x.name).write_bytes(t.extractfile(x).read()) for x in m];t.close();'
            'subprocess.run(["/usr/bin/python3","-I","-B",str(d/"install.py")],check=True,cwd=str(d),'
            'env={"PATH":"/usr/bin:/bin","HOME":"/root","LANG":"C.UTF-8","TMPDIR":str(d)})')
    return 'sudo /usr/bin/python3 -I -c ' + shlex.quote(code)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,default=BASE/'package');args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    payload=archive_bytes();sha=hashlib.sha256(payload).hexdigest();verify_archive(payload,sha)
    path=(args.output/'token-check-recovery-20261204.tar').absolute();path.write_bytes(payload)
    command=root_command(path,sha)
    assert '\n' not in command and '\r' not in command
    (args.output/'ROOT_COMMAND.txt').write_text(command+'\n')
    (args.output/'SHA256.txt').write_text(sha+'  '+path.name+'\n')
    print('Archive: '+str(path));print('SHA256: '+sha);print('Administrator command: '+str(args.output/'ROOT_COMMAND.txt'))


if __name__=='__main__':main()

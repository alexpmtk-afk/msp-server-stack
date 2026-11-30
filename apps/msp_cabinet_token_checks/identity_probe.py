"""Check the native systemd identity before any token or Telegram operation."""
import argparse
import json
import os
from pathlib import Path
import sys
from datetime import datetime, timezone
sys.path.insert(0,str(Path(__file__).resolve().parent))
from runtime import atomic, STATE, USER_STATE, CREDENTIALS

def evidence(role):
    expected={'root':0,'user':1001}
    if role not in expected or os.geteuid()!=expected[role]:raise PermissionError('Native identity mismatch')
    if role=='user' and os.getegid()!=1001:raise PermissionError('Native group mismatch')
    values=dict(line.split(':',1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
    nnp=int(values['NoNewPrivs'].strip())
    if nnp!=1:raise PermissionError('NoNewPrivileges required')
    readable=os.access(CREDENTIALS,os.R_OK)
    if readable!=(role=='root'):raise PermissionError('Credential access boundary mismatch')
    return dict(role=role,euid=os.geteuid(),egid=os.getegid(),pid=os.getpid(),no_new_privileges=nnp,
                credential_readable=readable,invocation_id=os.environ.get('INVOCATION_ID'),
                checked_at=datetime.now(timezone.utc).isoformat(),provider_calls=0,telegram_calls=0)

def main():
    p=argparse.ArgumentParser();p.add_argument('role',choices=('root','user'));args=p.parse_args()
    result=evidence(args.role)
    path=(STATE if args.role=='root' else USER_STATE)/('native-identity-'+args.role+'.json')
    atomic(path,result,0o644 if args.role=='root' else 0o600)

if __name__=='__main__':
    try:main()
    except Exception as exc:
        reasons={'Native identity mismatch':'UID_MISMATCH','Native group mismatch':'GID_MISMATCH',
                 'NoNewPrivileges required':'NNP_DISABLED','Credential access boundary mismatch':'CREDENTIAL_BOUNDARY'}
        print(json.dumps({'status':'IDENTITY_CHECK_FAILED','error_type':type(exc).__name__,
                          'reason':reasons.get(str(exc),'PROBE_ERROR'),'euid':os.geteuid(),'egid':os.getegid()}));sys.exit(1)

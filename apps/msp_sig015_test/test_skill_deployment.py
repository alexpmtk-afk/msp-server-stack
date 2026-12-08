"""Exercise the real skill installer against an isolated destination only."""
import getpass,hashlib,json,os,subprocess,tempfile,unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
SKILL=ROOT/'apps/hermes/msp_signals_skill'


class SkillDeploymentTests(unittest.TestCase):
    def test_fresh_install_preserves_sig015_rules_scripts_and_duplicate_guard(self):
        if getpass.getuser()!='hermes':self.skipTest('installer deliberately requires hermes')
        script=(ROOT/'scripts/deploy/install-msp-signals-skill.sh').read_text()
        with tempfile.TemporaryDirectory(prefix='sig015-skill-',dir=os.environ.get('TMPDIR')) as directory:
            # Keep all real validation/copy logic; isolate only source/destination constants.
            script=script.replace('BASE=/home/hermes/.hermes/skills/productivity','BASE='+directory)
            script=script.replace("[[ \"$ROOT\" == '/opt/mcp/projects/msp-server-stack' ]]",'[[ "$ROOT" == '+repr(str(ROOT))+' ]]')
            def run(*args):return subprocess.run(['bash','-s','--',*args,str(ROOT)],input=script,text=True,capture_output=True,timeout=60)
            result=run();self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            target=Path(directory)/'msp-signals'
            for name in ('sig015-daily-result-reuse.md','sig015-shared-fbs-balance.md','sig015-zero-stock-cards.md','sig015-persistent-read-transport.md','sig015-read-throughput.md','sig015-initial-read-reuse.md','sig015-company-read-reuse.md'):
                self.assertEqual((SKILL/'references'/name).read_bytes(),(target/'references'/name).read_bytes())
            self.assertEqual((SKILL/'scripts/check_sig015_release.py').read_bytes(),(target/'scripts/check_sig015_release.py').read_bytes())
            manifest=json.loads((target/'references/deployment.json').read_text())
            for name in ('references/sig015-daily-result-reuse.md','references/sig015-shared-fbs-balance.md','scripts/check_sig015_release.py','references/sig015-persistent-read-transport.md','references/sig015-read-throughput.md','references/sig015-initial-read-reuse.md','references/sig015-company-read-reuse.md'):
                self.assertEqual(manifest['file_sha256'][name],hashlib.sha256((target/name).read_bytes()).hexdigest())
            before={str(f.relative_to(target)):f.read_bytes() for f in target.rglob('*') if f.is_file()}
            duplicate=run();self.assertNotEqual(duplicate.returncode,0)
            self.assertIn('existing msp-signals',duplicate.stdout+duplicate.stderr)
            self.assertEqual(run('--check').returncode,0)
            after={str(f.relative_to(target)):f.read_bytes() for f in target.rglob('*') if f.is_file()}
            self.assertEqual(before,after)


if __name__=='__main__':unittest.main()

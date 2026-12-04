"""Repository test entry: isolate dynamically imported deployment modules."""
from pathlib import Path
import subprocess
import sys
import unittest


class TokenRecoveryDeploymentTests(unittest.TestCase):
    def test_isolated_recovery_package(self):
        root=Path(__file__).resolve().parents[1]
        result=subprocess.run([sys.executable,'-m','unittest','discover','-s',str(root/'deploy/token-check-recovery'),'-p','test_*.py','-v'],cwd=root,text=True,capture_output=True,timeout=60)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertIn('Ran 24 tests',result.stderr)


if __name__=='__main__':unittest.main()

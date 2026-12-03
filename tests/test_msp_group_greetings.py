"""Include the pure greeting renderer suite in the repository's normal tests."""
from pathlib import Path
import subprocess
import sys
import unittest


class GroupGreetingContract(unittest.TestCase):
    def test_scoped_renderer_regressions(self):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            [sys.executable, '-m', 'unittest', 'discover', '-s',
             str(root / 'deploy' / 'group-greetings'), '-p', 'test_templates.py', '-v'],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Ran 9 tests', result.stderr)


if __name__ == '__main__':
    unittest.main()

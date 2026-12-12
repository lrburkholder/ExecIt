"""The release-gating runner must never report skipped contract tests as success."""

import os
from pathlib import Path
import subprocess
import sys
import unittest


class ContractRunnerTests(unittest.TestCase):
    def test_rejects_missing_bridge(self):
        env = os.environ.copy()
        env.pop("EXECIT_TEST_ADAPTER", None)
        script = Path(__file__).with_name("run_contract.py")
        completed = subprocess.run([sys.executable, "-B", str(script)], env=env,
                                   capture_output=True, text=True, timeout=10)
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("EXECIT_TEST_ADAPTER", completed.stderr)

    def test_rejects_unimportable_bridge(self):
        env = os.environ.copy()
        env["EXECIT_TEST_ADAPTER"] = "nonexistent_execit_test_bridge"
        script = Path(__file__).with_name("run_contract.py")
        completed = subprocess.run([sys.executable, "-B", str(script)], env=env,
                                   capture_output=True, text=True, timeout=10)
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("nonexistent_execit_test_bridge", completed.stderr)


if __name__ == "__main__":
    unittest.main()

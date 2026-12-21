"""Run all Qwen counter tests without allowing skips."""
from pathlib import Path
import sys
import unittest
from support.suite_gate import qualification_tests_present, test_identifiers

sys.path.append(str(Path(__file__).resolve().parent.parent))

suite = unittest.defaultTestLoader.discover('tests', pattern='test_qwen35_counter.py')
if not qualification_tests_present(test_identifiers(suite)):
    raise SystemExit('Required Qwen qualification tests were not discovered')
result = unittest.TextTestRunner(verbosity=2).run(suite)
if not result.testsRun or result.skipped or not result.wasSuccessful():
    raise SystemExit(1)

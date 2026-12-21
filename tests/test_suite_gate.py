import unittest
from types import SimpleNamespace

from support.suite_gate import OPTIONAL_QUALIFICATION_SKIPS, qualification_tests_present, suite_succeeded


class SuiteGateTests(unittest.TestCase):
    def result(self, *, skipped=(), count=1, successful=True):
        return SimpleNamespace(testsRun=count, skipped=list(skipped), wasSuccessful=lambda: successful)

    def test_only_named_qualification_skip_with_expected_reason_is_allowed(self):
        test_id, reason = next(iter(OPTIONAL_QUALIFICATION_SKIPS.items()))
        test = SimpleNamespace(id=lambda: test_id)
        self.assertTrue(suite_succeeded(self.result(skipped=[(test, reason)])))
        self.assertFalse(suite_succeeded(self.result(skipped=[(test, 'unexpected reason')])))
        other = SimpleNamespace(id=lambda: 'test_core.CoreTests.test_required')
        self.assertFalse(suite_succeeded(self.result(skipped=[(other, reason)])))
        self.assertFalse(suite_succeeded(self.result(skipped=[(other, None)])))

    def test_failures_and_empty_suites_are_never_accepted(self):
        self.assertFalse(suite_succeeded(self.result(count=0)))
        self.assertFalse(suite_succeeded(self.result(successful=False)))

    def test_qualification_gate_requires_every_allowed_test_to_be_discovered(self):
        identifiers = set(OPTIONAL_QUALIFICATION_SKIPS)
        self.assertTrue(qualification_tests_present(identifiers))
        identifiers.pop()
        self.assertFalse(qualification_tests_present(identifiers))


if __name__ == '__main__':
    unittest.main()

"""Run the direct-inference contract as a gate, with no silent skips."""

import os
import sys
import unittest


def main():
    if not os.environ.get("EXECIT_TEST_ADAPTER"):
        print("Set EXECIT_TEST_ADAPTER to an importable implementation bridge.", file=sys.stderr)
        return 2
    suite = unittest.defaultTestLoader.loadTestsFromName("test_direct_contract")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.skipped:
        print("Contract gate cannot pass with skipped tests.", file=sys.stderr)
    return 0 if result.wasSuccessful() and result.testsRun > 0 and not result.skipped else 1


if __name__ == "__main__":
    sys.exit(main())

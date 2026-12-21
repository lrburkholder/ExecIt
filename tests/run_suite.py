"""Run the release suite with only the explicit local-qualification skips."""
from pathlib import Path
import sys
import unittest

from support.suite_gate import qualification_tests_present, suite_succeeded, test_identifiers

# Keep the installed wheel ahead of the source tree while making the
# qualification probes in the extracted source distribution importable.
sys.path.append(str(Path(__file__).resolve().parent.parent))
if '--require-installed' in sys.argv:
    import execit
    if not Path(execit.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()):
        raise SystemExit('Release tests must import ExecIt from the installed environment')

suite = unittest.defaultTestLoader.discover('tests')
if not qualification_tests_present(test_identifiers(suite)):
    raise SystemExit('Required Qwen qualification tests were not discovered')
result = unittest.TextTestRunner(verbosity=2).run(suite)
if not suite_succeeded(result):
    raise SystemExit(1)

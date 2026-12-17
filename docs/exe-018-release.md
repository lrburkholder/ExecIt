# EXE-018 first release checklist

**Publication is blocked by Battalion parity.** As of 2026-12-17,
`0.1.0.dev0` is a local development build. The first public version and
registration of `execit` on PyPI are still pending.

| Gate | Evidence |
| --- | --- |
| [EXE-014](https://github.com/lrburkholder/ExecIt/issues/14) | Closed. [Installed direct inference and synthetic qualification](exe-014-implementation-status.md) cover the shared Chat Completions adapter. |
| [EXE-016](https://github.com/lrburkholder/ExecIt/issues/16) | Open. [Battalion PR #431](https://github.com/lrburkholder/battalion/pull/431) reports integration and regression results with `0.1.0.dev0`. Confirm parity against the accepted Battalion revision before publishing. |
| [EXE-017](https://github.com/lrburkholder/ExecIt/issues/17) | Closed. [Jobwright](exe-024-free-model-qualification.md#independent-consumer-proof) exercised an earlier development wheel from `4ac1443`. |

## Build and verify

Run these commands in PowerShell 7 from the repository root with uv and
CPython 3.14 available. Use a fresh output directory for each build. Stop
on any failure or skipped test. No provider keys or running model are needed.

```powershell
$check = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ([guid]::NewGuid()))
$out = Join-Path $check 'dist'
uv build --python 3.14 --out-dir $out
$wheel = Get-Item "$out/*.whl"
$source = Get-Item "$out/*.tar.gz"
Get-FileHash -Algorithm SHA256 -Path $wheel.FullName, $source.FullName

uv venv --python 3.14 "$check/venv"
$python = Join-Path $check 'venv/Scripts/python.exe'
uv pip install --python $python $wheel.FullName
uv pip check --python $python
& $python -I -m zipfile -l $wheel.FullName
& $python -I -m tarfile -e $source.FullName $check
```

Check that the wheel contains only `execit/` and its distribution metadata,
including the MIT license. Compare the Markdown description, project links,
Python range and four runtime pins with the checkout. The source archive
also includes the tests, bridge and Ollama probe needed for discovery.

```powershell
Push-Location (Join-Path $check $source.Name.Replace('.tar.gz', ''))
try {
    & $python -I -B -c "import execit, sys, pathlib, importlib.metadata as m; print(m.version('execit'), execit.__file__); assert pathlib.Path(execit.__file__).is_relative_to(sys.prefix)"
    $env:EXECIT_TEST_ADAPTER = 'support.execution_bridge'
    & $python -E -B tests/run_contract.py
    & $python -E -B -m unittest discover -s tests -v
} finally {
    Pop-Location
}
```

The contract runner imports the installed wheel from the virtual environment.
Discovery also checks the unpacked source tree. `-E` ignores `PYTHONPATH` so an
existing checkout cannot supply missing files.

## Development build evidence

Verification ran on 2026-12-17 using Windows 11 AMD64 build 26300,
CPython 3.14.6 and uv 0.12.1.

- **Built and inspected.** Built the wheel from the source archive using the
  offline uv cache. Verified the wheel's Python files, README and license
  against the checkout. Tests and qualification code stayed out of the wheel.
- **Installed.** A clean environment resolved 27 distributions including
  ExecIt. `uv pip check` passed. An isolated process outside the checkout
  imported `execit` from site-packages without Battalion.
- **Synthetic.** The contract gate passed 32 tests. Full discovery passed
  139 tests including those cases, with zero skips. The README's offline
  checks passed. The streaming example returned a configuration failure with
  zero attempts for a missing key and completed one mocked streaming request
  with a synthetic key.
- **Live and authenticated.** This build made no live provider calls. See
  [EXE-024](exe-024-free-model-qualification.md) for earlier local Ollama
  observations and the limits of hosted coverage. ACP remains outside this build.

## First publication

1. Review all three gates above against the intended release revision. Choose
   the release version, update `pyproject.toml` and the README status, and rerun
   the checks on that revision. Retain the commit, test results and both SHA-256
   hashes. Do not upload the development build.
2. At publication time, check the [PyPI project](https://pypi.org/project/execit/)
   and confirm publisher ownership if it exists. An absent listing does not
   reserve the name. Stop if the name belongs to someone else or is rejected.
3. With release authorization, upload only the verified wheel and source
   archive to PyPI. Confirm PyPI accepted `execit`, compare both published
   hashes and install the exact published version in another fresh environment.
   Repeat the dependency and import checks. Record the project URL, version,
   hashes and results in [EXE-018](https://github.com/lrburkholder/ExecIt/issues/18).

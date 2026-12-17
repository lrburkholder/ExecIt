# EXE-018 first release checklist

**The first release is prepared as `0.1.0`.** All three prerequisite issues
are closed. PyPI registration and publication are pending. The public project
lookup returned HTTP 404 on 2026-12-17. This does not reserve the name.

| Gate | Evidence |
| --- | --- |
| [EXE-014](https://github.com/lrburkholder/ExecIt/issues/14) | Closed. [Installed direct inference and synthetic qualification](exe-014-implementation-status.md) cover the shared Chat Completions adapter. |
| [EXE-016](https://github.com/lrburkholder/ExecIt/issues/16) | Closed. [Battalion PR #431](https://github.com/lrburkholder/battalion/pull/431) merged at [dd5d599](https://github.com/lrburkholder/battalion/blob/dd5d5994e4b2d146daccce039f345ab2c48a1cba/docs/exe-016-integration.md). ExecIt is opt-in per role. LiteLLM remains the default. |
| [EXE-017](https://github.com/lrburkholder/ExecIt/issues/17) | Closed. [Jobwright](exe-024-free-model-qualification.md#independent-consumer-proof) exercised an earlier development wheel from `4ac1443`. |

## Changes since the Battalion integration

Battalion tested `0.1.0.dev0`. Its [runtime version guard](https://github.com/lrburkholder/battalion/blob/dd5d5994e4b2d146daccce039f345ab2c48a1cba/battalion/llm/execit_client.py#L25)
and optional dependency still require that version. Adopting `0.1.0` requires
updating those pins and the corresponding tests. The broader Battalion
refactor is independent of this release.

The [Ollama change](exe-024-free-model-qualification.md#ollama-compatibility-matrix)
allows caller-selected names at the same fixed, keyless loopback endpoint.
Consumers that require an allowlist must apply it before dispatch.
An unknown name can now reach Ollama and fail after one attempt.

On 2026-12-17 the installed `0.1.0` wheel was exercised against a temporary
copy of the [Battalion integration branch](https://github.com/lrburkholder/battalion/tree/fb5d14e5db539a5318c2f1be8adde9145d815754).
After updating version checks and messages in the copy, 22 of 23 tests passed.
Only the expected preflight rejection of `ollama/other` failed. Replacing that
case with an invalid endpoint and adding ordinary and streamed successes for
`other`, `team/custom-model:v2` and `o1-mini:local` gave 29 passing synthetic
tests. The merged Battalion code still needs these consumer changes.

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

## Local 0.1.0 verification

Verification ran on 2026-12-17 using Windows 11 AMD64 build 26300,
CPython 3.14.6 and uv 0.12.1.

- **Built and inspected.** Built the wheel from the source archive using the
  offline uv cache. Both files passed `twine check --strict`.
- **Installed.** A clean environment resolved 27 distributions including
  ExecIt. `uv pip check` passed. An isolated process outside the checkout
  imported `execit` from site-packages without Battalion.
- **Synthetic.** The contract gate passed 32 tests. Full discovery from the
  unpacked archive passed 142 tests including those cases, with zero skips.
- **Live and authenticated.** This build made no live provider calls. See
  [EXE-024](exe-024-free-model-qualification.md) for earlier local Ollama
  observations and the limits of hosted coverage. ACP remains outside this build.

## Trusted publishing

The [workflow](../.github/workflows/publish.yml) verifies pull requests without
uploading to PyPI. Only a manual run on `main` can reach the publish job.
The [GitHub environment](https://github.com/lrburkholder/ExecIt/settings/environments)
restricts deployments to the `main` branch and requires `lrburkholder` approval.

1. Before the first upload, add a [pending GitHub publisher](https://pypi.org/manage/account/publishing/)
   on the intended PyPI account. Use project `execit`, owner `lrburkholder`,
   repository `ExecIt`, workflow filename `publish.yml` and environment `pypi`.
   [PyPI creates the project on first successful publication](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/).
   No PyPI API token is needed.
2. After merge, run [Verify and publish ExecIt](https://github.com/lrburkholder/ExecIt/actions/workflows/publish.yml)
   on `main` with version `0.1.0`. Check the commit, test results and SHA-256
   hashes in the run summary. Download `execit-distributions` to inspect the
   wheel and source archive. Local rebuilds may have different hashes.
3. Recheck the [PyPI listing](https://pypi.org/project/execit/) and ownership.
   Stop if another publisher owns the name. Approving the `pypi` deployment
   uploads the two files from that run. Only that job has OIDC permission.
4. Compare the published hashes with the run summary. In a fresh Python 3.14
   environment outside the repository, install `execit==0.1.0` from PyPI, run
   `python -m pip check` and verify the isolated import above. Record the run,
   version, project URL, hashes and results in [EXE-018](https://github.com/lrburkholder/ExecIt/issues/18)
   before closing the issue.

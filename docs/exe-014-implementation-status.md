# EXE-014 implementation status

This is a pre-release development baseline, not a published API or a completed
qualification. The local build metadata uses `0.0.0.dev0`; EXE-018 owns the
release version, publication and final package metadata.

## Compatibility and installation

The initial development dependency set is deliberately narrow: Python 3.14,
Pydantic AI Slim 2.79.0 with the OpenAI extra, OpenAI 3.65.0 and HTTPX2 2.18.0.
The implementation has been exercised on Windows with Python 3.14.6 and those
installed versions. This does not establish compatibility with every Python
3.14 patch, other operating systems, authenticated inference, or a wider
backend range. Those claims require separate qualification. The source and
wheel can be built from the repository's `pyproject.toml`; a wheel was
installed without dependencies into a separate virtual environment and its
public module was imported outside the checkout. That verifies the standalone
package import, not dependency resolution or an installed provider request.

## Current public boundary

`execit` exports `Request`, `Target`, `Message`, `Generation`, `Execution`,
`Result`, `Failure`, `CallbackError`, `StreamEvent`, `Attempt`, and the evidence types. Construct an
`Execution` with a request and credential resolver, then await its single-use
`run()` method. The resolver receives the request's opaque credential reference.
The selected target is the standard OpenAI Chat Completions endpoint; custom
endpoints and nonempty mandatory constraints fail preflight. The supported
message subset is ordered text messages with system, user and assistant roles.
Output-token limits map to `max_completion_tokens`; temperature and top-p are
omitted when unspecified. Unsupported message and response shapes fail rather
than being silently discarded.

`stream=True` enables synchronous `on_event` callbacks for ordered `content`
and `reasoning` text deltas. A callback failure raises `CallbackError` after
the report is retained. A clean EOF without a provider finish reason or a
complete SSE `[DONE]` event is reported as interrupted, retaining observed
partial output and usage. The handle's `report` is retained before an optional
sink is called; sink evidence omits generated content. The default overall
deadline is 30 seconds and the cleanup budget is 5 seconds. Adapter cleanup and
sink delivery share that budget; `cleanup_incomplete` identifies cleanup that
did not finish within it. Synchronous resolvers and sinks can continue in their
worker threads after timeout; local cancellation does not prove the remote
request stopped. This interface and its streaming lifecycle still require the
full contract qualification.

The result retains a sanitized provider finish reason separately from execution
status, with conflicting observed stream reasons retained per attempt. Missing
or conflicting reasons remain unknown. The report distinguishes requested identity and provider-reported identity,
records the loaded backend's distribution version when known, and keeps token
observations per attempt. Unknown cost is not a zero charge or an estimate.
The evidence is ephemeral and has no versioned serialization or persistence
guarantee. Callers must choose non-secret request IDs and target names.

## Retry qualification boundary

SDK retries are disabled. Only an explicit, test-only before-send marker is
currently eligible for a bounded retry; ordinary HTTP errors, connection errors,
timeouts and delivered stream output are not replayed. A `Retry-After` header
does not by itself establish non-execution. The local tests exercise retry
allowances and full-jitter backoff for the marker; they do not qualify any
production failure for retry. The installed HTTP core's connection path was
inspected, but its internal implementation alone does not establish a stable
public guarantee that every surfaced connection exception proves non-execution.
Any production retry case needs a named, versioned, credential-free experiment
and a mechanism that carries that proof to the execution boundary. The choice
to leave production retry eligibility empty remains an EXE-014 qualification
decision, not a claim of parity with Battalion's broader retries.

## Credential-free checks on 2026-12-11

The following observations were made against the uncommitted `EXE-014` working
tree based on commit `ebfe00d`, on Windows 11 build 26300, CPython 3.14.6,
Pydantic AI Slim 2.79.0, OpenAI 3.65.0 and HTTPX2 2.18.0:

| Evidence basis | Check | Result and scope |
| --- | --- | --- |
| Synthetic | `tests/run_contract.py` with `EXECIT_TEST_ADAPTER=support.execution_bridge` and the checkout on `PYTHONPATH` | 22 tests passed against the ExecIt implementation and loopback double; no skips. |
| Synthetic | `unittest discover -s tests -v` with the same bridge | 87 tests passed, including the contract cases and focused regressions. |
| Synthetic | `unittest discover -s qualification/exe004 -v` | 42 tests passed against the EXE-004 qualification prototype, not the ExecIt adapter. |
| Synthetic | `test_adapter.py -k debug_logs` with root logging set to DEBUG | Two loopback cases omitted the synthetic credential and prompt from captured logs, including an authentication error containing the credential. This does not cover every logging configuration or provider failure. |
| Installed | Development wheel imported outside the checkout in a separate virtual environment | The package imported after installation with `--no-deps`; this did not test dependency resolution or an installed provider request. |

These observations do not establish authenticated provider behavior,
production retry eligibility, broader platform or dependency compatibility,
or Battalion migration parity. The working tree was not committed at the time
of these checks, so the base commit alone does not reproduce the tested state.

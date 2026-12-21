# EXE-014 implementation status

This is a pre-release development baseline, not a published API or a completed
qualification. The local build metadata uses `0.0.0.dev0`; EXE-018 owns the
release version, publication and final package metadata.

## Compatibility and installation

The initial development dependency set is deliberately narrow: Python 3.14,
Pydantic AI Slim 2.79.0 with the OpenAI extra, OpenAI 3.65.0, HTTPX2 2.18.0
and HTTPCore2 2.18.0.
The implementation has been exercised on Windows with Python 3.14.6 and those
installed versions. This does not establish compatibility with every Python
3.14 patch, other operating systems, authenticated inference, or a wider
backend range. Those claims require separate qualification. The source and
wheel can be built from the repository's `pyproject.toml`. On 2026-12-12 a
wheel and its declared dependencies were installed in a clean virtual
environment; an isolated process outside the checkout imported the installed
package and exercised the installed adapter with a mock transport. The
environment did not have Battalion installed. This does not establish
authenticated provider behavior or support on other platforms.

## EXE-014 public boundary

For the subsequent qualified Ollama and Groq routes, including the keyless
exception to credential resolution, see [EXE-024](exe-024-free-model-qualification.md).

`execit` exports `Request`, `Target`, `Message`, `Generation`, `Execution`,
`Result`, `Failure`, `CallbackError`, `StreamEvent`, `TerminalEvent`, `Attempt`, and the evidence types. Construct an
`Execution` with a request and credential resolver, then await its single-use
`run()` method. The resolver receives the request's opaque credential reference.
The selected target is the standard OpenAI Chat Completions endpoint. Custom
endpoints fail preflight. [EXE-012](exe-012-constraint-qualification.md) added
typed `Constraint` checks for streaming mode and retry allowance after this baseline.
The supported message subset is ordered text messages with system, user and assistant roles.
Output-token limits map to `max_completion_tokens`; temperature and top-p are
omitted when unspecified. Unsupported message and response shapes fail rather
than being silently discarded.

`stream=True` enables synchronous or asynchronous `on_event` callbacks for
ordered `content` and `reasoning` text deltas. Results retain these ordered,
typed output parts even without a callback or after interruption; the separate
`content` field concatenates content text only. Evidence sinks receive neither
field. Synchronous callbacks run in a
worker thread; asynchronous callbacks run on the event loop. Each callback
finishes before the next event is delivered. Normal completion and ordinary
stream failure deliver one `TerminalEvent` carrying the retained `Result` before
the evidence sink. After an execution timeout, terminal delivery uses the
remaining cleanup budget only when it is safe to do so. Cancellation, callback
failure, or incomplete cleanup can leave no terminal event; inspect the retained
handle report in those cases. A callback failure raises `CallbackError` after
the report is retained. A clean EOF without a provider finish reason or a
complete SSE `[DONE]` event is reported as interrupted, retaining observed
partial output and usage. The handle's `report` is retained before an optional
sink is called; sink evidence omits generated content. The default overall
deadline is 30 seconds and the cleanup budget is 5 seconds. Adapter cleanup and
sink delivery share that budget; `cleanup_incomplete` identifies cleanup that
did not finish within it. Synchronous resolvers and sinks can continue in their
worker threads after timeout. Backend import also runs in a worker so a slow
import does not block the event loop; an unfinished import marks cleanup
incomplete. A callback that remains running after cancellation
is requested is marked as incomplete cleanup; local cancellation does not prove the remote
request stopped. This interface and its streaming lifecycle still require the
full contract qualification.

The result retains a sanitized provider finish reason separately from execution
status, with conflicting observed stream reasons retained per attempt. Missing
or conflicting reasons remain unknown. The report distinguishes requested identity and provider-reported identity,
records the loaded backend's distribution version when known, and keeps token
observations per attempt. A completed stream's usage coverage is unknown until
the scope and finality of the usage frame can be established; interrupted stream
observations remain partial. Unknown cost is not a zero charge or an estimate.
The evidence is ephemeral and has no versioned serialization or persistence
guarantee. Callers must choose non-secret request IDs and target names.

Provider failures use sanitized details such as `authentication`, `quota`,
`rate_limit`, `server`, `timeout`, `connection`, `invalid_response`,
`incomplete_stream`, and `rejected` when observed. A recognized transport phase
is recorded separately as `pool`, `connect`, `write`, or `read` when available.
`retryability` is a classification, not authorization to replay: HTTP failures
and ambiguous transport errors do not establish non-execution, regardless of their detail.
Unknown provider codes and free-text messages are not copied into failures.

## Retry qualification boundary

SDK retries are disabled. A non-timeout `ModelConnectionError` reported as
`connect` before a stream starts is eligible for bounded retry only with
ExecIt's own direct transport and the exact installed versions Pydantic AI Slim
2.79.0, OpenAI 3.65.0, HTTPX2 2.18.0 and HTTPCore2 2.18.0. The pinned Pydantic
AI exception contract describes this phase as before the request was sent. A
credential-free loopback experiment uses an unlistened bound port and the real
HTTPX2 transport, verifying the phase and retry counts for zero and one allowed
retry. A second fixture begins listening only during backoff and verifies one
failed connection attempt, one successful provider request, and partial
execution-wide token coverage. The injected transport is restricted to loopback. This is synthetic
evidence for that narrow path, not authenticated provider or TLS qualification.
An explicit test-only before-send marker is also eligible. Other dependency
versions, injected transports, connect timeouts, HTTP responses, read or write
failures and streams that have started are not qualified for replay. A
`Retry-After` header does not by itself establish non-execution. Eligible
retries use bounded full-jitter backoff within the overall deadline; this does
not claim parity with Battalion's broader retries. Neither eligible case has
an HTTP response, so there is currently no applicable `Retry-After` delay to
honor. A future response-based retry case must qualify and test that delay.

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
broader platform or dependency compatibility, or Battalion migration parity.
The working tree was not committed at the time
of these checks, so the base commit alone does not reproduce the tested state.

A later credential-free run on the same date and environment, against the
uncommitted working tree based on `b6f4ad4`, passed 89 tests with the bridge
enabled. It includes synthetic failure-detail cases for authentication, quota,
rate limiting, timeout, server errors, malformed responses and connection
interruption. These tests do not qualify those failures for production replay.

After adding the narrowly qualified connection retry described above, a further
run of the bridge-enabled suite passed 93 tests in the same environment. This
includes the refused-connection and retry-to-success loopback experiments; it
does not establish authenticated provider behavior or broader version support.

On 2026-12-12, the bridge-enabled suite passed 98 tests against the uncommitted
working tree based on `b6f4ad4` in the same environment. Additional synthetic
cases cover ordered asynchronous callbacks, blocked synchronous callbacks,
cancellation-resistant callbacks and retained partial reports. Synchronous
callbacks now run in worker threads, which is a pre-release compatibility change.

A later bridge-enabled run on 2026-12-12 passed 100 tests in the same
environment. The additional standard-library regressions exercise deadline
expiry and cancellation during a deliberately blocked backend import; they
verify that the report has no invented provider attempt and marks unfinished
loader cleanup. This is synthetic evidence and does not establish guarantees
about arbitrary native code that does not release the Python interpreter lock.

On 2026-12-12, an sdist and wheel were built from the uncommitted `EXE-014`
working tree based on `850e606`. The wheel's SHA-256 was
`45a306e8b6d67161370ecb43eb58728c47de089c13d65dc5316484c80d948024`.
The wheel and declared dependencies were installed with pip into a new Python
3.14.6 virtual environment on Windows 11 build 26300; `pip check` passed.
The [installed distribution versions](../qualification/exe014/install-freeze.txt)
are an environment snapshot, not a lockfile. A `-I` process from outside the
checkout imported `execit` from that environment's site-packages, confirmed
Battalion was absent and completed a synthetic request through a mock transport.
With `PYTHONPATH` removed, the installed-package contract gate passed 22 tests.
The bridge-enabled full suite passed 106 tests with Python's `-P` safe-path
option, which prevents the checkout from shadowing the installed package.
These are installed and synthetic observations; they do not qualify live
authentication, TLS, or untested combinations. The tested source had
uncommitted changes, so the base commit alone does not reproduce the wheel.
After adding the sink-outcome regressions, the same installed wheel passed
108 bridge-enabled tests with `-P`; no tests were skipped.

The qualification was then repeated from clean commit
`58660b4e53e9518d410804c20284cadbe640ce62`. The rebuilt wheel's SHA-256 was
`0c8d7de659d0276d18088c7dc371e0d1100488ad48b80da865a1f316b25d0fa7`.
Its declared dependencies were installed into a new Python 3.14.6 virtual
environment and `pip check` passed. An isolated process outside the checkout
imported ExecIt from site-packages and confirmed Battalion was absent. With
`PYTHONPATH` removed, the installed-package contract gate passed 22 tests and
the full bridge-enabled suite passed 108 tests using `-P`; neither run skipped
tests. These tests use synthetic and loopback traffic and do not establish
authenticated provider or TLS behavior.

### EXE-004 scenarios exercised against the installed ExecIt adapter

The installed-package suite covers the applicable initial OpenAI target with
synthetic responses; the earlier EXE-004 prototype suite remains separate.

| Scenario | Actual-adapter evidence |
| --- | --- |
| Explicit target, ordered messages and settings | `test_multiturn_messages_and_generation_settings_preserve_order` and the direct-contract target and omitted-setting cases. |
| Reported identity and token usage | Adapter and direct-contract cases for reported identity, missing and zero counters, partial usage and conflicting stream observations. |
| Streaming and reasoning | Direct-contract streaming case and adapter cases for ordered events, a terminal result, interrupted streams and partial evidence. |
| Retry and HTTP failure handling | Direct-contract allowance and no-replay cases, typed failure cases, and the confined refused-connection and retry-to-success experiments. HTTP `Retry-After` alone is not treated as proof of non-execution. |
| Credentials, constraints and disclosure | Direct-contract preflight, endpoint and redirect cases; synthetic DEBUG-log checks; sanitized callback and provider failure tests. |
| Deadline, cancellation and cleanup | Direct-contract timeout and cancellation cases and adapter tests for interrupted callbacks, sink failure and sink timeout. |
| Cost | Tests confirm missing cost remains unknown; this adapter does not calculate the EXE-004 prototype's price estimate. |

The direct-contract gate and these adapter tests are credential-free and do not
demonstrate authenticated provider parity, invoices, or Battalion migration.

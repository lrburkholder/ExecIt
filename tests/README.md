# Direct inference regression suite

This suite is independent of Battalion and the EXE-004 prototype. Run the
standard-library fixture checks with
`python -B -m unittest discover -s tests -p test_protocol_double.py -v`.
The peer binds to `127.0.0.1`. Without an implementation bridge, discovery
skips the direct contract cases. Skipped cases provide no implementation
or parity evidence. No paid service or real credential is required.

## Release and Qwen gates

`tests/run_suite.py --require-installed` runs the release suite against the
installed wheel. It rejects unexpected skips and permits only the explicitly
named Qwen tests that require the separately qualified tokenizer environment.
The source-distribution test requires `build` and `setuptools>=80` and must
run in the release environment. The separate `tests/run_qwen_qualification.py`
gate requires every named Qwen test to be discovered and rejects all skips.
CI runs it on Windows with CPython 3.14.6, pinned tokenizer dependencies and
the checksum-verified public tokenizer and template downloaded by
`qualification/exe040/fetch_fixtures.py`. This is credential-free fixture and
transport-double coverage; it does not run Ollama or replace the recorded live
qualification in [EXE-040](../docs/exe-040-context-admission-assessment.md).

A **protocol double** is a controlled local HTTP peer. `test_protocol_double.py` checks that this test fixture itself records requests, serves scripted responses, interrupts a response, and holds a request until released. It does not exercise ExecIt. The **direct contract tests** use that fixture to exercise an actual ExecIt implementation via the bridge below, checking both the request sent and ExecIt's result, events and evidence. Passing the fixture tests alone does not demonstrate that ExecIt works.

## EXE-012 constraint qualification

Run the contract gate and the full suite from the repository root with the
[development dependencies](../README.md#status-and-installation) installed.

```powershell
$env:PYTHONPATH = (Get-Location).Path
$env:EXECIT_TEST_ADAPTER = 'support.execution_bridge'
python -B tests/run_contract.py
python -B -m unittest discover -s tests -v
```

The bridge maps the optional `constraints` tuple of enum values (for example
`("streaming", "no_retries")`) to public `Constraint` members. The
`unsupported_constraint` switch appends an unknown input. The bridge returns
`failure_detail` from the actual failure and `cleanup_incomplete` from the handle.
See the [decision matrix](../docs/exe-012-constraint-qualification.md) for
the paired cases, targets and limits.

## EXE-024 synthetic routes

Run only the Ollama and Groq scenarios from the checkout with the development
dependencies installed. Append a method name to the class name to run a
single [scenario](../docs/exe-024-free-model-qualification.md#synthetic-checks).

```powershell
$env:PYTHONPATH = "$PWD;$PWD/tests"
$env:EXECIT_TEST_ADAPTER = 'support.execution_bridge'
python -B -m unittest -v test_direct_contract.FreeModelContractTests
```

The bridge accepts `provider` and `model` alongside `custom_endpoint`.
`credential=None` passes no reference. Only Ollama at a qualified loopback URL
accepts it. Tests cover unlisted names as well as the live-tested tags in the
[Ollama matrix](../docs/exe-024-free-model-qualification.md#ollama-compatibility-matrix).
`transport_urls` records attempted URLs before the test transport checks the
method and destination and forwards to the double. The report supplies
`requested_provider` and each attempt's output count, reported model and
failure detail. The existing gate runs these cases with the OpenAI cases.

## EXE-014 bridge

`support.bridge_transport.LoopbackTransport` is a test-only building block for
the bridge. It accepts only a numeric `127.0.0.1` HTTP endpoint and forwards
only a POST to the selected provider's fixed Chat Completions URL to that endpoint. It can
inject a `BeforeSendFailure` before opening a connection. The execution
adapter verifies the marker through the backend; this transport alone does not
establish real connection behavior. Its tests
require `httpx2` and can be run with the EXE-004 qualification environment:
`.exe004-pydantic/Scripts/python.exe -B -m unittest discover -s tests -p test_bridge_transport.py -v`.
`support.execution_bridge` covers streaming, non-streaming, and injected
before-send failures. It loads the backend before starting the execution
deadline. A separate refused-loopback test exercises the owned HTTPX2 transport
path and the pinned backend's pre-send `connect` phase. Ordinary HTTP responses,
ambiguous connection errors and injected transports remain ineligible for
production retry. Consequently a `Retry-After` response is not replayed merely
because a retry allowance remains. Eligible failures use full-jitter backoff
between zero and `min(0.25 * 2 ** (attempt - 1), 5)` seconds, bounded by the
overall deadline. See the implementation status for the exact version limits.

EXE-014 must provide a test-only importable module, set `EXECIT_TEST_ADAPTER` to its module name, and run `python -B tests/run_contract.py` as the implementation gate. The gate fails if the bridge is missing, cannot be imported, or any contract test is skipped. Its synchronous `execute(base_url, **options)` creates and runs a real ExecIt execution, then returns a normalized dictionary described below. `base_url` is injected through a **test-only transport seam**, not the public target or an environment endpoint override; the seam must route all network traffic to the supplied local double and reject any external connection. The bridge must not implement execution semantics, invent evidence, or derive observations from the double's recorded requests. It only constructs inputs, invokes the implementation and translates its actual result and events.

Defaults: explicit OpenAI model `requested-model`, one user message `hello double`, and a synthetic credential. The optional arguments `credential`, `unsupported_constraint`, `custom_endpoint`, `retry_allowance`, `temperature`, `max_output_tokens`, `timeout`, and `stream` select inputs to the real API; `credential=None` means a missing reference. A custom endpoint is passed to the public request, separately from the local transport seam. `ambient_endpoint` temporarily configures the SDK's normal environment override and restores it afterward. The bridge records whether the credential resolver was invoked as `credential_resolved`. `callback_error` installs a callback that raises an exception containing that value. `cancel_after_dispatch` supplies a threading event set when the peer receives the request; the bridge waits without blocking the execution event loop before cancelling. `sink_error` configures a failing evidence sink. The bridge must retain the execution handle and inspect the actual exception and report rather than replacing or fabricating them.

`before_send_failures=N` injects N failures at a qualified transport boundary after an attempt is initiated but before any request bytes can be sent. This test seam must provide real, verifiable non-execution information to the adapter; a generic connection exception or a fabricated result is insufficient. Backoff can use an injected sleep/clock to keep tests fast, but the implementation must choose the delays and enforce the deadline. The bridge records those actual requested delays as `backoff_delays`. These scenarios assert both eligible retries and a zero allowance; they do not establish that any real HTTP error is safe to retry.

The normalized result supplies `status`, `failure_category` when failed, `failure_detail` for a timeout, `requested_model`, `reported_model`, `response_id`, `content`, `attempt_count`, `input_tokens`, `output_tokens`, and `cost`. Unobserved values are `None`; zero remains zero. `input_token_source` and `output_token_source` identify each observed value's source. `input_token_completeness` and `output_token_completeness` are the report-level observations' actual completeness, including whether all attempts are covered. `attempts` is ordered and exposes each attempt's `ordinal`, `outcome`, `input_tokens`, and `stream_state`. Streaming also supplies ordered `content_deltas`, `reasoning_deltas`, and retained `(kind, text)` `output_parts`, plus the terminal event count and whether its result is the retained report. For exceptional exits, `raised_error` is the observed normalized category; `exception_context` exposes the actual original context if any, and `exception_text` contains the formatted traceback. `sink_state` reflects the handle's actual delivery state. The bridge must not hide unsafe context or redact the implementation's output. No concrete production import path or serialized format is prescribed by this bridge.

## Provenance and remaining coverage

The initial scenarios adapt Battalion's pinned tests for [request settings and retries](https://github.com/lrburkholder/battalion/blob/c2a2a0ac03bf0fcd4c15d3c7e51f55e5cd86d699/tests/test_litellm_client.py), [credentials and endpoint preflight](https://github.com/lrburkholder/battalion/blob/c2a2a0ac03bf0fcd4c15d3c7e51f55e5cd86d699/tests/test_inference_configuration.py), and [usage and identity](https://github.com/lrburkholder/battalion/blob/c2a2a0ac03bf0fcd4c15d3c7e51f55e5cd86d699/tests/test_cost_reporting.py). Battalion's broad retries, raw callback propagation, provider coverage, and historical zero-default behavior are not assumed to be the new contract. In particular, an ambiguous server error is not retried. Durable Run records, application roles and workflow tests remain in Battalion.

| Battalion behavior | ExecIt regression and migration gap |
| --- | --- |
| Retry count and delay | Count every initiated attempt; retry only when non-execution is established. Broad retries and delay details need explicit reconciliation during EXE-016. |
| Streaming content and reasoning | Assert ordered deltas, final usage and interruption. Qualification against real targets and Battalion transcript behavior remains in EXE-014 and EXE-016. |
| Credentials and endpoints | Check the OpenAI, Ollama and Groq rules separately. General compatible URLs and other keyless routes are unsupported. |
| Usage, cost and identity | Preserve missing and partial counters, distinguish reported zero and keep requested and reported identity separate. Pricing estimates and durable historical records need additional integration coverage. |

EXE-014 must run this suite against its real bridge and add cases as the concrete API and supported retry mechanisms are qualified, including `Retry-After`, conflicting observations, sink timeout and cleanup, secret-safe logs, unsupported message shapes, and any additional supported constraints. Reasoning support and any intentional differences from Battalion must be documented and qualified. EXE-024 and EXE-016 own additional free-model and migration parity tests. The local double does not prove authenticated provider behavior.

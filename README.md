# ExecIt

ExecIt runs one explicitly selected Chat Completions request. It checks
mandatory constraints before resolving credentials, enforces a deadline and
reports each attempt, including partial output and observed token counts.
It never selects a model or falls back to another target.

Your application owns workflow, roles, budgets, orchestration and persistence.
ExecIt runs independently of Battalion. This build supports direct inference
only. It provides no ACP client, tool execution or sandbox. It cannot isolate
files, processes or network access, or guarantee where a server runs a model.

## Status and installation

Use Python 3.14 in a virtual environment. Once the
[first release](https://github.com/lrburkholder/ExecIt/blob/main/docs/exe-018-release.md)
is available on PyPI, install the pinned version with

```powershell
python -m pip install "execit==0.1.0"
```

For development or before publication, install from the repository root.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

Python 3.14 is the supported minor version. All three routes use Pydantic AI
Slim 2.79.0 with its OpenAI extra, OpenAI 3.65.0, HTTPX2 2.18.0 and HTTPCore2
2.18.0. No additional provider SDK or ExecIt extra is required. The tested
environment is Windows 11 with CPython 3.14.6. Other environments are unverified.

| Target | Authentication | Evidence |
| --- | --- | --- |
| OpenAI Chat Completions | Caller-resolved API key | Synthetic requests and responses only |
| Ollama on loopback | Keyless | [Model compatibility matrix](https://github.com/lrburkholder/ExecIt/blob/main/docs/exe-024-free-model-qualification.md#ollama-compatibility-matrix) with synthetic and live results |
| Groq | Caller-resolved Groq API key | Synthetic only, [live verification pending](https://github.com/lrburkholder/ExecIt/issues/32) |

Hosted routes accept a credential reference and a resolver. Keep secrets out
of request IDs, model names and references. ExecIt does not provide interactive
sign-in, subscription access or key storage. Synthetic checks cannot verify
provider access, model availability, account limits or billing.

This checkout also supports caller-supplied token counting and mandatory
context admission. It includes a narrowly qualified optional local Qwen 3.5
counter; other counters and runtimes must be qualified by the caller. See
the [context admission contract and qualification](https://github.com/lrburkholder/ExecIt/blob/main/docs/exe-040-context-admission-assessment.md)
for the API, trust requirements and local comparison. This capability is not
part of the published 0.1.0 contract.

## Direct inference

The following example uses `OPENAI_MODEL` for an explicitly selected Chat
Completions model and resolves `OPENAI_API_KEY` only when execution begins.
It calls the OpenAI API and may incur charges.

```python
import asyncio
import os

from execit import Constraint, Execution, Message, Request, StreamEvent, Target


def show_text(event):
    if isinstance(event, StreamEvent) and event.kind == "content":
        print(event.text, end="", flush=True)


async def main():
    request = Request(
        request_id="example-request",
        target=Target(provider="openai", model=os.environ["OPENAI_MODEL"]),
        messages=(Message(role="user", content="Explain the water cycle briefly."),),
        credential="OPENAI_API_KEY",
        retry_allowance=0,
        constraints=(Constraint.STREAMING, Constraint.NO_RETRIES),
    )
    handle = Execution(
        request, credential_resolver=os.environ.get, stream=True, on_event=show_text
    )
    result = await handle.run()

    print()
    print("Attempts:", len(result.attempts))
    print("Requested and reported:", result.requested_identity, result.reported_model)
    print("Token evidence:", result.input_usage, result.output_usage)
    print("Cost evidence:", result.cost_evidence)
    failure = result.failure
    if failure is not None:
        print("Execution failed:", failure.category, failure.detail or failure.message)
        return
    print("Provider finish reason:", result.finish_reason)


asyncio.run(main())
```

Each handle runs once. For a single response, use `Constraint.NON_STREAMING`
in place of `Constraint.STREAMING`, omit `stream` and `on_event`, and read
`result.content`. A failed preflight or missing key yields zero attempts.
Check `result.failure` even if the callback already displayed text.

Provider HTTP 400 failures use the generic `rejected` detail; they do not
establish that a context limit was exceeded. See the [rejection diagnostics
qualification](https://github.com/lrburkholder/ExecIt/blob/main/docs/exe-037-provider-rejections.md) for the evidence and limits.

### Experimental local and hosted targets

Select one exact target and its credential mode. These examples only construct
requests and run offline checks.

```python
from dataclasses import replace

from execit import Constraint, Message, Request, Target, preflight

messages = (Message("user", "Give one example of condensation."),)
local = Request(
    request_id="local-example",
    target=Target("ollama", "qwen2.5:0.5b", "http://127.0.0.1:11434/v1"),
    messages=messages, credential=None, constraints=(), retry_allowance=0,
)
hosted = Request(
    request_id="hosted-example",
    target=Target("groq", "openai/gpt-oss-20b", "https://api.groq.com/openai/v1"),
    messages=messages, credential="GROQ_API_KEY", constraints=(), retry_allowance=0,
)
assert preflight(local) is None
assert preflight(hosted) is None

failure = preflight(replace(local, constraints=(Constraint.LOCAL_ONLY,)))
assert failure is not None and failure.category == "constraint"
assert failure.detail == "locality_unverified"
```

`Execution(local)` needs no resolver. For Groq, pass an explicit resolver such
as `Execution(hosted, credential_resolver=os.environ.get)`. Running it sends
messages to Groq and may incur charges depending on the account. Check the
[setup, quota and verification limits](https://github.com/lrburkholder/ExecIt/blob/main/docs/exe-024-free-model-qualification.md)
before running either request. OpenAI still rejects all endpoint overrides.

For Ollama, replace `qwen2.5:0.5b` with a model name from `ollama list`. New
models that support text Chat Completions need no ExecIt release. Keep the
loopback URL and `credential=None`. You may explicitly select another port,
for example `http://127.0.0.1:11435/v1`; ports 1–65535 must use decimal
digits without leading zeroes. ExecIt does not discover ports, follow redirects,
or fall back to another endpoint. Selecting a loopback endpoint does not prove
server ownership, privacy, isolation, or zero cost: the caller must start,
identify, and protect its own server. ExecIt sends the name unchanged. Preflight
doesn't check whether the model is installed or supports your settings.
Use the [compatibility matrix](https://github.com/lrburkholder/ExecIt/blob/main/docs/exe-024-free-model-qualification.md#ollama-compatibility-matrix)
to see which models have live results, or run the
[Ollama probe](https://github.com/lrburkholder/ExecIt/blob/main/docs/exe-024-free-model-qualification.md#live-ollama-checks)
against your own model.

To request the qualified Ollama reasoning setting explicitly, set
`generation=Generation(reasoning_effort=ReasoningEffort.NONE)` (import both
types from `execit`). It is accepted for any model name at a qualified Ollama
endpoint. Other values and routes fail preflight. Selecting it asserts that
you have qualified the setting for your model and server; ExecIt sends the
name unchanged and cannot verify the installed model or whether the server
honors the setting. Do not use it as a guarantee that reasoning is disabled.
`result.requested_reasoning_effort` records the explicit caller
request, even on rejection; `result.observed_reasoning_effort` is `None`
because provider compliance is not observed. Omitting the setting preserves
the existing exact-name defaults. See the
[qualification limits](https://github.com/lrburkholder/ExecIt/blob/main/docs/exe-024-free-model-qualification.md#ollama-compatibility-matrix).

### Mandatory constraints

Use `constraints=()` for the standard admission checks alone. Each additional
`Constraint` must hold for the whole execution. `STREAMING` requires `stream=True`,
`NON_STREAMING` requires `stream=False` (the default), and `NO_RETRIES` requires
`retry_allowance=0` (the default allowance is one). Set the options explicitly.
ExecIt rejects conflicts without changing the options or choosing another target.
For an offline check, call `preflight(request, stream=True)` with the same mode
you plan to use. It returns a `Failure` or `None`. Execution repeats the check.

The current adapter rejects `TOOL_CALLS`, `LOCAL_ONLY`, `ZERO_COST` and
`REMOTE_TERMINATION`. Inspect `failure.detail` for the reason. A local-looking
address, missing key or reported zero charge cannot verify locality or prevent
spending. See the
[constraint checks and evidence](https://github.com/lrburkholder/ExecIt/blob/main/docs/exe-012-constraint-qualification.md).

### Streaming and cancellation

For streaming, pass `stream=True` and an `on_event` callback to `Execution`.
Content and reasoning `StreamEvent` values carry `kind` and `text`. A final
`TerminalEvent` has `kind="terminal"` and carries the `result`. Synchronous
callbacks run in a worker thread. Asynchronous callbacks run on the event loop.
ExecIt waits for each callback before delivering the next event. The final result
is also returned by `run()` and retained on the handle. Its ordered `output_parts`
retain both content and reasoning fragments, including partial output on interruption.
`content` remains the concatenated text content. Callback failures raise
`CallbackError`. Cancellation propagates after local cleanup. In those exceptional
cases, or when cleanup prevents terminal delivery, the retained report is available
as `handle.report`. A sink may receive evidence without generated content. A callback
that continues after cancellation can be marked as incomplete cleanup because
synchronous worker threads cannot be forcibly stopped.

Applications can optionally measure elapsed time and time to first delivered
content with a monotonic clock. The [timing example](https://github.com/lrburkholder/ExecIt/blob/main/docs/exe-038-timing.md)
defines the measurement boundaries and unavailable values.

The provider's finish reason is separate from execution status and may be
unknown. Stream usage is retained as reported. If the coverage of its frames
cannot be established, completeness remains unknown. Missing counts and charges
stay unknown. The adapter does not calculate cost. Automatic retries are limited
to a verified connection failure before sending any request bytes.
Ambiguous failures are never replayed. Local cancellation does not prove remote
work or billing stopped. See
the [implementation status](https://github.com/lrburkholder/ExecIt/blob/main/docs/exe-014-implementation-status.md) for the
supported subset, cleanup behavior and remaining qualification gaps.

## Tests and design

The default tests use a loopback protocol double and synthetic credentials.
Run both checks from the installed checkout. Neither calls a paid provider.

```powershell
$env:EXECIT_TEST_ADAPTER = 'support.execution_bridge'
.\.venv\Scripts\python.exe -B tests/run_contract.py
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

Without the bridge, discovery skips the direct contract cases and the contract
gate fails. See the [test guide](https://github.com/lrburkholder/ExecIt/blob/main/tests/README.md)
for details. The [backend ADR](https://github.com/lrburkholder/ExecIt/blob/main/docs/adr/0001-direct-inference-backend.md),
[direct inference contract](https://github.com/lrburkholder/ExecIt/blob/main/docs/exe-009-direct-inference-contract.md) and
[execution evidence contract](https://github.com/lrburkholder/ExecIt/blob/main/docs/exe-011-execution-evidence-contract.md)
describe the design and its boundaries.

ExecIt is licensed under the [MIT License](https://github.com/lrburkholder/ExecIt/blob/main/LICENSE), copyright 2026 Luke
Burkholder. The repository is [lrburkholder/ExecIt](https://github.com/lrburkholder/ExecIt).

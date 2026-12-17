# ExecIt

ExecIt is an experimental Python library for governed AI model and agent
execution. It provides application-independent execution mechanics and evidence;
consumers retain policy, orchestration, roles and durable state. Battalion is an
initial consumer, not an architectural dependency. ExecIt is not a workflow
engine or agent orchestration framework.

The current implementation supports direct OpenAI Chat Completions requests
and two experimental [Ollama and Groq routes](docs/exe-024-free-model-qualification.md).
It can stream text and reasoning events, retain attempt and usage evidence,
enforce an execution
deadline, and report failures and cancellation. It checks the selected route
and mandatory constraints before credential resolution. See the
[live checks](docs/exe-024-free-model-qualification.md#live-ollama-checks)
for the models tested locally. Groq has only been tested synthetically.
[EXE-032](https://github.com/lrburkholder/ExecIt/issues/32) tracks the live Groq checks.

## Status and installation

This is a pre-release implementation, not a published or qualified release.
The development metadata currently targets Python 3.14 and pins Pydantic AI
Slim 2.79.0, OpenAI 3.65.0, HTTPX2 2.18.0 and HTTPCore2 2.18.0. Synthetic tests have run on
Windows with Python 3.14.6; authenticated provider behavior and other platforms
remain unverified. The distribution name is provisional until PyPI accepts it.

To install the development checkout into a Python 3.14 virtual environment:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

Installation resolves the pinned dependencies. The first release and final
packaging are tracked in [EXE-018](https://github.com/lrburkholder/ExecIt/issues/18).

## Direct inference

The following example uses `OPENAI_MODEL` for an explicitly selected Chat
Completions model and resolves `OPENAI_API_KEY` only when execution begins.
It calls the OpenAI API and may incur charges.

```python
import asyncio
import os

from execit import Constraint, Execution, Message, Request, Target


async def main():
    request = Request(
        request_id="example-request",
        target=Target(provider="openai", model=os.environ["OPENAI_MODEL"]),
        messages=(Message(role="user", content="Explain the water cycle briefly."),),
        credential="OPENAI_API_KEY",
        retry_allowance=0,
        constraints=(Constraint.NO_RETRIES,),
    )
    handle = Execution(request, credential_resolver=os.environ.get)
    result = await handle.run()

    if result.failure is not None:
        print("Execution failed:", result.failure.category, result.failure.detail)
        return
    print(result.content)
    print("Provider finish reason:", result.finish_reason)
    print("Input token evidence:", result.input_usage)
    print("Cost evidence:", result.cost_evidence)


asyncio.run(main())
```

### Experimental local and hosted targets

Select one exact target and its credential mode. These examples only construct
requests and run offline checks.

```python
from execit import Message, Request, Target, preflight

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
```

`Execution(local)` needs no resolver. For Groq, pass an explicit resolver such
as `Execution(hosted, credential_resolver=os.environ.get)`. Running it sends
messages to Groq and may incur charges depending on the account. Check the
[setup, quota and verification limits](docs/exe-024-free-model-qualification.md)
before running either request. OpenAI still rejects all endpoint overrides.

The same local endpoint also accepts `qwen3.5:4b` and `qwen3.5:9b`.
The [Ollama probe](docs/exe-024-free-model-qualification.md#live-ollama-checks)
prints the response and saves each result for remote review.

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
spending. ACP provides no filesystem or process isolation here. See the
[constraint checks and evidence](docs/exe-012-constraint-qualification.md).

### Streaming and cancellation

For streaming, pass `stream=True` and an `on_event` callback to `Execution`.
Content and reasoning `StreamEvent` values carry `kind` and `text`; a final
`TerminalEvent` has `kind="terminal"` and carries the `result`. Synchronous
callbacks run in a worker thread; asynchronous callbacks run on the event loop.
ExecIt waits for each callback before delivering the next event. The final result
is also returned by `run()` and retained on the handle. Its ordered `output_parts`
retain both content and reasoning fragments, including partial output on interruption;
`content` remains the concatenated text content. Callback failures raise
`CallbackError`; cancellation propagates after local cleanup. In those exceptional
cases, or when cleanup prevents terminal delivery, the retained report is available
on the handle. A sink may receive evidence without generated content. A callback
that continues after cancellation can be marked as incomplete cleanup;
synchronous worker threads cannot be forcibly stopped.

The provider's finish reason is separate from execution status and may be
unknown. Stream usage is retained as reported, but its completeness remains unknown
when the coverage of its frames cannot be established. Unknown usage or cost stays
unknown, rather than becoming zero. The current
adapter does not calculate cost. Automatic retries are limited to the narrowly
qualified before-send connection case described in the implementation status;
ambiguous failures are not replayed. Local cancellation does not prove remote
work or billing stopped. See
the [implementation status](docs/exe-014-implementation-status.md) for the
supported subset, cleanup behavior and remaining qualification gaps.

## Tests and design

The default tests use a loopback protocol double and synthetic credentials;
they do not call a paid provider. With the development dependencies installed:

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

Direct-contract cases require the bridge; without it they are skipped, not
counted as implementation evidence. See [tests/README.md](tests/README.md) for
the bridge and gate. The [backend ADR](docs/adr/0001-direct-inference-backend.md),
[direct inference contract](docs/exe-009-direct-inference-contract.md) and
[execution evidence contract](docs/exe-011-execution-evidence-contract.md)
describe the design and its boundaries.

ExecIt is licensed under the [MIT License](LICENSE), copyright 2026 Luke
Burkholder. The repository is [lrburkholder/ExecIt](https://github.com/lrburkholder/ExecIt).

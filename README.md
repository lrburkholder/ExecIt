# ExecIt

ExecIt is an experimental Python library for governed AI model and agent
execution. It provides application-independent execution mechanics and evidence;
consumers retain policy, orchestration, roles and durable state. Battalion is an
initial consumer, not an architectural dependency. ExecIt is not a workflow
engine or agent orchestration framework.

The current implementation supports direct OpenAI Chat Completions requests
with an explicit model and API credential reference. It can stream text and
reasoning events, retain attempt and usage evidence, enforce an execution
deadline, and report failures and cancellation. It rejects custom endpoints and
nonempty mandatory constraints before dispatch. Local and hosted free-model
support is tracked separately in [EXE-024](https://github.com/lrburkholder/ExecIt/issues/24).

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

from execit import Execution, Message, Request, Target


async def main():
    request = Request(
        request_id="example-request",
        target=Target(provider="openai", model=os.environ["OPENAI_MODEL"]),
        messages=(Message(role="user", content="Explain the water cycle briefly."),),
        credential="OPENAI_API_KEY",
        constraints=(),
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

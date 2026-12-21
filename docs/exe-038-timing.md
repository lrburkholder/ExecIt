# EXE-038: optional execution timing

ExecIt does not currently add timing measurements to its result or evidence
sink. Applications that need them can measure around `Execution.run()` using
one monotonic clock. This keeps the measurement optional and avoids assigning
a different end boundary to the report, which is created before terminal event
and sink delivery.

```python
import time

from execit import Execution, StreamEvent


async def run_with_timing(request, observations, *, credential_resolver=None):
    """Store seconds in observations even when run raises or is cancelled."""
    observations["elapsed_seconds"] = None
    observations["first_content_seconds"] = None

    async def on_event(event):
        if (isinstance(event, StreamEvent) and event.kind == "content"
                and event.text and observations["first_content_seconds"] is None):
            observations["first_content_seconds"] = time.monotonic() - start
        # Process the event here if needed.

    handle = Execution(request, credential_resolver=credential_resolver,
                       stream=True, on_event=on_event)
    start = time.monotonic()
    try:
        return await handle.run()
    finally:
        observations["elapsed_seconds"] = time.monotonic() - start
```

Supply a request compatible with streaming and pass a fresh dictionary for
each invocation. For example, after `await run_with_timing(request, timing)`,
`timing` contains both values. The `finally` block also records elapsed time
when `run()` raises `CallbackError` or propagates cancellation; the exception
still propagates. If the coroutine is cancelled before it starts, it cannot
populate the dictionary. Callers that need the retained report on an exception
can keep their own `Execution` handle and apply the same measurement pattern.

The elapsed interval starts immediately before awaiting `run()` and ends when
it returns or raises. It excludes construction of the request and handle, and
any external queueing before the await. It includes preflight, credential
resolution, backend setup, retries, stream callback execution, terminal event
delivery, sink delivery if configured, and time spent waiting for local cleanup
before `run()` exits. The example does not configure a sink. A timed-out or
cancelled cleanup can leave work running after the interval, so its end does not
prove local cleanup or remote execution has finished.

First-content time uses the same start and ends when the asynchronous callback
begins processing the first nonempty `content` event. It includes event-loop
scheduling and any earlier callback work; it does not include processing that
first event after the clock reading. Reasoning, empty content and terminal events
do not count. `None` means no such event was observed, including for empty
streams, non-streaming executions, rejection, failure or cancellation before
content; it does not mean zero seconds. The elapsed value is also initialized
to `None` until the `finally` block runs. A different callback or measurement
placement can change these boundaries.

These durations describe the caller's local observation, not provider execution
time. They do not establish model warmth, remote termination, cost, or output
correctness. `time.monotonic()` values are meaningful as differences within the
same clock; do not interpret them as wall-clock timestamps or compare raw clock
readings from different machines.

"""Execution handle, deadlines, cleanup, and in-memory reporting."""
import asyncio
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import inspect
import random
import time
from threading import Event
from uuid import uuid4

from .request import Failure, Target, _positive, preflight
from .evidence import Attempt, BackendIdentity, CostEvidence, RequestedIdentity, summarize_tokens
from .events import OutputPart, TerminalEvent


class CallbackError(Exception):
    """A caller callback failed; its original exception is not exposed."""


def _valid_bearer_token(value):
    """Reject empty tokens, control characters and whitespace before dispatch."""
    return (type(value) is str and bool(value) and value.isascii()
            and value.isprintable() and " " not in value)


def _consume_task_outcome(task):
    try:
        task.result()
    except (asyncio.CancelledError, Exception):
        pass


async def _cancel_with_budget(task, timeout):
    """Request cancellation and return whether cleanup finished in time."""
    task.cancel()
    done, _ = await asyncio.wait({task}, timeout=timeout)
    if not done:
        task.add_done_callback(_consume_task_outcome)
        return False
    _consume_task_outcome(task)
    return True


@dataclass(frozen=True)
class Result:
    request_id: str
    report_id: str
    status: str
    requested_target: object
    started_at: datetime
    ended_at: datetime
    attempts: tuple
    failure: Failure | None
    content: str | None = None
    reported_model: str | None = None
    response_id: str | None = None
    cost: None = None
    backend: BackendIdentity | None = None
    finish_reason: str | None = None
    output_parts: tuple[OutputPart, ...] = ()

    @property
    def input_token_completeness(self):
        return self.input_usage.completeness if self.input_usage.value is not None else None

    @property
    def input_usage(self):
        return summarize_tokens(self.attempts, "input_tokens")

    @property
    def output_usage(self):
        return summarize_tokens(self.attempts, "output_tokens")

    @property
    def cost_evidence(self):
        return CostEvidence()

    @property
    def requested_identity(self):
        if self.requested_target is None:
            return None
        return RequestedIdentity(self.requested_target.provider, self.requested_target.model)


async def _run_adapter(request, credential, transport, on_attempt, stream, on_event, on_interrupted, import_finished):
    def load_backend():
        try:
            from ._openai import execute_once
            return execute_once
        finally:
            import_finished.set()
    import_finished.clear()
    execute_once = await asyncio.to_thread(load_backend)
    return await execute_once(request, credential, transport=transport, on_attempt=on_attempt,
                              stream=stream, on_event=on_event, on_interrupted=on_interrupted)


class Execution:
    """Single-use handle which retains its report before sink delivery.

    Adapter cleanup and evidence delivery share the cleanup timeout. A task
    still running when that budget expires marks ``cleanup_incomplete``.
    Synchronous sinks run in a worker thread which cannot be forcibly stopped;
    local cancellation does not establish that remote execution has stopped.
    """

    def __init__(self, request, *, credential_resolver=None, sink=None, stream=False, on_event=None, _transport=None,
                 _sleep=asyncio.sleep):
        self.request = request
        self.credential_resolver = credential_resolver
        self.sink = sink
        self._transport = _transport
        self._sleep = _sleep
        self.backoff_delays = []
        self.stream = stream
        self.on_event = on_event
        self.report = None
        self.sink_state = "not_requested" if sink is None else "pending"
        self.cleanup_incomplete = False
        self._started = False

    async def run(self):
        if self._started:
            raise RuntimeError("Execution handle is single-use")
        self._started = True
        # Keep every attempt and the report bound to the inputs checked before the first await.
        request, stream = self.request, self.stream
        started = datetime.now(timezone.utc)
        monotonic_started = time.monotonic()
        attempt_result = None
        attempt_started = []
        interrupted = []
        history = []
        timed_out_attempts = ()
        cancelled = False
        abandoned = False
        stage = "credential"
        cleanup_deadline = None
        callback_finished = Event()
        callback_finished.set()
        import_finished = Event()
        import_finished.set()
        cleanup_budget = request.cleanup_timeout if _positive(request.cleanup_timeout) else 5

        def begin_cleanup():
            nonlocal cleanup_deadline
            if cleanup_deadline is None:
                cleanup_deadline = time.monotonic() + cleanup_budget

        async def stop_adapter(task):
            nonlocal abandoned
            abandoned = True
            begin_cleanup()
            if not await _cancel_with_budget(task, max(0, cleanup_deadline - time.monotonic())):
                self.cleanup_incomplete = True
            if not callback_finished.is_set():
                self.cleanup_incomplete = True
            if not import_finished.is_set():
                self.cleanup_incomplete = True

        async def dispatch_event(event, *, allow_after_stop=False):
            if (abandoned and not allow_after_stop) or self.on_event is None:
                return
            delivery_active = True
            async def invoke_callback():
                if inspect.iscoroutinefunction(self.on_event):
                    await self.on_event(event)
                    return
                def invoke_sync():
                    try:
                        if delivery_active and (not abandoned or allow_after_stop):
                            return self.on_event(event)
                    finally:
                        callback_finished.set()
                callback_finished.clear()
                value = await asyncio.to_thread(invoke_sync)
                if inspect.isawaitable(value):
                    await value
            task = asyncio.create_task(invoke_callback())
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                delivery_active = False
                task.cancel()
                await asyncio.sleep(0)
                if not task.done():
                    self.cleanup_incomplete = True
                    task.add_done_callback(_consume_task_outcome)
                else:
                    _consume_task_outcome(task)
                raise

        failure = preflight(request, stream=stream)
        if failure is None:
            try:
                resolver_submitted = False
                resolver_finished = Event()
                async def resolve():
                    nonlocal resolver_submitted
                    if request.credential is None or self.credential_resolver is None:
                        return None
                    if inspect.iscoroutinefunction(self.credential_resolver):
                        return await self.credential_resolver(request.credential)
                    def resolve_sync():
                        try:
                            return self.credential_resolver(request.credential)
                        finally:
                            resolver_finished.set()
                    resolver_submitted = True
                    value = await asyncio.to_thread(resolve_sync)
                    return await value if inspect.isawaitable(value) else value
                resolver_task = asyncio.create_task(resolve())
                try:
                    remaining = request.timeout - (time.monotonic() - monotonic_started)
                    done, _ = await asyncio.wait({resolver_task}, timeout=max(0, remaining))
                    if not done:
                        await stop_adapter(resolver_task)
                        if resolver_submitted and not resolver_finished.is_set():
                            self.cleanup_incomplete = True
                        raise TimeoutError
                    credential = resolver_task.result()
                except asyncio.CancelledError:
                    await stop_adapter(resolver_task)
                    if resolver_submitted and not resolver_finished.is_set():
                        self.cleanup_incomplete = True
                    raise
                if request.credential is not None and not _valid_bearer_token(credential):
                    failure = Failure("configuration", "Credential resolution failed", phase="credential")
                else:
                    stage = "backend"
                    remaining = request.timeout - (time.monotonic() - monotonic_started)
                    if remaining <= 0:
                        raise TimeoutError
                    async def run_attempts():
                        for ordinal in range(1, request.retry_allowance + 2):
                            attempt_started.clear()
                            interrupted.clear()
                            result = await _run_adapter(request, credential, self._transport,
                                                        attempt_started.append, stream,
                                                        dispatch_event if self.on_event is not None else None,
                                                        interrupted.append, import_finished)
                            if abandoned:
                                return result
                            history.extend(replace(attempt, ordinal=ordinal) for attempt in result.attempts)
                            attempt_started.clear()
                            if not result.before_send or ordinal > request.retry_allowance:
                                return replace(result, attempts=tuple(history))
                            delay = random.uniform(0, min(0.25 * (2 ** min(ordinal - 1, 5)), 5.0))
                            remaining_delay_budget = request.timeout - (time.monotonic() - monotonic_started)
                            if delay >= remaining_delay_budget:
                                return replace(result, attempts=tuple(history))
                            self.backoff_delays.append(delay)
                            await self._sleep(delay)
                    adapter_task = asyncio.create_task(run_attempts())
                    try:
                        done, _ = await asyncio.wait({adapter_task}, timeout=remaining)
                        if not done:
                            await stop_adapter(adapter_task)
                            raise TimeoutError
                        attempt_result = adapter_task.result()
                    except asyncio.CancelledError:
                        await stop_adapter(adapter_task)
                        raise
                    failure = attempt_result.failure
                del credential
            except asyncio.CancelledError:
                cancelled = True
                phase = "provider" if attempt_started else "retry" if history else stage
                failure = Failure("cancelled", "Execution cancelled", phase=phase)
                if interrupted:
                    attempt = replace(interrupted[0].attempts[0], ordinal=len(history) + 1)
                    attempt_result = replace(interrupted[0], attempts=(*history, attempt), failure=failure)
                elif attempt_started:
                    timed_out_attempts = (*history, Attempt(len(history) + 1, attempt_started[0], datetime.now(timezone.utc),
                                                            "cancelled", failure=failure))
                else:
                    timed_out_attempts = tuple(history)
            except TimeoutError:
                phase = "provider" if attempt_started else "retry" if history else stage
                failure = Failure("provider", "Execution timed out", phase=phase, detail="timeout")
                if interrupted:
                    attempt = replace(interrupted[0].attempts[0], ordinal=len(history) + 1, outcome="failed", failure=failure)
                    attempt_result = replace(interrupted[0], status="failed", attempts=(*history, attempt), failure=failure)
                elif attempt_started:
                    timed_out_attempts = (*history, Attempt(len(history) + 1, attempt_started[0], datetime.now(timezone.utc),
                                                            "failed", failure=failure))
                else:
                    timed_out_attempts = tuple(history)
            except Exception:
                if stage == "credential":
                    failure = Failure("configuration", "Credential resolution failed", phase="credential")
                elif attempt_started:
                    failure = Failure("provider", "Provider request failed", phase="provider", retryability="unknown")
                    timed_out_attempts = (*history, Attempt(len(history) + 1, attempt_started[0],
                                                            datetime.now(timezone.utc), "failed", failure=failure))
                elif history:
                    failure = Failure("provider", "Execution failed", phase="retry", retryability="unknown")
                    timed_out_attempts = tuple(history)
                else:
                    failure = Failure("configuration", "Backend initialization failed", phase="backend")
        target = request.target
        safe_target = Target(target.provider, target.model) if isinstance(target, Target) else None
        self.report = Result(request.request_id, uuid4().hex,
                             attempt_result.status if attempt_result is not None else ("cancelled" if cancelled else "failed"), safe_target,
                             started, datetime.now(timezone.utc),
                             attempt_result.attempts if attempt_result is not None else timed_out_attempts, failure,
                             content=attempt_result.content if attempt_result is not None else None,
                             reported_model=attempt_result.reported_model if attempt_result is not None else None,
                             response_id=attempt_result.response_id if attempt_result is not None else None,
                             backend=attempt_result.backend if attempt_result is not None else None,
                             finish_reason=attempt_result.finish_reason if attempt_result is not None else None,
                             output_parts=getattr(attempt_result, "output_parts", ()) if attempt_result is not None else ())
        # Cancellation and callback failure propagate with the retained report;
        # ordinary stream results have one final event before sink delivery.
        terminal_after_timeout = (abandoned and failure is not None and failure.detail == "timeout"
                                  and not self.cleanup_incomplete)
        if stream and self.on_event is not None and not cancelled and (not abandoned or terminal_after_timeout) and (
                failure is None or failure.category != "callback"):
            # A rejected request never started a provider call. Preserve its preflight reason.
            terminal_in_cleanup = terminal_after_timeout or (failure is not None and failure.phase == "preflight")
            if terminal_in_cleanup:
                begin_cleanup()
                remaining = max(0, cleanup_deadline - time.monotonic())
            else:
                remaining = request.timeout - (time.monotonic() - monotonic_started)
            if remaining <= 0:
                if not terminal_in_cleanup:
                    failure = Failure("provider", "Execution timed out", phase="callback", detail="timeout")
                    self.report = replace(self.report, status="failed", failure=failure)
            else:
                terminal_task = asyncio.create_task(dispatch_event(TerminalEvent(self.report),
                                                                   allow_after_stop=terminal_after_timeout))
                try:
                    done, _ = await asyncio.wait({terminal_task}, timeout=remaining)
                    if not done:
                        await stop_adapter(terminal_task)
                        if not terminal_in_cleanup:
                            failure = Failure("provider", "Execution timed out", phase="callback", detail="timeout")
                            self.report = replace(self.report, status="failed", failure=failure)
                    else:
                        terminal_task.result()
                except asyncio.CancelledError:
                    await stop_adapter(terminal_task)
                    cancelled = True
                    failure = Failure("cancelled", "Execution cancelled", phase="callback")
                    self.report = replace(self.report, status="cancelled", failure=failure)
                except Exception:
                    failure = Failure("callback", "Stream callback failed", phase="callback")
                    self.report = replace(self.report, status="failed", failure=failure)
        begin_cleanup()
        if self.sink is not None:
            async def deliver():
                evidence = replace(self.report, content=None, output_parts=())
                if inspect.iscoroutinefunction(self.sink):
                    await self.sink(evidence)
                else:
                    result = await asyncio.to_thread(self.sink, evidence)
                    if inspect.isawaitable(result):
                        await result
            # A sink may ignore cancellation; do not await it past the budget.
            budget = max(0, cleanup_deadline - time.monotonic())
            task = asyncio.create_task(deliver())
            try:
                done, _ = await asyncio.wait({task}, timeout=budget)
                if not done:
                    self.sink_state = "timed_out"
                    self.cleanup_incomplete = True
                    task.add_done_callback(_consume_task_outcome)
                    task.cancel()
                else:
                    try:
                        task.result()
                        self.sink_state = "delivered"
                    except (asyncio.CancelledError, Exception):
                        self.sink_state = "failed"
            except asyncio.CancelledError:
                self.sink_state = "cancelled"
                self.cleanup_incomplete = True
                task.add_done_callback(_consume_task_outcome)
                task.cancel()
                raise
        if cancelled:
            raise asyncio.CancelledError
        if failure is not None and failure.category == "callback":
            raise CallbackError("Stream callback failed")
        return self.report

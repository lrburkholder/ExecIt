"""Execution handle, deadlines, cleanup, and in-memory reporting."""
import asyncio
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import inspect
import random
import time
from threading import Event
from uuid import uuid4

from .request import CountKind, Failure, Generation, ReasoningEffort, Target, TokenCount, _positive, preflight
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
    requested_reasoning_effort: ReasoningEffort | None = None
    observed_reasoning_effort: None = None
    preflight_tokens: TokenCount | None = None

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


async def _run_adapter(request, credential, transport, on_attempt, stream, on_event, on_interrupted, import_finished,
                       token_counter=None, on_count=None, can_dispatch=None):
    def load_backend():
        try:
            from ._openai import execute_once
            return execute_once
        finally:
            import_finished.set()
    import_finished.clear()
    execute_once = await asyncio.to_thread(load_backend)
    return await execute_once(request, credential, transport=transport, on_attempt=on_attempt,
                              stream=stream, on_event=on_event, on_interrupted=on_interrupted,
                              token_counter=token_counter, on_count=on_count, can_dispatch=can_dispatch)


class Execution:
    """Single-use handle which retains its report before sink delivery.

    Adapter cleanup and evidence delivery share the cleanup timeout. A task
    still running when that budget expires marks ``cleanup_incomplete``.
    Synchronous sinks run in a worker thread which cannot be forcibly stopped;
    local cancellation does not establish that remote execution has stopped.
    """

    def __init__(self, request, *, credential_resolver=None, sink=None, stream=False, on_event=None, _transport=None,
                 _sleep=asyncio.sleep, token_counter=None):
        self.request = request
        self.credential_resolver = credential_resolver
        self.sink = sink
        self._transport = _transport
        self._sleep = _sleep
        self.token_counter = token_counter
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
        run = _Run(self)
        failure = preflight(run.request, stream=run.stream)
        if failure is None and run.request.context_limit is not None and not inspect.iscoroutinefunction(run.token_counter):
            run.preflight_tokens = TokenCount(CountKind.UNAVAILABLE, None)
            failure = Failure("constraint", "Request failed preflight", detail="context_count_unavailable")
        elif failure is None and self.token_counter is not None and run.token_counter is None:
            failure = Failure("configuration", "Request failed preflight", detail="context_counter_invalid")
        self.report = run.report(failure) if failure is not None else await run.execute()

        await run.deliver_terminal()
        await run.deliver_sink()
        if run.cancelled:
            raise asyncio.CancelledError
        if self.report.failure is not None and self.report.failure.category == "callback":
            raise CallbackError("Stream callback failed")
        return self.report


class _DeadlineExpired(TimeoutError):
    """Distinguish a wait expiring from a callback raising TimeoutError."""


class _Run:
    """State for one admitted set of inputs. Resolved credentials stay local."""

    def __init__(self, handle: Execution):
        self.handle = handle
        self.request, self.stream = handle.request, handle.stream
        self.token_counter = handle.token_counter if inspect.iscoroutinefunction(handle.token_counter) else None
        self.preflight_tokens = None
        self.started = datetime.now(timezone.utc)
        self.monotonic_started = time.monotonic()
        self.cleanup_deadline = None
        self.abandoned = False
        self.cancelled = False
        self.stage = "credential"
        self.history: list[Attempt] = []
        self.attempt_started: datetime | None = None
        self.interrupted = None
        # A cancelled to_thread task can leave its worker running.
        self.resolver_finished = Event()
        self.callback_finished = Event()
        self.import_finished = Event()
        self.workers = (self.resolver_finished, self.callback_finished, self.import_finished)
        for worker in self.workers:
            worker.set()

    def remaining(self):
        return self.request.timeout - (time.monotonic() - self.monotonic_started)

    def cleanup_remaining(self):
        if self.cleanup_deadline is None:
            budget = self.request.cleanup_timeout
            self.cleanup_deadline = time.monotonic() + (budget if _positive(budget) else 5)
        return max(0, self.cleanup_deadline - time.monotonic())

    async def stop(self, task):
        self.abandoned = True
        finished = await _cancel_with_budget(task, self.cleanup_remaining())
        if not finished or not all(worker.is_set() for worker in self.workers):
            self.handle.cleanup_incomplete = True

    async def wait(self, work, timeout):
        task = asyncio.create_task(work)
        try:
            done, _ = await asyncio.wait({task}, timeout=timeout)
            if not done:
                await self.stop(task)
                raise _DeadlineExpired
            return task.result()
        except asyncio.CancelledError:
            await self.stop(task)
            raise

    async def resolve_credential(self):
        reference = self.request.credential
        resolver = self.handle.credential_resolver
        if reference is None or resolver is None:
            return None
        if inspect.iscoroutinefunction(resolver):
            return await resolver(reference)

        def resolve_sync():
            try:
                return resolver(reference)
            finally:
                self.resolver_finished.set()

        self.resolver_finished.clear()
        value = await asyncio.to_thread(resolve_sync)
        return await value if inspect.isawaitable(value) else value

    async def execute(self):
        try:
            credential = await self.wait(self.resolve_credential(), max(0, self.remaining()))
            if self.request.credential is not None and not _valid_bearer_token(credential):
                return self.failure_report()

            self.stage = "backend"
            remaining = self.remaining()
            if remaining <= 0:
                raise _DeadlineExpired
            result = await self.wait(self.run_attempts(credential), remaining)
        except asyncio.CancelledError:
            self.cancelled = True
            return self.interruption_report(Failure("cancelled", "Execution cancelled", phase=self.phase))
        except TimeoutError:
            return self.interruption_report(Failure("provider", "Execution timed out", phase=self.phase,
                                                    detail="timeout"))
        except Exception:
            return self.failure_report()
        return self.report(result.failure, result)

    def start_attempt(self, started):
        self.attempt_started = started

    def record_interruption(self, result):
        self.interrupted = result

    async def run_attempts(self, credential):
        allowance = self.request.retry_allowance
        for ordinal in range(1, allowance + 2):
            self.interrupted = None
            args = (self.request, credential, self.handle._transport, self.start_attempt, self.stream,
                    self.dispatch_event if self.handle.on_event is not None else None,
                    self.record_interruption, self.import_finished)
            if self.token_counter is None:
                result = await _run_adapter(*args)
            else:
                result = await _run_adapter(*args, self.token_counter, self.record_count, lambda: not self.abandoned)
            if self.abandoned:
                return result
            self.history.extend(replace(attempt, ordinal=ordinal) for attempt in result.attempts)
            self.attempt_started = None
            if not result.before_send or ordinal > allowance:
                return result
            delay = random.uniform(0, min(0.25 * (2 ** min(ordinal - 1, 5)), 5.0))
            if delay >= self.remaining():
                return result
            self.handle.backoff_delays.append(delay)
            await self.handle._sleep(delay)

    def record_count(self, count):
        self.preflight_tokens = count

    @property
    def phase(self):
        if self.attempt_started is not None:
            return "provider"
        return "retry" if self.history else self.stage

    def failure_report(self):
        if self.phase == "credential":
            failure = Failure("configuration", "Credential resolution failed", phase="credential")
        elif self.phase == "provider":
            failure = Failure("provider", "Provider request failed", phase="provider", retryability="unknown")
        elif self.phase == "retry":
            failure = Failure("provider", "Execution failed", phase="retry", retryability="unknown")
        else:
            failure = Failure("configuration", "Backend initialization failed", phase="backend")
        return self.report(failure)

    def interruption_report(self, failure):
        partial = self.interrupted
        if partial is not None:
            # The adapter observes cancellation in both cases. Only a deadline
            # converts that interrupted attempt into a failed one.
            attempt = replace(partial.attempts[0], ordinal=len(self.history) + 1)
            if not self.cancelled:
                attempt = replace(attempt, outcome="failed", failure=failure)
                partial = replace(partial, status="failed")
            self.history.append(attempt)
            self.attempt_started = None
        return self.report(failure, partial)

    def report(self, failure, result=None) -> Result:
        status = "cancelled" if self.cancelled else "failed"
        attempts = tuple(self.history)
        if self.attempt_started is not None:
            # The adapter started but did not supply an attempt before cleanup ended.
            unfinished = Attempt(len(attempts) + 1, self.attempt_started, datetime.now(timezone.utc),
                                 status, failure=failure)
            attempts = (*attempts, unfinished)
        target = self.request.target
        safe_target = Target(target.provider, target.model) if isinstance(target, Target) else None
        generation = self.request.generation
        effort = generation.reasoning_effort if isinstance(generation, Generation) else None
        safe_effort = effort if type(effort) is ReasoningEffort else None
        return Result(
            self.request.request_id, uuid4().hex, result.status if result is not None else status,
            safe_target, self.started, datetime.now(timezone.utc), attempts, failure,
            content=getattr(result, "content", None),
            reported_model=getattr(result, "reported_model", None),
            response_id=getattr(result, "response_id", None),
            backend=getattr(result, "backend", None),
            finish_reason=getattr(result, "finish_reason", None),
            output_parts=getattr(result, "output_parts", ()),
            requested_reasoning_effort=safe_effort,
            preflight_tokens=self.preflight_tokens,
        )

    async def dispatch_event(self, event, *, allow_after_stop=False):
        if (self.abandoned and not allow_after_stop) or self.handle.on_event is None:
            return
        delivery_active = True

        def invoke_sync():
            try:
                if delivery_active and (not self.abandoned or allow_after_stop):
                    return self.handle.on_event(event)
            finally:
                self.callback_finished.set()

        async def invoke_callback():
            if inspect.iscoroutinefunction(self.handle.on_event):
                await self.handle.on_event(event)
                return
            self.callback_finished.clear()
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
                self.handle.cleanup_incomplete = True
                task.add_done_callback(_consume_task_outcome)
            else:
                _consume_task_outcome(task)
            raise

    async def deliver_terminal(self):
        handle = self.handle
        failure = handle.report.failure
        if not self.stream or handle.on_event is None or self.cancelled:
            return
        if failure is not None and failure.category == "callback":
            return
        if self.abandoned and (handle.cleanup_incomplete or failure is None or failure.detail != "timeout"):
            return

        # Preflight rejections and cleanly stopped timeouts may use cleanup
        # time for one terminal event without losing their original failure.
        in_cleanup = self.abandoned or (failure is not None and failure.phase == "preflight")
        remaining = self.cleanup_remaining() if in_cleanup else self.remaining()
        try:
            if remaining <= 0:
                raise _DeadlineExpired
            event = TerminalEvent(handle.report)
            await self.wait(self.dispatch_event(event, allow_after_stop=self.abandoned), remaining)
            return
        except _DeadlineExpired:
            if in_cleanup:
                return
            failure = Failure("provider", "Execution timed out", phase="callback", detail="timeout")
        except asyncio.CancelledError:
            self.cancelled = True
            failure = Failure("cancelled", "Execution cancelled", phase="callback")
        except Exception:
            failure = Failure("callback", "Stream callback failed", phase="callback")
        handle.report = replace(handle.report, status="cancelled" if self.cancelled else "failed", failure=failure)

    async def send_evidence(self):
        evidence = replace(self.handle.report, content=None, output_parts=())
        sink = self.handle.sink
        if inspect.iscoroutinefunction(sink):
            await sink(evidence)
        else:
            result = await asyncio.to_thread(sink, evidence)
            if inspect.isawaitable(result):
                await result

    def abandon_sink(self, task, state):
        self.handle.sink_state = state
        self.handle.cleanup_incomplete = True
        task.add_done_callback(_consume_task_outcome)
        task.cancel()

    async def deliver_sink(self):
        handle = self.handle
        if handle.sink is None:
            return
        # A sink may ignore cancellation. Never wait beyond the shared budget.
        budget = self.cleanup_remaining()
        task = asyncio.create_task(self.send_evidence())
        try:
            done, _ = await asyncio.wait({task}, timeout=budget)
        except asyncio.CancelledError:
            self.abandon_sink(task, "cancelled")
            raise
        if not done:
            self.abandon_sink(task, "timed_out")
            return
        try:
            task.result()
            handle.sink_state = "delivered"
        except (asyncio.CancelledError, Exception):
            handle.sink_state = "failed"

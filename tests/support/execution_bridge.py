"""Test-only translation between the contract suite and ExecIt's actual results.

The transport can inject a qualified failure before sending any bytes.
"""
import asyncio
import os
import traceback
from unittest.mock import patch

from execit import CallbackError, Constraint, Execution, Generation, Message, Request, Target, TerminalEvent
import execit._openai  # Load the installed backend before timing an execution.
from support.bridge_transport import LoopbackTransport


def execute(base_url, **options):
    supported = {"provider", "model", "credential", "constraints", "unsupported_constraint", "custom_endpoint", "retry_allowance",
                 "temperature", "max_output_tokens", "timeout", "ambient_endpoint",
                 "cancel_after_dispatch", "sink_error", "stream", "callback_error", "before_send_failures"}
    unsupported = set(options) - supported
    if unsupported:
        raise NotImplementedError("Bridge options not yet supported: " + ", ".join(sorted(unsupported)))
    secret = options.get("credential", "synthetic-key")
    constraints = tuple(Constraint(name) for name in options.get("constraints", ()))
    if options.get("unsupported_constraint"):
        constraints += ("unsupported",)
    target = Target(options.get("provider", "openai"), options.get("model", "requested-model"),
                    options.get("custom_endpoint"))
    request = Request("contract-test", target,
                      (Message("user", "hello double"),), "credential-ref" if secret is not None else None,
                      constraints,
                      generation=Generation(temperature=options.get("temperature"),
                                            max_output_tokens=options.get("max_output_tokens")),
                      retry_allowance=options.get("retry_allowance", 1), timeout=options.get("timeout", 30))
    resolved = []
    def resolver(reference):
        resolved.append(reference)
        return secret
    def sink(report):
        raise RuntimeError("synthetic sink failure")

    async def run():
        transport = LoopbackTransport(base_url, provider=target.provider,
                                      before_send_failures=options.get("before_send_failures", 0))
        events = []
        def callback(event):
            events.append(event)
            if options.get("callback_error") is not None:
                raise ValueError(options["callback_error"])
        handle = Execution(request, credential_resolver=resolver,
                           sink=sink if options.get("sink_error") else None,
                           stream=options.get("stream", False), on_event=callback, _transport=transport)
        raised_error = None
        exception_context = None
        exception_text = None
        try:
            task = asyncio.create_task(handle.run())
            event = options.get("cancel_after_dispatch")
            if event is not None:
                if not await asyncio.to_thread(event.wait, 5):
                    task.cancel()
                    raise RuntimeError("Request was not dispatched")
                task.cancel()
            try:
                await task
            except asyncio.CancelledError as exc:
                raised_error = "cancelled"
                exception_context = exc.__context__
                exception_text = "".join(traceback.format_exception(exc))
            except CallbackError as exc:
                raised_error = "callback"
                exception_context = exc.__context__
                exception_text = "".join(traceback.format_exception(exc))
            report = handle.report
            attempts = report.attempts
            last = attempts[-1] if attempts else None
            terminal_events = [event for event in events if isinstance(event, TerminalEvent)]
            return {
                "status": report.status, "failure_category": report.failure.category if report.failure else None,
                "failure_detail": report.failure.detail if report.failure else None,
                "cleanup_incomplete": handle.cleanup_incomplete,
                "requested_provider": report.requested_target.provider, "transport_urls": transport.urls,
                "requested_model": report.requested_target.model, "reported_model": report.reported_model,
                "response_id": report.response_id, "content": report.content,
                "attempt_count": len(attempts), "attempts": [
                    {"ordinal": a.ordinal, "outcome": a.outcome, "input_tokens": a.input_tokens,
                     "output_tokens": a.output_tokens, "reported_model": a.reported_model,
                     "failure_detail": a.failure.detail if a.failure else None,
                     "stream_state": a.stream_state} for a in attempts],
                "input_tokens": report.input_usage.value,
                "output_tokens": report.output_usage.value,
                "input_token_source": report.input_usage.source,
                "output_token_source": report.output_usage.source,
                "input_token_completeness": report.input_token_completeness,
                "output_token_completeness": report.output_usage.completeness,
                "output_parts": [(part.kind, part.text) for part in report.output_parts],
                "backoff_delays": handle.backoff_delays,
                "content_deltas": [event.text for event in events if event.kind == "content"],
                "reasoning_deltas": [event.text for event in events if event.kind == "reasoning"],
                "terminal_count": len(terminal_events),
                "terminal_matches_result": len(terminal_events) == 1 and terminal_events[0].result is report,
                "cost": report.cost, "credential_resolved": bool(resolved),
                "raised_error": raised_error, "exception_context": exception_context,
                "exception_text": exception_text, "sink_state": handle.sink_state,
            }
        finally:
            await transport.aclose()

    environment = {"OPENAI_BASE_URL": options["ambient_endpoint"]} if options.get("ambient_endpoint") else {}
    with patch.dict(os.environ, environment):
        return asyncio.run(run())

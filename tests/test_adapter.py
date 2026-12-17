import asyncio
import unittest
import io
import logging
import traceback
from dataclasses import replace
from threading import Event
from unittest.mock import patch

try:
    import httpx2
    import pydantic_ai
    from support.bridge_transport import LoopbackTransport
except ModuleNotFoundError as exc:
    if exc.name not in ("httpx2", "pydantic_ai"):
        raise
    httpx2 = None

from execit import Constraint, Execution, Generation, Message, Request, StreamEvent, Target
from support.chat_completions import chunk, completion, event_stream, usage_chunk
from support.execution_fixtures import make_request
from support.protocol_double import ProtocolDouble, Response


def adapter_request(prompt="hello double", **changes):
    return make_request(target=Target("openai", "requested-model"),
                        messages=(Message("user", prompt),), **changes)


def make_execution(request, transport, **options):
    return Execution(request, credential_resolver=lambda _: "synthetic-key", _transport=transport, **options)


def run_with_transport(server, scenario, *args):
    async def run():
        async with LoopbackTransport(server.url + "/v1") as transport:
            return await scenario(transport, *args)
    return asyncio.run(run())


@unittest.skipUnless(httpx2, "Pydantic AI and httpx2 are required for adapter tests")
class AdapterTests(unittest.TestCase):
    def test_execution_keeps_the_admitted_request_and_mode_during_resolution(self):
        async def run(transport):
            request = Request("original", Target("openai", "requested-model"),
                              (Message("user", "hello"),), "key-ref",
                              (Constraint.NON_STREAMING, Constraint.NO_RETRIES), retry_allowance=0)

            async def resolve(ref):
                handle.request = replace(request, request_id="changed", target=Target("openai", "other"),
                                         constraints=(), retry_allowance=1)
                handle.stream = True
                return "synthetic-key"

            handle = Execution(request, credential_resolver=resolve, _transport=transport)
            result = await handle.run()
            self.assertEqual(len(server.requests), 1)
            self.assertEqual(server.requests[0].body["model"], "requested-model")
            self.assertFalse(server.requests[0].body.get("stream"))
            self.assertEqual(result.request_id, "original")
            self.assertEqual(result.status, "completed")

        with ProtocolDouble([Response(200, completion())]) as server:
            run_with_transport(server, run)

    def execute(self, server, **changes):
        request = adapter_request(generation=Generation(temperature=0.25, max_output_tokens=17), **changes)
        async def run(transport):
            from execit._openai import execute_once
            return await execute_once(request, "synthetic-key", transport=transport)
        return run_with_transport(server, run)

    def test_response_and_partial_usage_are_observed(self):
        with ProtocolDouble([Response(200, completion({"prompt_tokens": 0}))]) as server:
            result = self.execute(server)
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.content, "hello")
            self.assertEqual(result.reported_model, "reported-model")
            self.assertEqual(result.response_id, "response-1")
            self.assertEqual(result.attempts[0].reported_model, "reported-model")
            self.assertEqual(result.attempts[0].response_id, "response-1")
            self.assertEqual(result.attempts[0].input_tokens, 0)
            self.assertIsNone(result.attempts[0].output_tokens)
            self.assertEqual(result.attempts[0].input_token_source, "provider_reported")
            self.assertIsNone(result.attempts[0].output_token_source)
            self.assertEqual(server.requests[0].body["max_completion_tokens"], 17)
            self.assertEqual(server.requests[0].body["temperature"], 0.25)
            self.assertEqual(len(server.requests), 1)

    def test_multiturn_messages_and_generation_settings_preserve_order(self):
        async def run(transport):
            messages = (Message("system", "Be concise"), Message("user", "first"),
                        Message("assistant", "answer"), Message("user", "second"))
            request = Request("request-1", Target("openai", "requested-model"), messages, "key-ref", (),
                              generation=Generation(temperature=0.4, top_p=0.8, max_output_tokens=40))
            result = await make_execution(request, transport).run()
            self.assertEqual(result.status, "completed")
        with ProtocolDouble([Response(200, completion())]) as server:
            run_with_transport(server, run)
            self.assertEqual(server.requests[0].body["messages"], [
                {"role": "system", "content": "Be concise"}, {"role": "user", "content": "first"},
                {"role": "assistant", "content": "answer"}, {"role": "user", "content": "second"},
            ])
            self.assertEqual(server.requests[0].body["temperature"], 0.4)
            self.assertEqual(server.requests[0].body["top_p"], 0.8)
            self.assertEqual(server.requests[0].body["max_completion_tokens"], 40)

    def test_provider_finish_reason_is_distinct_from_execution_status(self):
        payload = completion({"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5})
        payload["choices"][0]["finish_reason"] = "length"
        with ProtocolDouble([Response(200, payload)]) as server:
            result = self.execute(server)
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.finish_reason, "length")
            self.assertEqual(result.attempts[0].finish_reason, "length")

    def test_missing_provider_finish_reason_is_not_synthesized(self):
        payload = completion()
        payload["choices"][0]["finish_reason"] = None
        with ProtocolDouble([Response(200, payload)]) as server:
            result = self.execute(server)
            self.assertEqual(result.status, "completed")
            self.assertIsNone(result.finish_reason)
            self.assertIsNone(result.attempts[0].finish_reason)
            self.assertEqual(result.attempts[0].finish_reason_observations, ())

    def test_provider_failure_is_sanitized_and_not_replayed(self):
        with ProtocolDouble([Response(500, {"error": {"message": "synthetic-key"}}),
                             Response(200, completion())]) as server:
            result = self.execute(server, retry_allowance=2)
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.failure.category, "provider")
            self.assertEqual(len(result.attempts), 1)
            self.assertEqual(len(server.requests), 1)
            self.assertNotIn("synthetic-key", repr(result))

    def test_unsupported_nonstream_response_retains_reported_evidence(self):
        payload = completion({"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6})
        payload["choices"][0]["message"] = {
            "role": "assistant", "content": None,
            "tool_calls": [{"id": "call-1", "type": "function",
                            "function": {"name": "tool", "arguments": "{}"}}],
        }
        payload["choices"][0]["finish_reason"] = "tool_calls"
        with ProtocolDouble([Response(200, payload)]) as server:
            result = self.execute(server)
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.failure.category, "unsupported")
            self.assertEqual(result.attempts[0].input_tokens, 4)
            self.assertEqual(result.attempts[0].output_tokens, 2)
            self.assertEqual(result.reported_model, "reported-model")
            self.assertEqual(result.response_id, "response-1")
            self.assertEqual(result.finish_reason, "tool_calls")

    def test_clean_eof_without_finish_reason_is_an_interrupted_stream(self):
        wire = event_stream([chunk({"role": "assistant", "content": "partial"})], done=False)

        async def run(transport):
            request = adapter_request()
            result = await make_execution(request, transport, stream=True).run()
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.content, "partial")
            self.assertEqual(result.attempts[0].stream_state, "interrupted")
            self.assertEqual(len(result.attempts), 1)
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_finish_reason_is_sufficient_when_stream_ends_cleanly(self):
        frames = [
            chunk({"role": "assistant", "content": "complete"}),
            chunk({}, finish_reason="stop"),
        ]
        wire = event_stream(frames, done=False)

        async def run(transport):
            request = adapter_request()
            result = await make_execution(request, transport, stream=True).run()
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.content, "complete")
            self.assertEqual(result.finish_reason, "stop")
            self.assertEqual(result.attempts[0].finish_reason, "stop")
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_conflicting_stream_finish_reasons_are_not_silently_selected(self):
        wire = event_stream([chunk({"content": "hello"}), chunk({}, finish_reason="stop"),
                             chunk({}, finish_reason="length")])

        async def run(transport):
            request = adapter_request()
            result = await make_execution(request, transport, stream=True).run()
            self.assertEqual(result.status, "completed")
            self.assertIsNone(result.finish_reason)
            self.assertIsNone(result.attempts[0].finish_reason)
            self.assertEqual(result.attempts[0].finish_reason_observations, ("stop", "length"))
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_absent_usage_remains_unknown(self):
        with ProtocolDouble([Response(200, completion())]) as server:
            result = self.execute(server)
            self.assertEqual(result.status, "completed")
            self.assertIsNone(result.attempts[0].input_tokens)
            self.assertIsNone(result.attempts[0].input_token_source)

    def test_setup_failure_does_not_create_a_provider_attempt(self):
        async def run():
            from execit._openai import execute_once
            request = adapter_request("hello")
            with patch("execit._openai.httpx2.AsyncClient", side_effect=RuntimeError("secret")):
                result = await execute_once(request, "synthetic-key")
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.attempts, ())
            self.assertNotIn("secret", repr(result))
        asyncio.run(run())

    def test_authentication_failure_is_not_replayed(self):
        with ProtocolDouble([Response(401, {"error": {"message": "synthetic-key"}})]) as server:
            result = self.execute(server, retry_allowance=2)
            self.assertEqual(result.failure.category, "authentication")
            self.assertEqual(len(server.requests), 1)
            self.assertNotIn("synthetic-key", repr(result))

    def test_provider_failure_details_are_typed_and_do_not_authorize_replay(self):
        cases = [
            (401, {"error": {"message": "synthetic-key", "code": "invalid_api_key"}}, "authentication", "authentication", "no"),
            (429, {"error": {"message": "slow down", "code": "rate_limit_exceeded"}}, "provider", "rate_limit", "unknown"),
            (429, {"error": {"message": "no quota", "code": "insufficient_quota"}}, "provider", "quota", "no"),
            (408, {"error": {"message": "request timed out"}}, "provider", "timeout", "unknown"),
            (500, {"error": {"message": "synthetic-key", "code": "synthetic-key"}}, "provider", "server", "unknown"),
            (400, {"error": {"message": "bad request", "code": "synthetic-key"}}, "provider", "rejected", "no"),
        ]
        for status, body, category, detail, retryability in cases:
            with self.subTest(status=status, detail=detail), ProtocolDouble([Response(status, body)]) as server:
                result = self.execute(server, retry_allowance=2)
                self.assertEqual(result.failure.category, category)
                self.assertEqual(result.failure.detail, detail)
                self.assertEqual(result.failure.retryability, retryability)
                self.assertEqual(len(result.attempts), 1)
                self.assertEqual(len(server.requests), 1)
                self.assertNotIn("synthetic-key", repr(result))

    def test_invalid_provider_response_has_a_sanitized_detail(self):
        with ProtocolDouble([Response(200, b"{not-json")]) as server:
            result = self.execute(server)
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.failure.detail, "invalid_response")
            self.assertEqual(result.failure.retryability, "no")

    def test_debug_logs_do_not_disclose_credentials_from_provider_error(self):
        secret = "synthetic-key"
        capture = io.StringIO()
        handler = logging.StreamHandler(capture)
        root = logging.getLogger()
        previous = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        try:
            with ProtocolDouble([Response(401, {"error": {"message": secret}})]) as server:
                result = self.execute(server)
            self.assertEqual(result.status, "failed")
            self.assertNotIn(secret, capture.getvalue())
        finally:
            root.removeHandler(handler)
            root.setLevel(previous)
            handler.close()

    def test_debug_logs_do_not_disclose_prompt_or_resolved_credential(self):
        prompt = "synthetic-prompt-do-not-log"
        secret = "synthetic-credential-do-not-log"
        capture = io.StringIO()
        handler = logging.StreamHandler(capture)
        root = logging.getLogger()
        previous = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        async def run(transport):
            request = adapter_request(prompt)
            result = await Execution(request, credential_resolver=lambda ref: secret, _transport=transport).run()
            self.assertEqual(result.status, "completed")
        try:
            with ProtocolDouble([Response(200, completion())]) as server:
                run_with_transport(server, run)
            self.assertNotIn(prompt, capture.getvalue())
            self.assertNotIn(secret, capture.getvalue())
        finally:
            root.removeHandler(handler)
            root.setLevel(previous)
            handler.close()

    def test_provider_identity_echoing_credential_is_not_exposed(self):
        payload = completion()
        payload["id"] = "synthetic-key"
        payload["model"] = "synthetic-key"
        with ProtocolDouble([Response(200, payload)]) as server:
            result = self.execute(server)
            self.assertEqual(result.status, "completed")
            self.assertNotIn("synthetic-key", repr(result))
            self.assertIsNone(result.reported_model)
            self.assertIsNone(result.response_id)

    def test_missing_backend_distribution_version_stays_unknown(self):
        from importlib.metadata import PackageNotFoundError
        with ProtocolDouble([Response(200, completion())]) as server:
            with patch("execit._openai.version", side_effect=PackageNotFoundError):
                result = self.execute(server)
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.backend.package, "pydantic-ai-slim")
            self.assertIsNone(result.backend.version)

    def test_conflicting_stream_identities_are_retained_without_selecting_one(self):
        frames = [
            chunk({"role": "assistant", "content": "one"}, model="model-one"),
            chunk({"content": "two"}, model="model-two", response_id="response-2"),
        ]
        wire = event_stream(frames)

        async def run(transport):
            request = adapter_request()
            result = await make_execution(request, transport, stream=True).run()
            self.assertEqual(result.status, "completed")
            self.assertIsNone(result.reported_model)
            self.assertIsNone(result.response_id)
            self.assertEqual(result.attempts[0].identity_observations,
                             (("model-one", "response-1"), ("model-two", "response-2")))
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_execution_handle_uses_adapter_and_retains_result(self):
        async def run(transport):
            request = adapter_request()
            handle = make_execution(request, transport)
            result = await handle.run()
            self.assertIs(result, handle.report)
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.content, "hello")
            self.assertEqual(result.attempts[0].input_tokens, 3)
            self.assertEqual(result.reported_model, "reported-model")
            self.assertIsNone(result.failure)
            self.assertEqual(result.backend.package, "pydantic-ai-slim")
            self.assertEqual(result.backend.version, "2.79.0")
        with ProtocolDouble([Response(200, completion({"prompt_tokens": 3}))]) as server:
            run_with_transport(server, run)
            self.assertEqual(len(server.requests), 1)

    def test_sink_receives_evidence_without_generated_content(self):
        async def run(transport):
            reports = []
            request = adapter_request()
            handle = make_execution(request, transport, sink=reports.append)
            result = await handle.run()
            self.assertEqual(result.content, "hello")
            self.assertEqual(len(reports), 1)
            self.assertIsNone(reports[0].content)
            self.assertEqual(reports[0].attempts, result.attempts)
        with ProtocolDouble([Response(200, completion())]) as server:
            run_with_transport(server, run)

    def test_stream_reports_ordered_text_and_reasoning(self):
        frames = [
            chunk({"role": "assistant", "reasoning_content": "think"}),
            chunk({"content": "hello"}),
            usage_chunk({"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}),
        ]
        wire = event_stream(frames)

        async def run(transport):
            request = adapter_request()
            events, terminal_retained = [], []
            def callback(event):
                events.append(event)
                if event.kind == "terminal":
                    terminal_retained.append(handle.report is event.result)
            def sink(report):
                raise ValueError("synthetic sink failure")
            handle = make_execution(request, transport, stream=True, on_event=callback, sink=sink)
            result = await handle.run()
            self.assertEqual(result.status, "completed")
            from execit import TerminalEvent
            self.assertEqual([(e.kind, e.text) for e in events[:-1]], [("reasoning", "think"), ("content", "hello")])
            self.assertTrue(all(isinstance(event, StreamEvent) for event in events[:-1]))
            self.assertIsInstance(events[-1], TerminalEvent)
            self.assertIs(events[-1].result, result)
            self.assertEqual(sum(isinstance(event, TerminalEvent) for event in events), 1)
            self.assertEqual(terminal_retained, [True])
            self.assertEqual(handle.sink_state, "failed")
            self.assertEqual(result.content, "hello")
            self.assertEqual(result.attempts[0].input_tokens, 3)
            self.assertEqual(result.attempts[0].stream_state, "completed")
            self.assertIsNone(result.finish_reason)
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_early_usage_frame_does_not_claim_final_coverage(self):
        frames = [
            usage_chunk({"prompt_tokens": 3, "completion_tokens": 0, "total_tokens": 3}),
            chunk({"role": "assistant", "content": "later output"}),
            chunk({}, finish_reason="stop"),
        ]
        wire = event_stream(frames)

        async def run(transport):
            request = adapter_request("hello")
            result = await make_execution(request, transport, stream=True).run()
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.output_usage.value, 0)
            self.assertNotEqual(result.output_usage.completeness, "complete")
            self.assertNotEqual(result.attempts[0].token_observations[1].completeness, "complete")
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_stream_retains_ordered_reasoning_without_callback_and_on_interruption(self):
        frames = [
            chunk({"role": "assistant", "reasoning_content": "think"}),
            chunk({"content": "hello"}),
        ]
        async def run(transport, interrupted):
            request = adapter_request("hello")
            reports = []
            result = await make_execution(request, transport, stream=True, sink=reports.append).run()
            self.assertEqual(result.status, "failed" if interrupted else "completed")
            self.assertEqual([(p.kind, p.text) for p in result.output_parts],
                             [("reasoning", "think"), ("content", "hello")])
            self.assertEqual(result.content, "hello")
            self.assertEqual(reports[0].output_parts, ())
        for interrupted in (False, True):
            with self.subTest(interrupted=interrupted):
                data = event_stream(frames, done=not interrupted)
                with ProtocolDouble([Response(200, data, {"Content-Type": "text/event-stream"},
                                              interrupt=interrupted)]) as server:
                    run_with_transport(server, run, interrupted)

    def test_reasoning_survives_callback_failure_but_not_in_sink_evidence(self):
        wire = event_stream([chunk({"role": "assistant", "reasoning_content": "private thought"})])

        async def run(transport):
            from execit import CallbackError
            request = adapter_request("hello")
            reports = []
            def callback(_):
                raise ValueError("synthetic callback failure")
            handle = make_execution(request, transport, stream=True, on_event=callback, sink=reports.append)
            with self.assertRaises(CallbackError):
                await handle.run()
            self.assertEqual([(p.kind, p.text) for p in handle.report.output_parts],
                             [("reasoning", "private thought")])
            self.assertEqual(reports[0].output_parts, ())
            self.assertNotIn("private thought", repr(reports[0]))
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_interrupted_stream_retains_observed_text_and_usage(self):
        frames = [
            chunk({"role": "assistant", "content": "partial"}),
            usage_chunk({"prompt_tokens": 3, "completion_tokens": 0, "total_tokens": 3}),
        ]
        wire = event_stream(frames, done=False)

        async def run(transport):
            from execit import TerminalEvent
            events = []
            request = adapter_request()
            handle = make_execution(request, transport, stream=True, on_event=events.append)
            result = await handle.run()
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.content, "partial")
            self.assertEqual(result.attempts[0].input_tokens, 3)
            self.assertEqual(result.attempts[0].output_tokens, 0)
            self.assertEqual(result.failure.detail, "connection")
            self.assertEqual(result.failure.transport_phase, "read")
            self.assertEqual(result.attempts[0].stream_state, "interrupted")
            self.assertEqual(result.attempts[0].reported_model, "reported-model")
            self.assertEqual(result.attempts[0].response_id, "response-1")
            terminal = [event for event in events if isinstance(event, TerminalEvent)]
            self.assertEqual(len(terminal), 1)
            self.assertIs(terminal[0].result, result)
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"}, interrupt=True)]) as server:
            run_with_transport(server, run)

    def test_cancelled_stream_retains_observations_before_propagating(self):
        frames = [
            chunk({"role": "assistant", "content": "first"}),
            usage_chunk({"prompt_tokens": 3, "completion_tokens": 0, "total_tokens": 3}),
            chunk({"content": "second"}),
        ]
        wire = event_stream(frames, done=False)

        async def run(transport):
            observed = asyncio.Event()
            async def callback(event):
                if event.text == "second":
                    observed.set()
            request = adapter_request()
            handle = make_execution(request, transport, stream=True, on_event=callback)
            task = asyncio.create_task(handle.run())
            await asyncio.wait_for(observed.wait(), 5)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(handle.report.content, "firstsecond")
            self.assertEqual(handle.report.attempts[0].input_tokens, 3)
            self.assertEqual(handle.report.attempts[0].output_tokens, 0)
            self.assertEqual(handle.report.attempts[0].stream_state, "interrupted")
            self.assertEqual(handle.report.input_token_completeness, "partial")
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"}, hold_after_body=True)]) as server:
            run_with_transport(server, run)

    def test_timed_out_stream_retains_observations(self):
        frames = [
            chunk({"role": "assistant", "content": "partial"}),
            usage_chunk({"prompt_tokens": 3, "completion_tokens": 0, "total_tokens": 3}),
            chunk({"content": " output"}),
        ]
        wire = event_stream(frames, done=False)

        async def run(transport):
            import execit._openai
            request = adapter_request(timeout=1)
            handle = make_execution(request, transport, stream=True)
            result = await handle.run()
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.failure.message, "Execution timed out")
            self.assertEqual(result.content, "partial output")
            self.assertEqual(result.attempts[0].input_tokens, 3)
            self.assertEqual(result.attempts[0].stream_state, "interrupted")
            self.assertEqual(result.input_token_completeness, "partial")
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"}, hold_after_body=True)]) as server:
            run_with_transport(server, run)

    def test_conflicting_usage_frames_are_preserved_without_selecting_a_count(self):
        def usage_frame(count):
            return usage_chunk({"prompt_tokens": count, "completion_tokens": 1, "total_tokens": count + 1})
        first = chunk({"role": "assistant", "content": "hello"})
        wire = event_stream((first, usage_frame(5), usage_frame(3)))

        async def run(transport):
            request = adapter_request()
            result = await make_execution(request, transport, stream=True).run()
            attempt = result.attempts[0]
            self.assertEqual(attempt.usage_observations, ((5, 1, 6), (3, 1, 4)))
            self.assertIsNone(attempt.input_tokens)
            self.assertEqual(attempt.output_tokens, 1)
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_differing_increasing_usage_frames_are_not_assumed_cumulative(self):
        from execit._openai import _latest_counters
        self.assertEqual(_latest_counters(((3, 1, 4), (5, 1, 6))), (None, 1, None))

    def test_stream_callback_failure_is_sanitized_and_retains_report(self):
        wire = event_stream([chunk({"role": "assistant", "content": "hello"})])

        async def run(transport):
            from execit import CallbackError
            request = adapter_request()
            def callback(event):
                raise ValueError("callback secret")
            handle = make_execution(request, transport, stream=True, on_event=callback)
            with self.assertRaises(CallbackError) as caught:
                await handle.run()
            self.assertIsNone(caught.exception.__context__)
            self.assertNotIn("callback secret", "".join(traceback.format_exception(caught.exception)))
            self.assertEqual(handle.report.failure.category, "callback")
            self.assertEqual(len(handle.report.attempts), 1)
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_async_callback_failure_is_sanitized_and_retains_report(self):
        wire = event_stream([chunk({"role": "assistant", "content": "hello"})])

        async def run(transport):
            from execit import CallbackError
            request = adapter_request()
            async def callback(event):
                await asyncio.sleep(0)
                raise ValueError("async callback secret")
            handle = make_execution(request, transport, stream=True, on_event=callback)
            with self.assertRaises(CallbackError) as caught:
                await handle.run()
            self.assertIsNone(caught.exception.__context__)
            self.assertNotIn("async callback secret", "".join(traceback.format_exception(caught.exception)))
            self.assertEqual(handle.report.failure.category, "callback")
            self.assertEqual(handle.report.content, "hello")
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_sink_timeout_does_not_replace_callback_failure(self):
        wire = event_stream([chunk({"role": "assistant", "content": "hello"})])

        async def run(transport):
            from execit import CallbackError
            def callback(event):
                raise ValueError("callback secret")
            async def sink(report):
                await asyncio.Event().wait()
            request = adapter_request(cleanup_timeout=0.05)
            handle = make_execution(request, transport, stream=True, on_event=callback, sink=sink)
            with self.assertRaises(CallbackError) as caught:
                await handle.run()
            self.assertIsNone(caught.exception.__context__)
            self.assertNotIn("callback secret", "".join(traceback.format_exception(caught.exception)))
            self.assertEqual(handle.report.failure.category, "callback")
            self.assertEqual(handle.sink_state, "timed_out")
            self.assertTrue(handle.cleanup_incomplete)
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_terminal_callback_failure_retains_sanitized_report_before_sink(self):
        wire = event_stream([chunk({"role": "assistant", "content": "hello"})])

        async def run(transport):
            from execit import CallbackError
            reports, seen = [], []
            request = adapter_request()
            def callback(event):
                seen.append(event.kind)
                if event.kind == "terminal":
                    raise ValueError("terminal callback secret")
            handle = make_execution(request, transport, stream=True, on_event=callback, sink=reports.append)
            with self.assertRaises(CallbackError) as caught:
                await handle.run()
            self.assertIsNone(caught.exception.__context__)
            self.assertNotIn("terminal callback secret", "".join(traceback.format_exception(caught.exception)))
            self.assertEqual(seen.count("terminal"), 1)
            self.assertEqual(handle.report.status, "failed")
            self.assertEqual(handle.report.failure.category, "callback")
            self.assertEqual(handle.report.attempts[0].outcome, "completed")
            self.assertEqual(len(reports), 1)
            self.assertEqual(reports[0].failure, handle.report.failure)
            self.assertIsNone(reports[0].content)
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_blocked_terminal_callback_obeys_execution_deadline(self):
        import execit._openai
        wire = event_stream([chunk({"role": "assistant", "content": "hello"})])
        entered, release = Event(), Event()
        def callback(event):
            if event.kind == "terminal":
                entered.set()
                release.wait(3)
        async def run(transport):
            request = adapter_request(timeout=1, cleanup_timeout=0.05)
            handle = make_execution(request, transport, stream=True, on_event=callback)
            try:
                result = await handle.run()
                self.assertTrue(entered.is_set())
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.failure.detail, "timeout")
                self.assertEqual(result.attempts[0].outcome, "completed")
                self.assertTrue(handle.cleanup_incomplete)
            finally:
                release.set()
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_cancellation_during_terminal_callback_retains_report(self):
        wire = event_stream([chunk({"role": "assistant", "content": "hello"})])

        async def run(transport):
            entered = asyncio.Event()
            async def callback(event):
                if event.kind == "terminal":
                    entered.set()
                    await asyncio.Event().wait()
            request = adapter_request(cleanup_timeout=0.1)
            handle = make_execution(request, transport, stream=True, on_event=callback)
            task = asyncio.create_task(handle.run())
            await asyncio.wait_for(entered.wait(), 5)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(handle.report.status, "cancelled")
            self.assertEqual(handle.report.failure.phase, "callback")
            self.assertEqual(handle.report.attempts[0].outcome, "completed")
            self.assertEqual(handle.report.content, "hello")
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_blocking_stream_callback_does_not_defeat_execution_deadline(self):
        import execit._openai  # Load the backend before the short deadline starts.
        wire = event_stream([chunk({"role": "assistant", "content": "partial"})])
        release = Event()
        entered = Event()
        def callback(event):
            entered.set()
            release.wait(2.5)
        async def run(transport):
            request = adapter_request(timeout=1, cleanup_timeout=0.05)
            handle = make_execution(request, transport, stream=True, on_event=callback)
            try:
                result = await handle.run()
                self.assertTrue(entered.is_set())
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.failure.detail, "timeout")
                self.assertEqual(result.content, "partial")
                self.assertTrue(handle.cleanup_incomplete)
            finally:
                release.set()
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_async_stream_callback_is_awaited_in_order(self):
        frames = [chunk({"role": "assistant", "content": "hello"}), chunk({"content": " world"})]
        wire = event_stream(frames)

        async def run(transport):
            events = []
            async def callback(event):
                if event.kind == "terminal":
                    return
                events.append(("start", event.text))
                await asyncio.sleep(0.01)
                events.append(("end", event.text))
            request = adapter_request()
            handle = make_execution(request, transport, stream=True, on_event=callback)
            result = await handle.run()
            self.assertEqual(result.status, "completed")
            self.assertEqual(events, [("start", "hello"), ("end", "hello"),
                                      ("start", " world"), ("end", " world")])
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_cancellation_during_blocked_callback_retains_partial_report(self):
        wire = event_stream([chunk({"role": "assistant", "content": "partial"})])
        entered, release = Event(), Event()
        def callback(event):
            entered.set()
            release.wait(3)
        async def run(transport):
            request = adapter_request(cleanup_timeout=0.05)
            handle = make_execution(request, transport, stream=True, on_event=callback)
            try:
                task = asyncio.create_task(handle.run())
                self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertEqual(handle.report.status, "cancelled")
                self.assertEqual(handle.report.content, "partial")
                self.assertEqual([(part.kind, part.text) for part in handle.report.output_parts],
                                 [("content", "partial")])
                self.assertTrue(handle.cleanup_incomplete)
                self.assertEqual(len(server.requests), 1)
            finally:
                release.set()
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_cancellation_resistant_async_callback_retains_partial_report(self):
        wire = event_stream([chunk({"role": "assistant", "content": "partial"})])

        async def run(transport):
            entered, release = asyncio.Event(), asyncio.Event()
            async def callback(event):
                entered.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    await release.wait()
            request = adapter_request(cleanup_timeout=0.05)
            handle = make_execution(request, transport, stream=True, on_event=callback)
            try:
                task = asyncio.create_task(handle.run())
                await asyncio.wait_for(entered.wait(), 5)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 1)
                self.assertEqual(handle.report.status, "cancelled")
                self.assertEqual(handle.report.content, "partial")
                self.assertEqual(handle.report.attempts[0].stream_state, "interrupted")
                self.assertTrue(handle.cleanup_incomplete)
            finally:
                release.set()
                await asyncio.sleep(0)
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_stream_does_not_silently_discard_tool_calls(self):
        tool_call = {"index": 0, "id": "call-1", "type": "function",
                     "function": {"name": "tool", "arguments": "{}"}}
        frame = chunk({"role": "assistant", "tool_calls": [tool_call]})
        wire = event_stream([frame])

        async def run(transport):
            request = adapter_request()
            result = await make_execution(request, transport, stream=True).run()
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.failure.category, "unsupported")
        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"})]) as server:
            run_with_transport(server, run)

    def test_timeout_after_dispatch_retains_failed_attempt(self):
        async def run(transport):
            import execit._openai  # Exclude backend import from the dispatch scenario.
            request = adapter_request(timeout=1)
            handle = make_execution(request, transport)
            result = await handle.run()
            self.assertTrue(server.request_received.is_set())
            self.assertEqual(result.status, "failed")
            self.assertEqual(len(result.attempts), 1)
            self.assertEqual(result.attempts[0].outcome, "failed")
            self.assertIsNone(result.attempts[0].input_tokens)
        with ProtocolDouble([Response(200, completion(), hold=True)]) as server:
            run_with_transport(server, run)

    def test_sink_failure_does_not_replace_execution_timeout(self):
        import execit._openai
        def sink(report):
            raise ValueError("sink secret")
        async def run(transport):
            request = adapter_request(timeout=1, cleanup_timeout=0.5)
            handle = make_execution(request, transport, sink=sink)
            result = await handle.run()
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.failure.detail, "timeout")
            self.assertEqual(len(result.attempts), 1)
            self.assertEqual(handle.sink_state, "failed")
            self.assertNotIn("sink secret", repr(result))
        with ProtocolDouble([Response(200, completion(), hold=True)]) as server:
            run_with_transport(server, run)

    def test_timed_out_stream_delivers_retained_failure_as_terminal_event(self):
        import execit._openai
        from execit import TerminalEvent
        async def run(transport):
            events = []
            request = adapter_request(timeout=1, cleanup_timeout=0.5)
            handle = make_execution(request, transport, stream=True, on_event=events.append)
            result = await handle.run()
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.failure.detail, "timeout")
            terminal = [event for event in events if isinstance(event, TerminalEvent)]
            self.assertEqual(len(terminal), 1)
            self.assertIs(terminal[0].result, result)
        with ProtocolDouble([Response(200, completion(), hold=True)]) as server:
            run_with_transport(server, run)

    def test_cancellation_after_dispatch_propagates_with_report(self):
        async def run(transport):
            def failing_sink(report):
                raise ValueError("sink secret")
            request = adapter_request()
            handle = make_execution(request, transport, sink=failing_sink)
            task = asyncio.create_task(handle.run())
            self.assertTrue(await asyncio.to_thread(server.request_received.wait, 5))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(handle.report.status, "cancelled")
            self.assertEqual(handle.report.failure.category, "cancelled")
            self.assertEqual(len(handle.report.attempts), 1)
            self.assertEqual(handle.report.attempts[0].outcome, "cancelled")
            self.assertEqual(handle.report.backend.package, "pydantic-ai-slim")
            self.assertEqual(handle.sink_state, "failed")
            self.assertNotIn("sink secret", repr(handle.report))
        with ProtocolDouble([Response(200, completion(), hold=True)]) as server:
            run_with_transport(server, run)

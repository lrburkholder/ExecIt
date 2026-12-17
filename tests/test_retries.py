import asyncio
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
from threading import Thread
import unittest
from unittest.mock import patch

try:
    import execit._openai
    from support.bridge_transport import LoopbackTransport
except ModuleNotFoundError as exc:
    if exc.name not in ("httpx2", "pydantic_ai"):
        raise
    LoopbackTransport = None

from execit import Execution, Message, Request, Target
from support.chat_completions import chunk, event_stream
from support.protocol_double import ProtocolDouble, Response


def confined_transport(port, transport_class):
    import httpx2

    class ConfinedTransport(httpx2.AsyncBaseTransport):
        def __init__(self):
            self.inner = transport_class(retries=0, trust_env=False)

        async def handle_async_request(self, request):
            if str(request.url) != "https://api.openai.com/v1/chat/completions":
                raise AssertionError("Unexpected external destination")
            headers = [(key, value) for key, value in request.headers.multi_items() if key.lower() != "host"]
            headers.append(("host", f"127.0.0.1:{port}"))
            local = httpx2.Request(request.method, f"http://127.0.0.1:{port}/v1/chat/completions",
                                   headers=headers, stream=request.stream, extensions=request.extensions)
            return await self.inner.handle_async_request(local)

        async def aclose(self):
            await self.inner.aclose()

    return ConfinedTransport()


@unittest.skipUnless(LoopbackTransport, "The adapter dependencies are required")
class RetryTests(unittest.TestCase):
    def request(self, timeout=30):
        return Request("request", Target("openai", "requested-model"),
                       (Message("user", "hello"),), "credential", (), timeout=timeout)

    def test_backoff_that_cannot_fit_deadline_does_not_retry_early(self):
        async def run(server):
            transport = LoopbackTransport(server.url + "/v1", before_send_failures=1)
            handle = Execution(self.request(timeout=1), credential_resolver=lambda ref: "synthetic-key", _transport=transport)
            try:
                with patch("execit.execution.random.uniform", return_value=2):
                    result = await handle.run()
                self.assertEqual(result.status, "failed")
                self.assertEqual(len(result.attempts), 1)
                self.assertEqual(handle.backoff_delays, [])
                self.assertEqual(server.requests, [])
            finally:
                await transport.aclose()
        with ProtocolDouble([Response(200, {})]) as server:
            asyncio.run(run(server))

    def test_cancellation_during_backoff_preserves_only_actual_attempt(self):
        async def run(server):
            sleeping = asyncio.Event()
            async def sleep(delay):
                sleeping.set()
                await asyncio.Event().wait()
            transport = LoopbackTransport(server.url + "/v1", before_send_failures=1)
            handle = Execution(self.request(), credential_resolver=lambda ref: "synthetic-key", _transport=transport,
                               _sleep=sleep)
            try:
                task = asyncio.create_task(handle.run())
                await asyncio.wait_for(sleeping.wait(), 5)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertEqual(handle.report.status, "cancelled")
                self.assertEqual(handle.report.failure.phase, "retry")
                self.assertEqual(len(handle.report.attempts), 1)
                self.assertEqual(handle.report.attempts[0].outcome, "failed")
                self.assertEqual(server.requests, [])
            finally:
                await transport.aclose()
        with ProtocolDouble([Response(200, {})]) as server:
            asyncio.run(run(server))

    def test_cancelled_stream_after_retry_keeps_both_attempts_and_partial_evidence(self):
        frame = chunk({"role": "assistant", "content": "partial"}, response_id="response-2")
        frame["usage"] = {"prompt_tokens": 3, "completion_tokens": 0, "total_tokens": 3}
        wire = event_stream([frame], done=False)

        async def run(server):
            received = asyncio.Event()
            events, reports, resolved = [], [], []

            async def callback(event):
                events.append(event.kind)
                received.set()
                await asyncio.Event().wait()

            def resolve(reference):
                resolved.append(reference)
                return "synthetic-key"

            async with LoopbackTransport(server.url + "/v1", before_send_failures=1) as transport:
                handle = Execution(self.request(), credential_resolver=resolve, stream=True,
                                   on_event=callback, sink=reports.append, _transport=transport)
                task = asyncio.create_task(handle.run())
                await asyncio.wait_for(received.wait(), 5)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertEqual(len(transport.urls), 2)
            self.assertEqual(len(server.requests), 1)
            self.assertEqual(resolved, ["credential"])
            self.assertEqual(events, ["content"])
            result = handle.report
            self.assertEqual(result.failure.phase, "provider")
            self.assertEqual(result.content, "partial")
            self.assertEqual([(a.ordinal, a.outcome) for a in result.attempts],
                             [(1, "failed"), (2, "cancelled")])
            second = result.attempts[1]
            self.assertEqual(second.stream_state, "interrupted")
            self.assertEqual(second.identity_observations, (("reported-model", "response-2"),))
            self.assertEqual(second.usage_observations, ((3, 0, 3),))
            self.assertEqual(result.output_usage.included_attempts, (2,))
            self.assertEqual(reports, [replace(result, content=None, output_parts=())])

        with ProtocolDouble([Response(200, wire, {"Content-Type": "text/event-stream"},
                                      hold_after_body=True)]) as server:
            asyncio.run(run(server))

    def test_retry_after_response_does_not_prove_non_execution(self):
        async def run(server):
            transport = LoopbackTransport(server.url + "/v1")
            handle = Execution(self.request(), credential_resolver=lambda ref: "synthetic-key", _transport=transport)
            try:
                result = await handle.run()
                self.assertEqual(result.status, "failed")
                self.assertEqual(len(result.attempts), 1)
                self.assertEqual(handle.backoff_delays, [])
                self.assertEqual(len(server.requests), 1)
            finally:
                await transport.aclose()
        with ProtocolDouble([Response(429, {"error": {"message": "rate limited"}}, {"Retry-After": "1"}),
                             Response(200, {})]) as server:
            asyncio.run(run(server))

    def test_refused_loopback_connection_reports_phase_without_replay(self):
        async def run(port):
            transport = LoopbackTransport(f"http://127.0.0.1:{port}/v1")
            handle = Execution(self.request(), credential_resolver=lambda ref: "synthetic-key", _transport=transport)
            try:
                result = await handle.run()
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.failure.detail, "connection")
                self.assertEqual(result.failure.transport_phase, "connect")
                self.assertEqual(len(result.attempts), 1)
                self.assertEqual(handle.backoff_delays, [])
                self.assertNotIn("synthetic-key", repr(result))
            finally:
                await transport.aclose()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            asyncio.run(run(sock.getsockname()[1]))

    def test_owned_transport_retries_qualified_refused_connection(self):
        import httpx2
        original_transport = httpx2.AsyncHTTPTransport

        async def run(port, allowance):
            async def no_wait(delay):
                return None
            handle = Execution(replace(self.request(), retry_allowance=allowance),
                               credential_resolver=lambda ref: "synthetic-key", _sleep=no_wait)
            with patch("execit._openai.httpx2.AsyncHTTPTransport",
                       side_effect=lambda **kwargs: confined_transport(port, original_transport)):
                result = await handle.run()
            self.assertEqual(result.status, "failed")
            self.assertEqual([attempt.ordinal for attempt in result.attempts], list(range(1, allowance + 2)))
            self.assertTrue(all(attempt.failure.transport_phase == "connect" for attempt in result.attempts))
            self.assertTrue(all(attempt.failure.retryability == "yes" for attempt in result.attempts))
            self.assertEqual(len(handle.backoff_delays), allowance)
            self.assertTrue(all(attempt.input_tokens is None for attempt in result.attempts))
            self.assertNotIn("synthetic-key", repr(result))

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            for allowance in (0, 1):
                with self.subTest(allowance=allowance):
                    asyncio.run(run(sock.getsockname()[1], allowance))

    def test_only_the_qualified_connect_failure_is_eligible(self):
        from pydantic_ai.exceptions import ModelConnectionError, ModelTimeoutError
        from execit._openai import _qualified_connect_failure
        connect = ModelConnectionError("model", "synthetic-secret", phase="connect")
        with patch("execit._openai.version", side_effect=lambda name: {
                "openai": "3.65.0", "httpx2": "2.18.0", "httpcore2": "2.18.0"}[name]):
            def eligible(exc=connect, **changes):
                options = dict(owned_transport=True, streamed=None, backend_version="2.79.0")
                options.update(changes)
                return _qualified_connect_failure(exc, **options)
            self.assertTrue(eligible())
            self.assertFalse(eligible(owned_transport=False))
            self.assertFalse(eligible(streamed=object()))
            self.assertFalse(eligible(backend_version="other"))
            self.assertFalse(eligible(ModelConnectionError("model", "message", phase="read")))
            self.assertFalse(eligible(ModelConnectionError("model", "message", phase="connect", in_stream=True)))
            self.assertFalse(eligible(ModelTimeoutError("model", "message", phase="connect")))
        with patch("execit._openai.version", return_value="unsupported"):
            self.assertFalse(_qualified_connect_failure(connect, owned_transport=True, streamed=None,
                                                         backend_version="2.79.0"))

    def test_refused_connection_can_retry_once_to_a_successful_response(self):
        import httpx2
        original_transport = httpx2.AsyncHTTPTransport
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                requests.append(json.loads(body))
                payload = {"id": "response-1", "object": "chat.completion", "created": 123,
                           "model": "reported-model", "choices": [{"index": 0,
                           "message": {"role": "assistant", "content": "hello"}, "finish_reason": "stop"}],
                           "usage": {"prompt_tokens": 0, "completion_tokens": 2, "total_tokens": 2}}
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler, bind_and_activate=False)
        server.server_bind()
        port = server.server_address[1]
        thread = Thread(target=server.serve_forever, daemon=True)

        async def run():
            async def start_server(delay):
                server.server_activate()
                thread.start()
            handle = Execution(self.request(), credential_resolver=lambda ref: "synthetic-key", _sleep=start_server)
            with patch("execit._openai.httpx2.AsyncHTTPTransport",
                       side_effect=lambda **kwargs: confined_transport(port, original_transport)):
                return await handle.run()

        try:
            result = asyncio.run(run())
            self.assertEqual(result.status, "completed")
            self.assertEqual([attempt.outcome for attempt in result.attempts], ["failed", "completed"])
            self.assertEqual(result.attempts[0].failure.transport_phase, "connect")
            self.assertIsNone(result.attempts[0].input_tokens)
            self.assertEqual(result.attempts[1].input_tokens, 0)
            self.assertEqual(result.input_usage.value, 0)
            self.assertEqual(result.input_usage.completeness, "partial")
            self.assertEqual(result.input_usage.included_attempts, (2,))
            self.assertEqual(len(requests), 1)
        finally:
            if thread.is_alive():
                server.shutdown()
                thread.join()
            server.server_close()

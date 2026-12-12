import asyncio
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
from support.protocol_double import ProtocolDouble, Response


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
                self.assertEqual(len(handle.report.attempts), 1)
                self.assertEqual(handle.report.attempts[0].outcome, "failed")
                self.assertEqual(server.requests, [])
            finally:
                await transport.aclose()
        with ProtocolDouble([Response(200, {})]) as server:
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

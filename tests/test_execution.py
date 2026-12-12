import asyncio
import unittest
from dataclasses import dataclass
from unittest.mock import AsyncMock, patch

from execit import Execution, Message, Request, Target


def make_request(**changes):
    values = dict(request_id="request-1", target=Target("openai", "model"),
                  messages=(Message("user", "hello"),), credential="key-ref", constraints=())
    values.update(changes)
    return Request(**values)


class ExecutionTests(unittest.TestCase):
    def test_preflight_failure_is_retained_before_sink_and_no_credentials_resolved(self):
        resolved, delivered = [], []
        async def run():
            handle = Execution(make_request(constraints=("unsupported",)),
                               credential_resolver=lambda ref: resolved.append(ref),
                               sink=lambda report: delivered.append((handle.report, report)))
            self.assertIsNone(handle.report)
            result = await handle.run()
            self.assertIs(result, handle.report)
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.failure.category, "constraint")
            self.assertEqual(result.attempts, ())
            self.assertEqual(result.request_id, "request-1")
            self.assertNotEqual(result.report_id, result.request_id)
            self.assertEqual(delivered, [(result, result)])
            self.assertEqual(resolved, [])
        asyncio.run(run())

    def test_sink_failure_does_not_replace_report(self):
        def sink(report):
            raise ValueError("secret")
        async def run():
            handle = Execution(make_request(credential=None), credential_resolver=lambda ref: None, sink=sink)
            result = await handle.run()
            self.assertIs(result, handle.report)
            self.assertEqual(handle.sink_state, "failed")
            self.assertNotIn("secret", repr(result))
        asyncio.run(run())

    def test_sink_ignoring_cancellation_does_not_block_cleanup_budget(self):
        async def run():
            release = asyncio.Event()
            async def sink(report):
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    await release.wait()
            handle = Execution(make_request(credential=None, cleanup_timeout=0.02),
                               credential_resolver=lambda ref: None, sink=sink)
            try:
                result = await asyncio.wait_for(handle.run(), timeout=0.5)
                self.assertEqual(result.status, "failed")
                self.assertEqual(handle.sink_state, "timed_out")
                self.assertTrue(handle.cleanup_incomplete)
            finally:
                release.set()
                await asyncio.sleep(0)
        asyncio.run(run())

    def test_invalid_cleanup_budget_does_not_break_failure_delivery(self):
        async def run():
            delivered = []
            handle = Execution(make_request(cleanup_timeout=10 ** 1000),
                               credential_resolver=lambda ref: None, sink=delivered.append)
            result = await handle.run()
            self.assertEqual(result.failure.category, "configuration")
            self.assertEqual(handle.sink_state, "delivered")
            self.assertEqual(delivered, [result])
        asyncio.run(run())

    def test_adapter_ignoring_cancellation_does_not_block_cleanup_budget(self):
        async def run():
            release = asyncio.Event()
            async def adapter(request, credential, transport, on_attempt, stream, on_event, on_interrupted):
                from datetime import datetime, timezone
                on_attempt(datetime.now(timezone.utc))
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    await release.wait()
                    raise
            handle = Execution(make_request(timeout=0.02, cleanup_timeout=0.02),
                               credential_resolver=lambda ref: "secret")
            try:
                with patch("execit.execution._run_adapter", new=adapter):
                    result = await asyncio.wait_for(handle.run(), timeout=0.5)
                self.assertEqual(result.status, "failed")
                self.assertEqual(len(result.attempts), 1)
                self.assertTrue(handle.cleanup_incomplete)
            finally:
                release.set()
                await asyncio.sleep(0)
        asyncio.run(run())

    def test_abandoned_adapter_cannot_deliver_events_after_timeout(self):
        async def run():
            release = asyncio.Event()
            finished = asyncio.Event()
            delivered = []
            async def adapter(request, credential, transport, on_attempt, stream, on_event, on_interrupted):
                from datetime import datetime, timezone
                on_attempt(datetime.now(timezone.utc))
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    await release.wait()
                    on_event("late")
                    finished.set()
                    raise
            handle = Execution(make_request(timeout=0.02, cleanup_timeout=0.02),
                               credential_resolver=lambda ref: "secret", stream=True, on_event=delivered.append)
            try:
                with patch("execit.execution._run_adapter", new=adapter):
                    result = await handle.run()
                self.assertEqual(result.status, "failed")
                release.set()
                await asyncio.wait_for(finished.wait(), 1)
                self.assertEqual(delivered, [])
            finally:
                release.set()
        asyncio.run(run())

    def test_handle_cannot_be_run_twice(self):
        async def run():
            handle = Execution(make_request(credential=None), credential_resolver=lambda ref: None)
            await handle.run()
            with self.assertRaises(RuntimeError):
                await handle.run()
        asyncio.run(run())

    def test_missing_or_failed_credential_resolution_is_sanitized(self):
        for resolver in (lambda ref: None, lambda ref: ""):
            with self.subTest(resolver=resolver):
                async def run():
                    handle = Execution(make_request(), credential_resolver=resolver)
                    result = await handle.run()
                    self.assertEqual(result.failure.category, "configuration")
                    self.assertEqual(result.attempts, ())
                asyncio.run(run())

        def broken(ref):
            raise ValueError("resolver-secret")
        async def run_broken():
            handle = Execution(make_request(), credential_resolver=broken)
            result = await handle.run()
            self.assertEqual(result.failure.category, "configuration")
            self.assertNotIn("resolver-secret", repr(result))
        asyncio.run(run_broken())

    def test_credential_is_resolved_once_after_preflight(self):
        refs = []
        def resolve(ref):
            refs.append(ref)
            return "secret"
        @dataclass(frozen=True)
        class FakeResult:
            status: str = "completed"
            failure: object = None
            attempts: tuple = ()
            content: object = None
            reported_model: object = None
            response_id: object = None
            before_send: bool = False
        async def run():
            fake = FakeResult()
            with patch("execit.execution._run_adapter", new=AsyncMock(return_value=fake)):
                result = await Execution(make_request(), credential_resolver=resolve).run()
            self.assertEqual(result.status, "completed")
            self.assertNotIn("secret", repr(result))
        asyncio.run(run())
        self.assertEqual(refs, ["key-ref"])

    def test_rejected_endpoint_secrets_are_not_retained_in_evidence(self):
        async def run():
            target = Target("openai", "model", "https://user:secret@example.invalid/v1?key=secret")
            report = await Execution(make_request(target=target), credential_resolver=lambda ref: None).run()
            self.assertNotIn("secret", repr(report))
            self.assertEqual(report.failure.category, "unsupported")
        asyncio.run(run())

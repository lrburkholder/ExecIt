import asyncio
import builtins
import unittest
from threading import Event
from dataclasses import dataclass
from unittest.mock import AsyncMock, patch

from execit import Attempt, Constraint, Execution, StreamEvent, Target
from support.execution_fixtures import make_request


class ExecutionTests(unittest.TestCase):
    def test_public_evidence_and_event_types_do_not_require_backend_import(self):
        self.assertEqual(StreamEvent("content", "hello").text, "hello")
        self.assertEqual(Attempt.__module__, "execit.evidence")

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
            self.assertIsNone(result.backend)
            self.assertEqual(result.request_id, "request-1")
            self.assertNotEqual(result.report_id, result.request_id)
            self.assertEqual(delivered, [(result, result)])
            self.assertEqual(resolved, [])
        asyncio.run(run())

    def test_stream_deadline_does_not_mask_constraint_rejection(self):
        events = []
        handle = Execution(make_request(timeout=1e-12, constraints=(Constraint.ZERO_COST,)),
                           credential_resolver=lambda ref: None, stream=True, on_event=events.append)
        result = asyncio.run(handle.run())
        self.assertEqual(result.failure.category, "constraint")
        self.assertEqual(result.failure.detail, "zero_cost_unverified")
        self.assertEqual(result.attempts, ())
        self.assertIs(events[0].result, result)

    def test_stream_preflight_with_invalid_timeout_retains_configuration_failure(self):
        async def run():
            from execit import TerminalEvent
            events, resolved = [], []
            handle = Execution(make_request(timeout=0), credential_resolver=lambda ref: resolved.append(ref),
                               stream=True, on_event=events.append)
            result = await handle.run()
            self.assertEqual(result.failure.category, "configuration")
            self.assertEqual(result.failure.phase, "preflight")
            self.assertEqual(result.attempts, ())
            self.assertEqual(resolved, [])
            self.assertEqual(len(events), 1)
            self.assertIsInstance(events[0], TerminalEvent)
            self.assertIs(events[0].result, result)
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

    def test_sink_cancelling_itself_is_a_delivery_failure(self):
        async def sink(report):
            raise asyncio.CancelledError

        handle = Execution(make_request(credential=None), sink=sink)
        result = asyncio.run(handle.run())
        self.assertIs(result, handle.report)
        self.assertEqual(result.failure.phase, "preflight")
        self.assertEqual(handle.sink_state, "failed")
        self.assertFalse(handle.cleanup_incomplete)

    def test_cancellation_during_sink_preserves_the_retained_outcome(self):
        async def run():
            entered = asyncio.Event()

            async def sink(report):
                entered.set()
                await asyncio.Event().wait()

            handle = Execution(make_request(credential=None), sink=sink)
            task = asyncio.create_task(handle.run())
            await asyncio.wait_for(entered.wait(), 1)
            retained = handle.report
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertIs(handle.report, retained)
            self.assertEqual(retained.failure.phase, "preflight")
            self.assertEqual(handle.sink_state, "cancelled")
            self.assertTrue(handle.cleanup_incomplete)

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
            async def adapter(request, credential, transport, on_attempt, stream, on_event, on_interrupted, import_finished):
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

    def test_cancellation_during_resolution_delivers_evidence_without_dispatch(self):
        async def run():
            entered = asyncio.Event()
            events, reports = [], []

            async def resolve(reference):
                entered.set()
                await asyncio.Event().wait()

            handle = Execution(make_request(), credential_resolver=resolve, stream=True,
                               on_event=events.append, sink=reports.append)
            with patch("execit.execution._run_adapter", new=AsyncMock()) as adapter:
                task = asyncio.create_task(handle.run())
                await asyncio.wait_for(entered.wait(), 1)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                adapter.assert_not_awaited()
            self.assertEqual(handle.report.status, "cancelled")
            self.assertEqual(handle.report.failure.phase, "credential")
            self.assertEqual(handle.report.attempts, ())
            self.assertEqual(events, [])
            self.assertEqual(reports, [handle.report])
            self.assertFalse(handle.cleanup_incomplete)

        asyncio.run(run())

    def test_resolver_ignoring_cancellation_obeys_cleanup_budget(self):
        async def run():
            release = asyncio.Event()
            finished = asyncio.Event()
            async def resolver(reference):
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    await release.wait()
                    finished.set()
                    return "secret"
            handle = Execution(make_request(timeout=0.02, cleanup_timeout=0.02), credential_resolver=resolver)
            try:
                with patch("execit.execution._run_adapter", new=AsyncMock()) as adapter:
                    result = await asyncio.wait_for(handle.run(), timeout=0.5)
                    self.assertEqual(result.status, "failed")
                    self.assertEqual(result.failure.message, "Execution timed out")
                    self.assertEqual(result.attempts, ())
                    self.assertTrue(handle.cleanup_incomplete)
                    release.set()
                    await asyncio.wait_for(finished.wait(), 0.5)
                    await asyncio.sleep(0)
                    adapter.assert_not_awaited()
            finally:
                release.set()
                await asyncio.sleep(0)
        asyncio.run(run())

    def test_timed_out_sync_resolver_reports_incomplete_cleanup(self):
        release = Event()
        def resolver(reference):
            release.wait(2)
            return "secret"
        async def run():
            handle = Execution(make_request(timeout=0.05, cleanup_timeout=0.05), credential_resolver=resolver)
            try:
                result = await handle.run()
                self.assertEqual(result.status, "failed")
                self.assertTrue(handle.cleanup_incomplete)
            finally:
                release.set()
        asyncio.run(run())

    def test_abandoned_adapter_cannot_deliver_events_after_timeout(self):
        async def run():
            release = asyncio.Event()
            finished = asyncio.Event()
            delivered = []
            async def adapter(request, credential, transport, on_attempt, stream, on_event, on_interrupted, import_finished):
                from datetime import datetime, timezone
                on_attempt(datetime.now(timezone.utc))
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    await release.wait()
                    await on_event("late")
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
        for resolver in (None, lambda ref: None, lambda ref: ""):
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

    def test_unexpected_adapter_failure_preserves_initiated_attempt(self):
        async def run():
            from datetime import datetime, timezone
            async def adapter(request, credential, transport, on_attempt, stream, on_event, on_interrupted, import_finished):
                on_attempt(datetime.now(timezone.utc))
                raise RuntimeError("adapter secret")
            handle = Execution(make_request(), credential_resolver=lambda ref: "secret")
            with patch("execit.execution._run_adapter", new=adapter):
                result = await handle.run()
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.failure.category, "provider")
            self.assertEqual(result.failure.phase, "provider")
            self.assertEqual(len(result.attempts), 1)
            self.assertEqual(result.attempts[0].outcome, "failed")
            self.assertNotIn("adapter secret", repr(result))
        asyncio.run(run())

    def test_backend_import_failure_is_not_a_credential_failure(self):
        async def run():
            async def adapter(*args):
                raise ModuleNotFoundError("backend secret")
            handle = Execution(make_request(), credential_resolver=lambda ref: "secret")
            with patch("execit.execution._run_adapter", new=adapter):
                result = await handle.run()
            self.assertEqual(result.failure.category, "configuration")
            self.assertEqual(result.failure.phase, "backend")
            self.assertEqual(result.attempts, ())
            self.assertNotIn("backend secret", repr(result))
        asyncio.run(run())

    def test_slow_backend_import_obeys_deadline_and_preserves_report(self):
        entered, release = Event(), Event()
        original_import = builtins.__import__
        def blocking_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "_openai" and level == 1 and globals and globals.get("__package__") == "execit":
                entered.set()
                release.wait(0.8)
                raise ImportError("synthetic import secret")
            return original_import(name, globals, locals, fromlist, level)
        async def run():
            handle = Execution(make_request(timeout=0.05, cleanup_timeout=0.05),
                               credential_resolver=lambda ref: "secret")
            try:
                with patch("builtins.__import__", new=blocking_import):
                    result = await handle.run()
                self.assertTrue(entered.is_set())
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.failure.detail, "timeout")
                self.assertEqual(result.failure.phase, "backend")
                self.assertEqual(result.attempts, ())
                self.assertTrue(handle.cleanup_incomplete)
                self.assertNotIn("synthetic import secret", repr(result))
            finally:
                release.set()
        asyncio.run(run())

    def test_cancellation_during_backend_import_retains_report_without_attempt(self):
        entered, release = Event(), Event()
        original_import = builtins.__import__
        def blocking_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "_openai" and level == 1 and globals and globals.get("__package__") == "execit":
                entered.set()
                release.wait(3)
                raise ImportError("synthetic import secret")
            return original_import(name, globals, locals, fromlist, level)
        async def run():
            handle = Execution(make_request(cleanup_timeout=0.05), credential_resolver=lambda ref: "secret")
            try:
                with patch("builtins.__import__", new=blocking_import):
                    task = asyncio.create_task(handle.run())
                    self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                self.assertEqual(handle.report.status, "cancelled")
                self.assertEqual(handle.report.failure.phase, "backend")
                self.assertEqual(handle.report.attempts, ())
                self.assertTrue(handle.cleanup_incomplete)
                self.assertNotIn("synthetic import secret", repr(handle.report))
            finally:
                release.set()
        asyncio.run(run())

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
            backend: object = None
            finish_reason: object = None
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

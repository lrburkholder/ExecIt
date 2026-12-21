import asyncio
import json
import unittest
from dataclasses import replace

import httpx2

from execit import (ContextLimit, CountKind, Execution, Generation, Message, ReasoningEffort,
                    Target, TokenCount, count_binding)
from support.chat_completions import chunk, completion, event_stream
from support.execution_fixtures import make_request
from execit._retry import BeforeSendFailure

PROVENANCE = 'a' * 64

class ContextAdmissionTests(unittest.TestCase):
    def execute(self, count, *, limit=100, reservation=20, margin=5, messages=None):
        calls, counted = [], []

        async def peer(http):
            calls.append(json.loads(http.content))
            return httpx2.Response(200, json=completion())

        async def counter(target, body):
            counted.append((target, json.loads(body)))
            if isinstance(count, Exception):
                raise count
            return replace(count, binding=count_binding(target, body))

        request = make_request(
            messages=messages or (Message('user', 'private prompt'),),
            generation=Generation(max_output_tokens=reservation), retry_allowance=2,
            context_limit=ContextLimit(limit, reservation, margin))
        handle = Execution(request, credential_resolver=lambda _: 'synthetic-key',
                           token_counter=counter, _transport=httpx2.MockTransport(peer))
        result = asyncio.run(handle.run())
        return handle, result, calls, counted

    def test_boundary_and_payload_binding(self):
        for tokens, admitted in ((74, True), (75, True), (76, False)):
            with self.subTest(tokens=tokens):
                handle, result, calls, counted = self.execute(TokenCount(CountKind.EXACT, tokens, PROVENANCE))
                self.assertEqual(result.status, 'completed' if admitted else 'failed')
                self.assertEqual(len(calls), int(admitted))
                self.assertEqual(len(result.attempts), int(admitted))
                self.assertEqual(result.preflight_tokens.value, tokens)
                self.assertEqual(handle.backoff_delays, [])
                if admitted:
                    self.assertEqual(counted[0][1], calls[0])
                else:
                    self.assertEqual(result.failure.detail, 'context_limit_exceeded')
                    self.assertIsNone(result.input_usage.value)
                    self.assertIsNone(result.cost_evidence.amount)

    def test_unqualified_counts_and_errors_fail_closed_without_leaks(self):
        for count in (TokenCount(CountKind.ESTIMATED, 1), TokenCount(CountKind.UNAVAILABLE, None),
                      ValueError('private prompt synthetic-key')):
            with self.subTest(count=count):
                _, result, calls, _ = self.execute(count)
                self.assertEqual(result.failure.detail, 'context_count_unavailable')
                self.assertEqual(result.attempts, ())
                self.assertEqual(calls, [])
                self.assertNotIn('private prompt', repr(result))
                self.assertNotIn('synthetic-key', repr(result))

    def test_conservative_bound_is_accepted(self):
        _, result, calls, _ = self.execute(TokenCount(CountKind.CONSERVATIVE, 75, PROVENANCE))
        self.assertEqual(result.status, 'completed')
        self.assertEqual(len(calls), 1)

    def test_missing_counter_or_reservation_rejected(self):
        for generation, counter in ((Generation(max_output_tokens=20), None),
                                    (Generation(max_output_tokens=19), lambda *_: None)):
            req = make_request(generation=generation, context_limit=ContextLimit(100, 20, 5))
            result = asyncio.run(Execution(req, token_counter=counter).run())
            self.assertEqual(result.failure.category, 'constraint')
            self.assertEqual(result.attempts, ())
            if counter is None:
                self.assertEqual(result.preflight_tokens.kind, CountKind.UNAVAILABLE)

    def test_invalid_policies_and_missing_provenance_fail_closed(self):
        for policy in (ContextLimit(True, 20, 0), ContextLimit(100, 20, -1),
                       ContextLimit(0, 20, 0), ContextLimit(100, True, 0)):
            req = make_request(generation=Generation(max_output_tokens=20), context_limit=policy)
            result = asyncio.run(Execution(req).run())
            self.assertEqual(result.failure.detail, 'context_policy_invalid')
            self.assertEqual(result.attempts, ())
        _, result, calls, _ = self.execute(TokenCount(CountKind.EXACT, 1))
        self.assertEqual(result.failure.detail, 'context_count_unavailable')
        self.assertEqual(calls, [])

    def test_count_must_be_bound_to_the_current_prepared_request(self):
        for changed in ('body', 'model'):
            async def run():
                async def stale_counter(target, body):
                    other_target = Target(target.provider, 'other-model', target.endpoint)
                    binding = count_binding(other_target if changed == 'model' else target,
                                            body + b' ' if changed == 'body' else body)
                    return TokenCount(CountKind.EXACT, 1, PROVENANCE, binding)
                request = make_request(generation=Generation(max_output_tokens=20),
                                       context_limit=ContextLimit(100, 20, 0))
                return await Execution(request, credential_resolver=lambda _: 'key',
                                       token_counter=stale_counter).run()
            result = asyncio.run(run())
            self.assertEqual(result.failure.detail, 'context_count_unavailable')
            self.assertEqual(result.preflight_tokens.kind, CountKind.UNAVAILABLE)
            self.assertEqual(result.attempts, ())

    def test_optional_estimate_is_not_admission_and_error_is_unavailable(self):
        for value in (TokenCount(CountKind.ESTIMATED, 1000), ValueError('private prompt')):
            async def run():
                async def counter(target, body):
                    if isinstance(value, Exception):
                        raise value
                    return value
                transport = httpx2.MockTransport(lambda _: httpx2.Response(200, json=completion()))
                return await Execution(make_request(), token_counter=counter,
                                       credential_resolver=lambda _: 'key', _transport=transport).run()
            result = asyncio.run(run())
            self.assertEqual(result.status, 'completed')
            self.assertEqual(result.preflight_tokens.kind,
                             CountKind.UNAVAILABLE if isinstance(value, Exception) else CountKind.ESTIMATED)
            self.assertEqual(result.preflight_tokens.source, 'caller_counter')
            self.assertNotIn('private prompt', repr(result))

    def test_optional_exact_count_requires_qualified_request_binding(self):
        for kind in (CountKind.EXACT, CountKind.CONSERVATIVE):
            for defect in ('stale_binding', 'missing_provenance'):
                with self.subTest(kind=kind, defect=defect):
                    async def run():
                        async def counter(target, body):
                            binding = count_binding(target, body + b' ' if defect == 'stale_binding' else body)
                            provenance = None if defect == 'missing_provenance' else PROVENANCE
                            return TokenCount(kind, 1, provenance, binding)
                        transport = httpx2.MockTransport(lambda _: httpx2.Response(200, json=completion()))
                        return await Execution(make_request(), token_counter=counter,
                                               credential_resolver=lambda _: 'key', _transport=transport).run()
                    result = asyncio.run(run())
                    self.assertEqual(result.status, 'completed')
                    self.assertEqual(result.preflight_tokens.kind, CountKind.UNAVAILABLE)
                    self.assertIsNone(result.preflight_tokens.value)

    def test_stream_and_multimessage_unicode_match_dispatched_body(self):
        async def run():
            captured, sent = [], []
            async def counter(target, body):
                captured.append(json.loads(body))
                return TokenCount(CountKind.EXACT, 10, PROVENANCE, count_binding(target, body))
            async def peer(http):
                sent.append(json.loads(http.content))
                frames = [chunk({'content': 'ok'}), chunk({}, finish_reason='stop')]
                return httpx2.Response(200, headers={'content-type': 'text/event-stream'},
                                       content=event_stream(frames))
            request = make_request(messages=(Message('system', 'guide'), Message('user', '猫 🌍')),
                                   generation=Generation(max_output_tokens=20),
                                   context_limit=ContextLimit(100, 20, 0))
            result = await Execution(request, credential_resolver=lambda _: 'key', token_counter=counter,
                                     _transport=httpx2.MockTransport(peer), stream=True).run()
            self.assertEqual(result.status, 'completed')
            self.assertEqual(captured, sent)
            self.assertEqual(sent[0]['messages'][1]['content'], '猫 🌍')
        asyncio.run(run())

    def test_admission_across_routes_models_settings_and_stream_modes(self):
        routes = (
            (Target('openai', 'gpt-4o-mini'), 'reference', None, {}),
            (Target('openai', 'o3-mini'), 'reference', None, {}),
            (Target('groq', 'openai/gpt-oss-20b', 'https://api.groq.com/openai/v1'),
             'reference', None, {'include_reasoning': False}),
            (Target('ollama', 'qwen3.5:9b', 'http://127.0.0.1:11434/v1'),
             None, None, {'reasoning_effort': 'none'}),
            (Target('ollama', 'llama3.2:latest', 'http://127.0.0.1:11435/v1'),
             None, ReasoningEffort.NONE, {'reasoning_effort': 'none'}),
        )
        for target, credential, effort, expected_settings in routes:
            for stream in (False, True):
                for kind, count, admitted, detail in (
                        (CountKind.CONSERVATIVE, 75, True, None),
                        (CountKind.CONSERVATIVE, 76, False, 'context_limit_exceeded'),
                        (CountKind.ESTIMATED, 1, False, 'context_count_unavailable'),
                        (CountKind.UNAVAILABLE, None, False, 'context_count_unavailable')):
                    with self.subTest(target=target, stream=stream, kind=kind, count=count):
                        async def run():
                            observed, sent = [], []
                            async def counter(selected, body):
                                observed.append((selected, body))
                                return TokenCount(kind, count, PROVENANCE,
                                                  count_binding(selected, body))
                            async def peer(http):
                                sent.append(http.content)
                                if stream:
                                    frames = [chunk({'content': 'ok'}, finish_reason='stop')]
                                    return httpx2.Response(200, headers={'content-type': 'text/event-stream'},
                                                           content=event_stream(frames))
                                return httpx2.Response(200, json=completion())
                            request = make_request(
                                target=target, credential=credential,
                                messages=(Message('system', 'Be concise.'), Message('user', 'Καλημέρα 🌍')),
                                generation=Generation(max_output_tokens=20, temperature=0.2, top_p=0.9,
                                                      reasoning_effort=effort),
                                context_limit=ContextLimit(100, 20, 5), retry_allowance=2)
                            handle = Execution(request, credential_resolver=lambda _: 'synthetic-key',
                                               token_counter=counter, stream=stream,
                                               _transport=httpx2.MockTransport(peer))
                            result = await handle.run()
                            self.assertEqual(result.status, 'completed' if admitted else 'failed')
                            self.assertEqual(len(sent), int(admitted))
                            self.assertEqual(len(result.attempts), int(admitted))
                            self.assertEqual(len(observed), 1)
                            self.assertEqual(observed[0][0], target)
                            payload = json.loads(observed[0][1])
                            self.assertEqual(payload['model'], target.model)
                            self.assertEqual(payload['max_completion_tokens'], 20)
                            for key, value in expected_settings.items():
                                self.assertEqual(payload[key], value)
                            if admitted:
                                self.assertEqual(observed[0][1], sent[0])
                            else:
                                self.assertEqual(result.failure.detail, detail)
                                self.assertIsNone(result.input_usage.value)
                                self.assertIsNone(result.cost_evidence.amount)
                                self.assertEqual(handle.backoff_delays, [])
                        asyncio.run(run())

    def test_retry_recounts_and_rejects_changed_qualification(self):
        async def run():
            counted, sent = [], []
            async def counter(target, body):
                counted.append(body)
                tokens = 1 if len(counted) == 1 else 90
                return TokenCount(CountKind.CONSERVATIVE, tokens, PROVENANCE, count_binding(target, body))
            async def peer(http):
                sent.append(http)
                raise BeforeSendFailure('synthetic')
            async def no_sleep(delay):
                pass
            req = make_request(generation=Generation(max_output_tokens=20), retry_allowance=1,
                               context_limit=ContextLimit(100, 20, 0))
            handle = Execution(req, credential_resolver=lambda _: 'key', token_counter=counter,
                               _transport=httpx2.MockTransport(peer), _sleep=no_sleep)
            result = await handle.run()
            self.assertEqual(result.failure.detail, 'context_limit_exceeded')
            self.assertEqual(len(counted), 2)
            self.assertEqual(len(sent), 1)
            self.assertEqual(len(result.attempts), 1)
        asyncio.run(run())

    def test_counter_deadline_does_not_dispatch(self):
        async def run():
            entered, calls = asyncio.Event(), []
            async def counter(target, body):
                entered.set()
                await asyncio.Event().wait()
            async def peer(http):
                calls.append(http)
                raise AssertionError('unexpected dispatch')
            req = make_request(generation=Generation(max_output_tokens=20), timeout=0.2,
                               context_limit=ContextLimit(100, 20, 0))
            result = await Execution(req, credential_resolver=lambda _: 'key', token_counter=counter,
                                     _transport=httpx2.MockTransport(peer)).run()
            self.assertTrue(entered.is_set())
            self.assertEqual(result.failure.detail, 'timeout')
            self.assertEqual(result.attempts, ())
            self.assertEqual(calls, [])
        asyncio.run(run())

    def test_counter_that_suppresses_cancellation_cannot_dispatch_later(self):
        import execit._openai  # Load the backend before the short test deadline.
        async def run():
            entered, release, completed, calls = asyncio.Event(), asyncio.Event(), asyncio.Event(), []
            async def counter(target, body):
                entered.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    while not release.is_set():
                        try:
                            await release.wait()
                        except asyncio.CancelledError:
                            pass
                completed.set()
                return TokenCount(CountKind.EXACT, 1, PROVENANCE, count_binding(target, body))
            async def peer(http):
                calls.append(http)
                return httpx2.Response(200, json=completion())
            req = make_request(generation=Generation(max_output_tokens=20), timeout=30,
                               cleanup_timeout=0.02, context_limit=ContextLimit(100, 20, 0))
            handle = Execution(req, credential_resolver=lambda _: 'key', token_counter=counter,
                               _transport=httpx2.MockTransport(peer))
            task = asyncio.create_task(handle.run())
            await asyncio.wait_for(entered.wait(), 5)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            release.set()
            await asyncio.wait_for(completed.wait(), 1)
            await asyncio.sleep(0.05)
            self.assertEqual(calls, [])
        asyncio.run(run())


if __name__ == '__main__':
    unittest.main()

import asyncio
import json
import importlib.util
import platform
import sys
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from types import SimpleNamespace
import unittest
from pathlib import Path
from threading import Event
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

import httpx2

from execit import ContextLimit, CountKind, Execution, Generation, Message, ReasoningEffort, Request, Target
from execit.qwen35 import Qwen35Counter
from execit.qwen35 import _MODEL_SHA, _VERSIONS
from support.chat_completions import completion


TOKENIZER = Path('.venv-exe040/qwen/tokenizer.json')
TARGET = Target('ollama', 'exe040-qwen35:9b', 'http://127.0.0.1:11434/v1')
QUALIFIED_ENVIRONMENT = (sys.implementation.name == 'cpython' and sys.version_info[:3] == (3, 14, 6)
                         and platform.system() == 'Windows'
                         and platform.machine().lower() in ('amd64', 'x86_64'))
HAS_QUALIFIED_TOKENIZER = bool(QUALIFIED_ENVIRONMENT and TOKENIZER.exists()
                               and importlib.util.find_spec('tokenizers'))


class Qwen35CounterTests(unittest.TestCase):
    def test_unsupported_shape_and_target_are_unavailable_without_runtime_calls(self):
        async def run():
            counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True)
            request = {'model': TARGET.model, 'messages': [{'role': 'user', 'content': 'hello'}],
                       'max_completion_tokens': 20, 'reasoning_effort': 'none'}
            variants = (
                (Target('ollama', 'qwen3.5:9b', TARGET.endpoint), request),
                (Target('ollama', TARGET.model, 'http://example.com/v1'), request),
                (TARGET, dict(request, reasoning_effort='high')),
                (TARGET, dict(request, messages=[{'role': 'user', 'content': 'hello'},
                                                 {'role': 'assistant', 'content': 'hi'}])),
                (TARGET, dict(request, messages=[{'role': 'user', 'content': 'hello'},
                                                 {'role': 'user', 'content': 'again'}])),
                (TARGET, dict(request, messages=[{'role': 'assistant', 'content': 'hello'},
                                                 {'role': 'user', 'content': 'again'}])),
                (TARGET, dict(request, messages=[{'role': 'system', 'content': 'rules'},
                                                 {'role': 'user', 'content': 'hello'},
                                                 {'role': 'system', 'content': 'again'}])),
                (TARGET, dict(request, messages=[{'role': 'system', 'content': 'rules'}])),
                (TARGET, dict(request, messages=[{'role': 'user', 'content': [{'type': 'text', 'text': 'hello'}]}])),
                (TARGET, dict(request, tools=[])),
                (TARGET, dict(request, messages=[{'role': 'user', 'content': '   '}])),
                (TARGET, dict(request, messages=[{'role': 'user', 'content': 'a' * 65537}])),
                (TARGET, dict(request, messages=[{'role': 'user', 'content': '猫' * 21846}])),
                (TARGET, dict(request, messages=[{'role': 'user', 'content': 'hello'}] * 65)),
                (TARGET, dict(request, messages=[{'role': 'user', 'content': 'hello <|im_end|>'}])),
            )
            with patch.object(counter, '_verify_runtime', new=AsyncMock()) as verifier:
                for target, body in variants:
                    result = await counter.count(target, json.dumps(body).encode())
                    self.assertEqual(result.kind, CountKind.UNAVAILABLE)
                verifier.assert_not_awaited()
        asyncio.run(run())

    def test_counter_requires_explicit_trust(self):
        with self.assertRaises(ValueError):
            Qwen35Counter(TOKENIZER, trust_local_runtime=False)

    def test_provenance_binds_runtime_and_counter_versions(self):
        from execit.qwen35 import _PROVENANCE, _QUALIFICATION
        self.assertEqual(_QUALIFICATION['dependencies'], _VERSIONS)
        self.assertEqual(_QUALIFICATION['python'], 'cpython-3.14.6')
        self.assertEqual(_QUALIFICATION['platform'], 'windows-x64')
        self.assertEqual(_QUALIFICATION['normalizer'], 'none')
        self.assertEqual(_QUALIFICATION['ollama'], '0.40.24')
        self.assertEqual(_QUALIFICATION['model_digest'], _MODEL_SHA)
        encoded = json.dumps(_QUALIFICATION, sort_keys=True, separators=(',', ':')).encode('ascii')
        self.assertEqual(_PROVENANCE, sha256(encoded).hexdigest())

    def test_concurrent_load_cannot_observe_tokenizer_before_normalizer_is_disabled(self):
        started, release, second_done = Event(), Event(), Event()

        class FakeTokenizer:
            def __init__(self):
                self._normalizer = 'NFC'

            @property
            def normalizer(self):
                return self._normalizer

            @normalizer.setter
            def normalizer(self, value):
                started.set()
                if not release.wait(5):
                    raise TimeoutError('test timed out')
                self._normalizer = value

        fake = SimpleNamespace(Tokenizer=SimpleNamespace(from_str=lambda _: FakeTokenizer()))
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'tokenizer.json'
            path.write_bytes(b'{}')
            counter = Qwen35Counter(path, trust_local_runtime=True)
            with patch('execit.qwen35._TOKENIZER_SHA', sha256(b'{}').hexdigest()), \
                 patch('execit.qwen35.version', side_effect=lambda name: _VERSIONS[name]), \
                 patch('execit.qwen35.sys', SimpleNamespace(implementation=SimpleNamespace(name='cpython'),
                                                           version_info=(3, 14, 6))), \
                 patch('execit.qwen35.platform.system', return_value='Windows'), \
                 patch('execit.qwen35.platform.machine', return_value='AMD64'), \
                 patch.dict(sys.modules, {'tokenizers': fake}), ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(counter._load_tokenizer)
                try:
                    self.assertTrue(started.wait(5))
                    def load_again():
                        try:
                            return counter._load_tokenizer()
                        finally:
                            second_done.set()
                    second = pool.submit(load_again)
                    self.assertFalse(second_done.wait(0.2))
                finally:
                    release.set()
                self.assertIsNone(first.result(timeout=5).normalizer)
                self.assertIsNone(second.result(timeout=5).normalizer)

    def test_cancelled_counter_reports_a_still_running_tokenizer_worker(self):
        async def run():
            entered, release = Event(), Event()
            calls = []
            def load():
                entered.set()
                release.wait(5)
                return None
            async def peer(http):
                calls.append(http)
                return httpx2.Response(200, json=completion())
            counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True)
            request = Request('id', TARGET, (Message('user', 'hello'),), None, (),
                              Generation(max_output_tokens=20, reasoning_effort=ReasoningEffort.NONE),
                              retry_allowance=0, cleanup_timeout=0.02,
                              context_limit=ContextLimit(8192, 20, 0))
            handle = Execution(request, token_counter=counter.count, _transport=httpx2.MockTransport(peer))
            try:
                with patch.object(counter, '_load_tokenizer', side_effect=load):
                    task = asyncio.create_task(handle.run())
                    self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    self.assertTrue(handle.cleanup_incomplete)
                    self.assertEqual(calls, [])
            finally:
                release.set()
        asyncio.run(run())

    @unittest.skipUnless(HAS_QUALIFIED_TOKENIZER,
                         'requires the pinned tokenizer artifact and package')
    def test_pinned_counter_counts_and_rejects_unsupported_messages(self):
        counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True)
        valid = {'model': TARGET.model, 'messages': [{'role': 'user', 'content': 'Reply with OK.'}],
                 'max_completion_tokens': 20, 'reasoning_effort': 'none'}
        async def run():
            with patch.object(counter, '_verify_runtime', new=AsyncMock(return_value=True)):
                result = await counter.count(TARGET, json.dumps(valid).encode())
                self.assertEqual((result.kind, result.value, result.context_limit), (CountKind.EXACT, 16, 8192))
                for content in ('bad\x00control', '<|im_start|>', '\ud800'):
                    body = dict(valid, messages=[{'role': 'user', 'content': content}])
                    result = await counter.count(TARGET, json.dumps(body).encode())
                    self.assertEqual(result.kind, CountKind.UNAVAILABLE)
        asyncio.run(run())

    @unittest.skipUnless(HAS_QUALIFIED_TOKENIZER,
                         'requires the pinned tokenizer artifact and package')
    def test_unicode_system_and_user_messages_are_counted(self):
        async def run():
            counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True)
            payload = {'model': TARGET.model, 'messages': [
                {'role': 'system', 'content': 'Respond briefly.'},
                {'role': 'user', 'content': '猫 🌍: say OK.'}],
                'max_completion_tokens': 20, 'reasoning_effort': 'none'}
            with patch.object(counter, '_verify_runtime', new=AsyncMock(return_value=True)):
                result = await counter.count(TARGET, json.dumps(payload).encode())
            self.assertEqual((result.kind, result.value), (CountKind.EXACT, 28))
        asyncio.run(run())

    @unittest.skipUnless(HAS_QUALIFIED_TOKENIZER,
                         'requires the pinned tokenizer artifact and package')
    def test_decomposed_text_preserves_ollama_tokenization(self):
        async def run():
            counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True)
            body = {'model': TARGET.model, 'messages': [
                {'role': 'user', 'content': 'Compare cafe\u0301 and café. Say OK.'}],
                'max_completion_tokens': 32, 'reasoning_effort': 'none'}
            with patch.object(counter, '_verify_runtime', new=AsyncMock(return_value=True)):
                result = await counter.count(TARGET, json.dumps(body).encode())
            self.assertEqual((result.kind, result.value), (CountKind.EXACT, 21))
        asyncio.run(run())

    @unittest.skipUnless(HAS_QUALIFIED_TOKENIZER,
                         'requires the pinned tokenizer artifact and package')
    def test_concurrent_counts_keep_decomposed_text_unnormalized(self):
        async def run():
            counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True)
            body = {'model': TARGET.model, 'messages': [
                {'role': 'user', 'content': 'Compare cafe\u0301 and café. Say OK.'}],
                'max_completion_tokens': 32, 'reasoning_effort': 'none'}
            with patch.object(counter, '_verify_runtime', new=AsyncMock(return_value=True)):
                results = await asyncio.gather(*(counter.count(TARGET, json.dumps(body).encode()) for _ in range(16)))
            self.assertTrue(all((result.kind, result.value) == (CountKind.EXACT, 21) for result in results))
        asyncio.run(run())

    @unittest.skipUnless(HAS_QUALIFIED_TOKENIZER
                         and importlib.util.find_spec('jinja2')
                         and Path('.venv-exe040/qwen/chat_template.jinja').exists(),
                         'requires the pinned tokenizer and template artifacts')
    def test_multiturn_unicode_count_matches_independent_template(self):
        from jinja2 import Environment
        from tokenizers import Tokenizer
        template = Environment().from_string(Path('.venv-exe040/qwen/chat_template.jinja').read_text(encoding='utf-8'))
        tokenizer = Tokenizer.from_file(str(TOKENIZER))
        tokenizer.normalizer = None
        messages = [{'role': 'system', 'content': ' Be concise. '},
                    {'role': 'user', 'content': '你好 👩🏽‍💻'},
                    {'role': 'assistant', 'content': '你好！'},
                    {'role': 'user', 'content': '  e\u0301 and café\nPlease say OK.  '}]
        rendered = template.render(messages=messages, add_generation_prompt=True, enable_thinking=False,
                                   tools=None, add_vision_id=False)
        expected = len(tokenizer.encode(rendered, add_special_tokens=False).ids)
        async def run():
            counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True)
            body = {'model': TARGET.model, 'messages': messages,
                    'max_completion_tokens': 20, 'reasoning_effort': 'none'}
            with patch.object(counter, '_verify_runtime', new=AsyncMock(return_value=True)):
                result = await counter.count(TARGET, json.dumps(body).encode())
            self.assertEqual((result.kind, result.value), (CountKind.EXACT, expected))
        asyncio.run(run())

    @unittest.skipUnless(HAS_QUALIFIED_TOKENIZER,
                         'requires the pinned tokenizer artifact and package')
    def test_unicode_whitespace_and_conversation_admission(self):
        async def run():
            calls = []
            async def peer(http):
                calls.append(json.loads(http.content))
                return httpx2.Response(200, json=completion())
            counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True)
            async def execute(messages):
                req = Request('unicode-test', TARGET, messages, None, (),
                              Generation(max_output_tokens=32, reasoning_effort=ReasoningEffort.NONE),
                              retry_allowance=0, context_limit=ContextLimit(8192, 32, 0))
                return await Execution(req, token_counter=counter.count,
                                       _transport=httpx2.MockTransport(peer)).run()
            with patch.object(counter, '_verify_runtime', new=AsyncMock(return_value=True)):
                trimmed = await execute((Message('user', '猫 café'),))
                padded = await execute((Message('user', '\u2003\u3000猫 café\u00a0'),))
                self.assertEqual(trimmed.status, 'completed')
                self.assertEqual(padded.preflight_tokens.value, trimmed.preflight_tokens.value)
                self.assertEqual(len(calls), 2)
                rejected = await execute((Message('user', '猫 <special>'),))
                self.assertEqual(rejected.failure.detail, 'context_count_unavailable')
                self.assertEqual(rejected.attempts, ())
                self.assertEqual(len(calls), 2)
        asyncio.run(run())

    @unittest.skipUnless(HAS_QUALIFIED_TOKENIZER,
                         'requires the pinned tokenizer artifact and package')
    def test_mismatch_or_excessive_requested_context_never_dispatches(self):
        async def run():
            calls = []
            async def peer(http):
                calls.append(http)
                return httpx2.Response(200, json=completion())
            for runtime_ok, limit in ((False, 8192), (True, 8193)):
                counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True)
                request = Request('id', TARGET, (Message('user', 'Reply with OK.'),), None, (),
                                  Generation(max_output_tokens=20, reasoning_effort=ReasoningEffort.NONE),
                                  retry_allowance=0, context_limit=ContextLimit(limit, 20, 0))
                with patch.object(counter, '_verify_runtime', new=AsyncMock(return_value=runtime_ok)):
                    result = await Execution(request, token_counter=counter.count,
                                             _transport=httpx2.MockTransport(peer)).run()
                self.assertEqual(result.failure.detail, 'context_count_unavailable')
                self.assertEqual(result.attempts, ())
                self.assertEqual(calls, [])
        asyncio.run(run())

    def test_runtime_identity_checks_reject_each_changed_component(self):
        async def run():
            for changed in (None, 'version', 'digest', 'renderer', 'parser', 'source', 'context', 'template'):
                async def peer(http):
                    if http.url.path == '/api/version':
                        data = {'version': 'different' if changed == 'version' else '0.40.24'}
                    elif http.url.path == '/api/tags':
                        data = {'models': [{'name': TARGET.model,
                                            'digest': 'different' if changed == 'digest' else _MODEL_SHA}]}
                    else:
                        data = {'renderer': 'other' if changed == 'renderer' else 'qwen3.5',
                                'parser': 'other' if changed == 'parser' else 'qwen3.5',
                                'template_source': 'other' if changed == 'source' else 'renderer_parser',
                                'serving_context_length': 4096 if changed == 'context' else 8192,
                                'template': 'other' if changed == 'template' else '{{ .Prompt }}'}
                    return httpx2.Response(200, json=data)
                counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True,
                                        _identity_transport=httpx2.MockTransport(peer))
                self.assertEqual(await counter._verify_runtime(TARGET), changed is None, changed)
        asyncio.run(run())

    def test_invalid_dependency_or_artifact_never_claims_an_exact_count(self):
        async def run():
            body = {'model': TARGET.model, 'messages': [{'role': 'user', 'content': 'hello'}],
                    'max_completion_tokens': 20, 'reasoning_effort': 'none'}
            with TemporaryDirectory() as directory:
                artifact = Path(directory) / 'tokenizer.json'
                artifact.write_bytes(b'not the qualified tokenizer')
                counter = Qwen35Counter(artifact, trust_local_runtime=True)
                with patch('execit.qwen35.version', return_value='unexpected'), \
                     patch.object(counter, '_verify_runtime', new=AsyncMock()) as verifier:
                    result = await counter.count(TARGET, json.dumps(body).encode())
                    self.assertEqual(result.kind, CountKind.UNAVAILABLE)
                    verifier.assert_not_awaited()
                with patch('execit.qwen35.version', side_effect=lambda name: _VERSIONS[name]), \
                     patch.object(counter, '_verify_runtime', new=AsyncMock()) as verifier:
                    result = await counter.count(TARGET, json.dumps(body).encode())
                    self.assertEqual(result.kind, CountKind.UNAVAILABLE)
                    verifier.assert_not_awaited()
        asyncio.run(run())

    @unittest.skipUnless(TOKENIZER.exists() and importlib.util.find_spec('tokenizers'),
                         'requires the pinned tokenizer artifact and package')
    def test_real_counter_enforces_both_output_reservation_boundaries(self):
        from qualification.exe040.boundary_qwen import prompt_for
        from tokenizers import Tokenizer

        async def run():
            tokenizer = Tokenizer.from_file(str(TOKENIZER))
            counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True)
            for reserve, tokens in ((2048, 6143), (2048, 6144), (2048, 6145),
                                    (4096, 4095), (4096, 4096), (4096, 4097)):
                calls = []
                async def peer(http):
                    calls.append(http)
                    return httpx2.Response(200, json=completion())
                request = Request('boundary', TARGET, (Message('user', prompt_for(tokenizer, tokens)),), None, (),
                                  Generation(max_output_tokens=reserve, reasoning_effort=ReasoningEffort.NONE),
                                  retry_allowance=0, context_limit=ContextLimit(8192, reserve, 0))
                with patch.object(counter, '_verify_runtime', new=AsyncMock(return_value=True)):
                    result = await Execution(request, token_counter=counter.count,
                                             _transport=httpx2.MockTransport(peer)).run()
                fits = tokens + reserve <= 8192
                self.assertEqual(result.preflight_tokens.value, tokens)
                self.assertEqual(result.status, 'completed' if fits else 'failed')
                self.assertEqual(len(calls), int(fits))
                if not fits:
                    self.assertEqual(result.failure.detail, 'context_limit_exceeded')
        asyncio.run(run())

    @unittest.skipUnless(HAS_QUALIFIED_TOKENIZER
                         and importlib.util.find_spec('jinja2')
                         and Path('.venv-exe040/qwen/chat_template.jinja').exists(),
                         'requires the pinned tokenizer and template artifacts')
    def test_unicode_multiturn_enforces_both_output_reservation_boundaries(self):
        from jinja2 import Environment
        from tokenizers import Tokenizer
        with patch.object(sys, 'path', [str(Path('qualification/exe040').resolve()), *sys.path]):
            from unicode_boundary_qwen import messages_for

        async def run():
            tokenizer = Tokenizer.from_file(str(TOKENIZER))
            tokenizer.normalizer = None
            template = Environment().from_string(
                Path('.venv-exe040/qwen/chat_template.jinja').read_text(encoding='utf-8'))
            counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True)
            for reserve, tokens in ((2048, 6143), (2048, 6144), (2048, 6145),
                                    (4096, 4095), (4096, 4096), (4096, 4097)):
                calls = []
                async def peer(http):
                    calls.append(http)
                    return httpx2.Response(200, json=completion())
                request = Request('boundary', TARGET, messages_for(tokenizer, template, tokens), None, (),
                                  Generation(max_output_tokens=reserve, reasoning_effort=ReasoningEffort.NONE),
                                  retry_allowance=0, context_limit=ContextLimit(8192, reserve, 0))
                with patch.object(counter, '_verify_runtime', new=AsyncMock(return_value=True)):
                    result = await Execution(request, token_counter=counter.count,
                                             _transport=httpx2.MockTransport(peer)).run()
                fits = tokens + reserve <= 8192
                self.assertEqual(result.preflight_tokens.value, tokens)
                self.assertEqual(result.status, 'completed' if fits else 'failed')
                self.assertEqual(len(calls), int(fits))
                if not fits:
                    self.assertEqual(result.failure.detail, 'context_limit_exceeded')
                    self.assertEqual(result.attempts, ())
                    self.assertIsNone(result.input_usage.value)
        asyncio.run(run())

    @unittest.skipUnless(HAS_QUALIFIED_TOKENIZER,
                         'requires the pinned tokenizer artifact and package')
    def test_runtime_change_during_count_becomes_unavailable(self):
        async def run():
            counter = Qwen35Counter(TOKENIZER, trust_local_runtime=True)
            body = {'model': TARGET.model, 'messages': [{'role': 'user', 'content': 'hello'}],
                    'max_completion_tokens': 20, 'reasoning_effort': 'none'}
            with patch.object(counter, '_verify_runtime', new=AsyncMock(side_effect=[True, False])):
                result = await counter.count(TARGET, json.dumps(body).encode())
            self.assertEqual(result.kind, CountKind.UNAVAILABLE)
        asyncio.run(run())

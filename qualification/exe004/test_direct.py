"""Credential-free EXE-004 probes; this is not the ExecIt implementation."""
import asyncio
import json
import io
import logging
import threading
import traceback
import unittest
import warnings
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import httpx2
import genai_prices
from openai import AsyncOpenAI
from pydantic_ai import direct
from pydantic_ai.exceptions import ModelConnectionError, ModelHTTPError, ModelInvalidResponseError
from pydantic_ai.messages import ModelRequest, SystemPromptPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.providers.openai_compatible import OpenAICompatibleProvider
from pydantic_ai.providers.openai import OpenAIProvider
from probe_adapter import ProbeFailure, execute


class Double(BaseHTTPRequestHandler):
    requests = []
    response = {}
    status = 200
    stream = None
    sequence = None

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        status, payload = self.sequence.pop(0) if self.sequence else (self.status, self.response)
        data = self.stream if self.stream is not None else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'text/event-stream' if self.stream is not None else 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def response(usage=...):
    result = {'id': 'resp-123', 'object': 'chat.completion', 'created': 123,
              'model': 'reported-model', 'choices': [{'index': 0,
              'message': {'role': 'assistant', 'content': 'hello'},
              'finish_reason': 'stop'}]}
    if usage is not ...:
        result['usage'] = usage
    return result


class DirectProtocolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Double)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        Double.requests = []
        Double.response = response()
        Double.status = 200
        Double.stream = None
        Double.sequence = None

    def call(self, sdk_retries=0, model_class=OpenAIChatModel):
        async def run():
            url = f'http://127.0.0.1:{self.server.server_port}/v1'
            async with AsyncOpenAI(base_url=url, api_key='synthetic-key', max_retries=sdk_retries) as client:
                provider = OpenAICompatibleProvider('double', openai_client=client)
                model = model_class('requested-model', provider=provider)
                return await direct.model_request(model, [ModelRequest.user_text_prompt('hello double')],
                                                  model_settings={'temperature': 0.25, 'max_tokens': 17})
        return asyncio.run(run())

    def test_request_and_response_identity(self):
        Double.response = response({'prompt_tokens': 3, 'completion_tokens': 2, 'total_tokens': 5})
        result = self.call()
        path, headers, body = Double.requests[0]
        self.assertEqual(path, '/v1/chat/completions')
        self.assertEqual(headers['authorization'], 'Bearer synthetic-key')
        self.assertEqual(body['model'], 'requested-model')
        self.assertEqual(body['messages'], [{'role': 'user', 'content': 'hello double'}])
        self.assertEqual(body['temperature'], 0.25)
        self.assertEqual(body['max_completion_tokens'], 17)
        self.assertEqual(result.model_name, 'reported-model')
        self.assertEqual(result.provider_response_id, 'resp-123')
        self.assertEqual(result.usage.input_tokens, 3)
        self.assertEqual(result.usage.output_tokens, 2)

    def test_openai_multiturn_messages_and_generation_settings(self):
        Double.response = response({'prompt_tokens': 8, 'completion_tokens': 2, 'total_tokens': 10})
        async def run():
            url = f'http://127.0.0.1:{self.server.server_port}/v1'
            async with AsyncOpenAI(base_url=url, api_key='synthetic-key', max_retries=0) as client:
                model = OpenAIChatModel('gpt-4o-mini', provider=OpenAIProvider(openai_client=client))
                messages = [ModelRequest(parts=[SystemPromptPart(content='Be concise'), UserPromptPart(content='first')]),
                            ModelResponse(parts=[TextPart(content='answer')]),
                            ModelRequest.user_text_prompt('second')]
                return await direct.model_request(model, messages, model_settings={
                    'temperature': 0.4, 'top_p': 0.8, 'max_tokens': 40,
                    'presence_penalty': 0.2, 'frequency_penalty': 0.3,
                })
        result = asyncio.run(run())
        path, headers, body = Double.requests[0]
        self.assertEqual(path, '/v1/chat/completions')
        self.assertEqual(headers['authorization'], 'Bearer synthetic-key')
        self.assertEqual(body['model'], 'gpt-4o-mini')
        self.assertEqual(body['messages'], [{'role': 'system', 'content': 'Be concise'},
                                            {'role': 'user', 'content': 'first'},
                                            {'role': 'assistant', 'content': 'answer'},
                                            {'role': 'user', 'content': 'second'}])
        for key, value in {'temperature': 0.4, 'top_p': 0.8, 'max_completion_tokens': 40,
                           'presence_penalty': 0.2, 'frequency_penalty': 0.3}.items():
            self.assertEqual(body[key], value)
        self.assertEqual(result.model_name, 'reported-model')

    def test_missing_usage_is_marked_unmeasured(self):
        result = self.call()
        self.assertEqual(result.usage.unmeasured_requests, 1)
        self.assertEqual(result.usage.input_tokens, 0)

    def test_partial_usage_observation(self):
        Double.response = response({'prompt_tokens': 3})
        with self.assertRaises(ModelInvalidResponseError):
            self.call()
        self.assertEqual(len(Double.requests), 1)

    def test_partial_usage_prototype_preserves_unknown_and_zero(self):
        from partial_usage import PartialUsageModel

        async def call_with_evidence():
            url = f'http://127.0.0.1:{self.server.server_port}/v1'
            async with AsyncOpenAI(base_url=url, api_key='synthetic-key', max_retries=0) as client:
                model = PartialUsageModel('requested-model', provider=OpenAICompatibleProvider('double', openai_client=client))
                result = await direct.model_request(model, [ModelRequest.user_text_prompt('hello')])
                return result, model.observed_usage

        cases = [({}, (None, None, None), 1),
                 ({'prompt_tokens': 3}, (3, None, None), 1),
                 ({'completion_tokens': 4}, (None, 4, None), 1),
                 ({'prompt_tokens': 0, 'completion_tokens': 0}, (0, 0, None), 1),
                 ({'prompt_tokens': None, 'completion_tokens': 0, 'total_tokens': 0}, (None, 0, 0), 1),
                 ({'prompt_tokens': 3, 'completion_tokens': 2, 'total_tokens': 5}, (3, 2, 5), 0)]
        for raw, expected, unmeasured in cases:
            with self.subTest(raw=raw):
                Double.response = response(raw) if raw else response()
                result, evidence = asyncio.run(call_with_evidence())
                self.assertEqual((evidence.input_tokens, evidence.output_tokens, evidence.total_tokens), expected)
                self.assertEqual(result.usage.unmeasured_requests, unmeasured)
                self.assertEqual(result.parts[0].content, 'hello')

    def test_partial_usage_prototype_rejects_invalid_counter(self):
        from partial_usage import PartialUsageModel
        Double.response = response({'prompt_tokens': -1, 'completion_tokens': 2, 'total_tokens': 1})

        async def run():
            url = f'http://127.0.0.1:{self.server.server_port}/v1'
            async with AsyncOpenAI(base_url=url, api_key='synthetic-key', max_retries=0) as client:
                model = PartialUsageModel('requested-model', provider=OpenAICompatibleProvider('double', openai_client=client))
                with self.assertRaisesRegex(ValueError, 'Invalid usage counter'):
                    await direct.model_request(model, [ModelRequest.user_text_prompt('hello')])
                self.assertIsNone(model.observed_usage)

        asyncio.run(run())

    def test_partial_usage_per_request_instances_isolate_concurrent_evidence(self):
        from partial_usage import PartialUsageModel

        def handler(request):
            body = json.loads(request.content)
            prompt = body['messages'][0]['content']
            tokens = 3 if prompt == 'first' else 7
            return httpx2.Response(200, json=response({'prompt_tokens': tokens}))

        async def run():
            async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
                async with AsyncOpenAI(base_url='http://double.invalid/v1', api_key='synthetic-key',
                                       max_retries=0, http_client=http) as client:
                    provider = OpenAICompatibleProvider('double', openai_client=client)

                    async def request(prompt):
                        model = PartialUsageModel('requested-model', provider=provider)
                        result = await direct.model_request(model, [ModelRequest.user_text_prompt(prompt)])
                        return model.observed_usage, result.usage.unmeasured_requests

                    return await asyncio.gather(request('first'), request('second'))
        first, second = asyncio.run(run())
        self.assertEqual((first[0].input_tokens, second[0].input_tokens), (3, 7))
        self.assertEqual((first[0].output_tokens, second[0].output_tokens), (None, None))
        self.assertEqual((first[1], second[1]), (1, 1))

    def test_zero_usage_is_measured(self):
        Double.response = response({'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0})
        usage = self.call().usage
        self.assertEqual((usage.input_tokens, usage.output_tokens, usage.unmeasured_requests), (0, 0, 0))

    def test_unknown_compatible_provider_cost(self):
        Double.response = response({'prompt_tokens': 3, 'completion_tokens': 2, 'total_tokens': 5,
                                    'cost': 0.125})
        usage = self.call().usage
        self.assertIsNone(usage.cost)

    def test_openrouter_reported_cost_zero_nonzero_and_missing(self):
        from decimal import Decimal
        for raw, expected in ((0, Decimal('0')), (0.125, Decimal('0.125')), (None, None)):
            with self.subTest(reported_cost=raw):
                tokens = {'prompt_tokens': 3, 'completion_tokens': 2, 'total_tokens': 5}
                if raw is not None:
                    tokens['cost'] = raw
                Double.response = response(tokens)
                Double.response['provider'] = 'synthetic-provider'
                result = self.call(model_class=OpenRouterModel)
                self.assertEqual(result.usage.cost, expected)

    def test_openrouter_partial_usage_with_cost_is_rejected(self):
        Double.response = response({'prompt_tokens': 3, 'cost': 0.125})
        Double.response['provider'] = 'synthetic-provider'
        with self.assertRaises(ModelInvalidResponseError):
            self.call(model_class=OpenRouterModel)

    def test_openrouter_partial_usage_prototype_preserves_reported_cost(self):
        from decimal import Decimal
        from partial_usage import PartialUsageOpenRouterModel

        async def run():
            url = f'http://127.0.0.1:{self.server.server_port}/v1'
            async with AsyncOpenAI(base_url=url, api_key='synthetic-key', max_retries=0) as client:
                model = PartialUsageOpenRouterModel('requested-model', provider=OpenAICompatibleProvider('double', openai_client=client))
                result = await direct.model_request(model, [ModelRequest.user_text_prompt('hello')])
                return result, model.observed_usage, model.reported_cost

        for raw, expected in ((0, Decimal('0')), (0.125, Decimal('0.125')), (None, None)):
            with self.subTest(cost=raw):
                usage = {'prompt_tokens': 3}
                if raw is not None:
                    usage['cost'] = raw
                Double.response = response(usage)
                Double.response['provider'] = 'synthetic-provider'
                result, observed, cost = asyncio.run(run())
                self.assertEqual((observed.input_tokens, observed.output_tokens), (3, None))
                self.assertEqual(cost, expected)
                self.assertIsNone(result.usage.cost)
                self.assertEqual(result.usage.unmeasured_requests, 1)

    def test_explicit_price_estimate_is_separate_from_reported_cost(self):
        Double.response = response({'prompt_tokens': 1000, 'completion_tokens': 1000, 'total_tokens': 2000})
        usage = self.call().usage
        self.assertIsNone(usage.cost)
        estimate = genai_prices.calc_price(usage, 'gpt-4o-mini', provider_id='openai',
                                           genai_request_timestamp=datetime(2026, 12, 1, tzinfo=timezone.utc))
        self.assertGreater(estimate.total_price, 0)
        self.assertIsNone(usage.cost)

    def test_openai_price_evidence_requires_complete_usage_and_known_model(self):
        from partial_usage import ObservedUsage
        from cost_evidence import estimate_openai_cost
        at = datetime(2026, 12, 1, tzinfo=timezone.utc)
        partial = estimate_openai_cost(ObservedUsage(1000, None, None), 'gpt-4o-mini', at)
        self.assertEqual((partial.amount, partial.source), (None, 'unknown'))
        unknown_model = estimate_openai_cost(ObservedUsage(1000, 1000, 2000), 'unknown-synthetic-model', at)
        self.assertEqual((unknown_model.amount, unknown_model.source), (None, 'unknown'))
        estimated = estimate_openai_cost(ObservedUsage(1000, 1000, 2000), 'gpt-4o-mini', at)
        self.assertEqual(estimated.source, 'estimated')
        self.assertGreater(estimated.amount, 0)
        self.assertEqual(estimated.model, 'gpt-4o-mini')
        self.assertEqual(estimated.priced_at, at)
        self.assertEqual(estimated.pricing_library_version, '0.3.0')
        self.assertEqual(estimated.currency, 'USD')
        self.assertIn('no cached-token discounts', estimated.assumptions)
        self.assertTrue(estimated.applied_rates)
        zero = estimate_openai_cost(ObservedUsage(0, 0, 0), 'gpt-4o-mini', at)
        self.assertEqual((zero.amount, zero.source), (0, 'estimated'))
        with self.assertRaisesRegex(ValueError, 'Inconsistent token totals'):
            estimate_openai_cost(ObservedUsage(1000, 1000, 1), 'gpt-4o-mini', at)
        with self.assertRaisesRegex(ValueError, 'Invalid token count'):
            estimate_openai_cost(ObservedUsage(-1, None, None), 'gpt-4o-mini', at)

    def test_sdk_retries_disabled_for_permanent_and_transient_failure(self):
        for status in (401, 429, 500):
            with self.subTest(status=status):
                Double.requests = []
                Double.status = status
                Double.response = {'error': {'message': 'synthetic failure', 'type': 'error'}}
                with self.assertRaises(ModelHTTPError):
                    self.call()
                self.assertEqual(len(Double.requests), 1)

    def test_sdk_configured_retries_multiply_transient_attempts(self):
        Double.status = 429
        Double.response = {'error': {'message': 'synthetic failure', 'type': 'error'}}
        with self.assertRaises(ModelHTTPError):
            self.call(sdk_retries=2)
        self.assertEqual(len(Double.requests), 3)

    def test_function_model_direct_inference(self):
        async def answer(messages, info):
            self.assertEqual(messages[0].parts[0].content, 'synthetic prompt')
            return ModelResponse(parts=[TextPart(content='synthetic reply')])

        result = asyncio.run(direct.model_request(FunctionModel(answer),
                            [ModelRequest.user_text_prompt('synthetic prompt')]))
        self.assertEqual(result.parts[0].content, 'synthetic reply')
        self.assertEqual(Double.requests, [])

    def test_probe_preflight_blocks_missing_key_and_unsupported_constraint(self):
        url = f'http://127.0.0.1:{self.server.server_port}/v1'
        with patch.dict('os.environ', {}, clear=True):
            with self.assertRaisesRegex(ProbeFailure, 'Missing required credential'):
                asyncio.run(execute(url, credential_env='EXE004_KEY'))
        with patch.dict('os.environ', {'EXE004_KEY': 'synthetic-key'}):
            with self.assertRaisesRegex(ProbeFailure, 'Unsupported required constraint'):
                asyncio.run(execute(url, credential_env='EXE004_KEY', required_constraints=('unknown',)))
        self.assertEqual(Double.requests, [])

    def test_probe_resolves_credentials_for_each_execution(self):
        url = f'http://127.0.0.1:{self.server.server_port}/v1'
        for key in ('synthetic-one', 'synthetic-two'):
            with patch.dict('os.environ', {'EXE004_KEY': key}):
                asyncio.run(execute(url, credential_env='EXE004_KEY'))
        self.assertEqual([request[1]['authorization'] for request in Double.requests],
                         ['Bearer synthetic-one', 'Bearer synthetic-two'])

    def test_probe_failed_attempt_usage_is_unknown_before_success(self):
        url = f'http://127.0.0.1:{self.server.server_port}/v1'
        Double.sequence = [(429, {'error': {'message': 'retry', 'type': 'error'}}),
                           (200, response({'prompt_tokens': 3, 'completion_tokens': 2, 'total_tokens': 5}))]
        attempts = []
        with patch.dict('os.environ', {'EXE004_KEY': 'synthetic-key'}):
            result = asyncio.run(execute(url, credential_env='EXE004_KEY', max_attempts=2,
                                         failed_attempts=attempts))
        self.assertEqual(len(Double.requests), 2)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0].status, 429)
        self.assertIsNone(attempts[0].input_tokens)
        self.assertIsNone(attempts[0].output_tokens)
        self.assertIsNone(attempts[0].cost)
        self.assertEqual((result.usage.input_tokens, result.usage.output_tokens), (3, 2))

    def test_probe_retry_then_partial_success_preserves_attempt_evidence(self):
        url = f'http://127.0.0.1:{self.server.server_port}/v1'
        Double.sequence = [(429, {'error': {'message': 'retry', 'type': 'error'}}),
                           (200, response({'prompt_tokens': 3, 'completion_tokens': 0}))]
        failed, successful = [], []
        with patch.dict('os.environ', {'EXE004_KEY': 'synthetic-key'}):
            result = asyncio.run(execute(url, credential_env='EXE004_KEY', max_attempts=2,
                                         failed_attempts=failed, successful_usage=successful))
        self.assertEqual(len(Double.requests), 2)
        self.assertEqual(len(failed), 1)
        self.assertIsNone(failed[0].input_tokens)
        self.assertIsNone(failed[0].cost)
        self.assertEqual(len(successful), 1)
        self.assertEqual((successful[0].input_tokens, successful[0].output_tokens, successful[0].total_tokens),
                         (3, 0, None))
        self.assertEqual(result.usage.unmeasured_requests, 1)

    def test_probe_does_not_retry_exhausted_quota(self):
        url = f'http://127.0.0.1:{self.server.server_port}/v1'
        for code in ('insufficient_quota', 'credit_balance_exhausted'):
            with self.subTest(code=code), patch.dict('os.environ', {'EXE004_KEY': 'synthetic-key'}):
                Double.requests = []
                Double.status = 429
                Double.response = {'error': {'message': 'quota exhausted', 'type': code, 'code': code}}
                attempts = []
                with self.assertRaises(ProbeFailure):
                    asyncio.run(execute(url, credential_env='EXE004_KEY', max_attempts=3,
                                        failed_attempts=attempts))
                self.assertEqual(len(Double.requests), 1)
                self.assertEqual(len(attempts), 1)

    def test_probe_ambiguous_transport_failure_is_not_replayed(self):
        for failure in (httpx2.ConnectError, httpx2.ReadTimeout):
            with self.subTest(failure=failure.__name__), patch.dict('os.environ', {'EXE004_KEY': 'synthetic-secret'}):
                calls = []
                attempts = []
                def handler(request):
                    calls.append(request)
                    raise failure('synthetic-secret', request=request)

                async def run():
                    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
                        with self.assertRaises(ProbeFailure) as caught:
                            await execute('http://double.invalid/v1', credential_env='EXE004_KEY',
                                          max_attempts=3, failed_attempts=attempts, http_client=http)
                        self.assertIsNone(caught.exception.__context__)
                        self.assertNotIn('synthetic-secret', ''.join(traceback.format_exception(caught.exception)))
                asyncio.run(run())
                self.assertEqual(len(calls), 1)
                self.assertEqual(len(attempts), 1)
                self.assertIsNone(attempts[0].status)
                self.assertIsNone(attempts[0].cost)

    def test_probe_malformed_provider_response_is_sanitized(self):
        url = f'http://127.0.0.1:{self.server.server_port}/v1'
        Double.response = response({'prompt_tokens': 'synthetic-secret', 'completion_tokens': 2, 'total_tokens': 5})
        attempts = []
        with patch.dict('os.environ', {'EXE004_KEY': 'synthetic-secret'}):
            with self.assertRaises(ProbeFailure) as caught:
                asyncio.run(execute(url, credential_env='EXE004_KEY', max_attempts=3,
                                    failed_attempts=attempts))
        self.assertEqual(len(Double.requests), 1)
        self.assertEqual(len(attempts), 1)
        self.assertIsNone(attempts[0].cost)
        self.assertIsNone(caught.exception.__context__)
        self.assertNotIn('synthetic-secret', ''.join(traceback.format_exception(caught.exception)))

    def test_probe_error_debug_logging_characterization(self):
        output = io.StringIO()
        handler = logging.StreamHandler(output)
        root = logging.getLogger()
        old_level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        async def run():
            def respond(request):
                return httpx2.Response(401, json={'error': {'message': 'synthetic-secret',
                                                             'type': 'invalid_api_key', 'code': 'invalid_api_key'}})
            async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as http:
                with patch.dict('os.environ', {'EXE004_KEY': 'synthetic-secret'}):
                    with self.assertRaises(ProbeFailure):
                        await execute('http://double.invalid/v1', credential_env='EXE004_KEY',
                                      max_attempts=1, http_client=http)
        try:
            asyncio.run(run())
        finally:
            root.removeHandler(handler)
            root.setLevel(old_level)
        self.assertTrue(output.getvalue())
        self.assertNotIn('synthetic-secret', output.getvalue())

    def test_probe_cancellation_records_unknown_without_retry(self):
        calls = []
        attempts = []

        async def run():
            started = asyncio.Event()
            async def handler(request):
                calls.append(request)
                started.set()
                await asyncio.Event().wait()
            async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
                with patch.dict('os.environ', {'EXE004_KEY': 'synthetic-key'}):
                    task = asyncio.create_task(execute('http://double.invalid/v1', credential_env='EXE004_KEY',
                                                       max_attempts=3, failed_attempts=attempts, http_client=http))
                    await asyncio.wait_for(started.wait(), timeout=5)
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
        asyncio.run(run())
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(attempts), 1)
        self.assertIsNone(attempts[0].status)
        self.assertIsNone(attempts[0].cost)

    def test_probe_attempt_bounds_and_public_error(self):
        url = f'http://127.0.0.1:{self.server.server_port}/v1'
        for status, count in ((401, 1), (429, 2), (500, 2)):
            with self.subTest(status=status), patch.dict('os.environ', {'EXE004_KEY': 'synthetic-secret'}):
                Double.requests = []
                Double.status = status
                Double.response = {'error': {'message': 'synthetic-secret', 'type': 'error'}}
                with self.assertRaises(ProbeFailure) as caught:
                    asyncio.run(execute(url, credential_env='EXE004_KEY', max_attempts=2))
                self.assertNotIn('synthetic-secret', str(caught.exception))
                self.assertNotIn('synthetic-secret', ''.join(traceback.format_exception(caught.exception)))
                self.assertIsNone(caught.exception.__context__)
                self.assertEqual(len(Double.requests), count)

    def test_probe_distinguishes_safe_failure_categories(self):
        url = f'http://127.0.0.1:{self.server.server_port}/v1'
        cases = [(400, 'invalid_request', 'rejected'), (401, 'invalid_api_key', 'authentication'),
                 (429, 'insufficient_quota', 'quota'), (429, 'rate_limit_exceeded', 'rate_limit'),
                 (500, 'server_error', 'server')]
        for status, code, expected in cases:
            with self.subTest(status=status, code=code), patch.dict('os.environ', {'EXE004_KEY': 'synthetic-secret'}):
                Double.status = status
                Double.response = {'error': {'message': 'synthetic-secret', 'type': code, 'code': code}}
                with self.assertRaises(ProbeFailure) as caught:
                    asyncio.run(execute(url, credential_env='EXE004_KEY', max_attempts=1))
                self.assertEqual(caught.exception.category, expected)
                self.assertNotIn('synthetic-secret', ''.join(traceback.format_exception(caught.exception)))
                self.assertIsNone(caught.exception.__context__)

    def test_keyless_compatible_provider_does_not_use_ambient_openai_key(self):
        async def run():
            url = f'http://127.0.0.1:{self.server.server_port}/v1'
            provider = OpenAICompatibleProvider('double', base_url=url)
            try:
                await direct.model_request(OpenAIChatModel('requested-model', provider=provider),
                                           [ModelRequest.user_text_prompt('hello')])
            finally:
                await provider.client.close()
        with patch.dict('os.environ', {'OPENAI_API_KEY': 'ambient-synthetic-secret'}):
            asyncio.run(run())
        auth = Double.requests[0][1]['authorization']
        self.assertNotIn('ambient-synthetic-secret', auth)
        self.assertEqual(auth, 'Bearer api-key-not-set')

    def test_content_reasoning_stream_and_final_usage(self):
        def frame(delta, finish=None):
            return {'id': 'stream-1', 'object': 'chat.completion.chunk', 'created': 123,
                    'model': 'reported-model', 'choices': [{'index': 0, 'delta': delta,
                                                            'finish_reason': finish}]}
        frames = [frame({'role': 'assistant', 'reasoning_content': 'think'}),
                  frame({'content': 'hello'}), frame({}, 'stop'),
                  {'id': 'stream-1', 'object': 'chat.completion.chunk', 'created': 123,
                   'model': 'reported-model', 'choices': [],
                   'usage': {'prompt_tokens': 3, 'completion_tokens': 2, 'total_tokens': 5}}]
        Double.stream = b''.join(('data: ' + json.dumps(f) + '\n\n').encode() for f in frames) + b'data: [DONE]\n\n'

        async def run():
            url = f'http://127.0.0.1:{self.server.server_port}/v1'
            async with AsyncOpenAI(base_url=url, api_key='synthetic-key', max_retries=0) as client:
                model = OpenAIChatModel('requested-model', provider=OpenAICompatibleProvider('double', openai_client=client))
                async with direct.model_request_stream(model, [ModelRequest.user_text_prompt('hi')]) as stream:
                    events = [event async for event in stream]
                    return events, stream.get()
        events, result = asyncio.run(run())
        self.assertIn('think', str(events))
        self.assertIn('hello', str(events))
        self.assertEqual((result.usage.input_tokens, result.usage.output_tokens), (3, 2))
        self.assertEqual(result.model_name, 'reported-model')
        self.assertTrue(Double.requests[0][2]['stream'])

    def test_partial_usage_stream_characterization(self):
        frames = [
            {'id': 'stream-1', 'object': 'chat.completion.chunk', 'created': 123,
             'model': 'reported-model', 'choices': [{'index': 0,
             'delta': {'role': 'assistant', 'content': 'hello'}, 'finish_reason': None}]},
            {'id': 'stream-1', 'object': 'chat.completion.chunk', 'created': 123,
             'model': 'reported-model', 'choices': [], 'usage': {'prompt_tokens': 3}},
        ]
        Double.stream = b''.join(('data: ' + json.dumps(f) + '\n\n').encode() for f in frames) + b'data: [DONE]\n\n'

        async def run():
            url = f'http://127.0.0.1:{self.server.server_port}/v1'
            async with AsyncOpenAI(base_url=url, api_key='synthetic-key', max_retries=0) as client:
                model = OpenAIChatModel('requested-model', provider=OpenAICompatibleProvider('double', openai_client=client))
                async with direct.model_request_stream(model, [ModelRequest.user_text_prompt('hi')]) as stream:
                    async for _ in stream:
                        pass
                    return stream.get()
        with warnings.catch_warnings(record=True) as emitted:
            warnings.simplefilter('always')
            result = asyncio.run(run())
        self.assertTrue(any('Missing value' in str(item.message) for item in emitted))
        self.assertEqual(result.usage.input_tokens, 0)
        self.assertEqual(result.usage.output_tokens, 0)
        self.assertEqual(result.usage.unmeasured_requests, 0)

    def test_partial_usage_stream_prototype_retains_observed_counters(self):
        from partial_usage import PartialUsageModel
        frames = [
            {'id': 'stream-1', 'object': 'chat.completion.chunk', 'created': 123,
             'model': 'reported-model', 'choices': [{'index': 0,
             'delta': {'role': 'assistant', 'content': 'hello'}, 'finish_reason': None}]},
            {'id': 'stream-1', 'object': 'chat.completion.chunk', 'created': 123,
             'model': 'reported-model', 'choices': [], 'usage': {'prompt_tokens': 3, 'completion_tokens': 0}},
        ]
        Double.stream = b''.join(('data: ' + json.dumps(f) + '\n\n').encode() for f in frames) + b'data: [DONE]\n\n'

        async def run():
            url = f'http://127.0.0.1:{self.server.server_port}/v1'
            async with AsyncOpenAI(base_url=url, api_key='synthetic-key', max_retries=0) as client:
                model = PartialUsageModel('requested-model', provider=OpenAICompatibleProvider('double', openai_client=client))
                async with direct.model_request_stream(model, [ModelRequest.user_text_prompt('hi')]) as stream:
                    events = [event async for event in stream]
                    return stream.get(), stream.observed_frames, events
        result, observed, events = asyncio.run(run())
        self.assertEqual(len(observed), 1)
        self.assertEqual((observed[0].input_tokens, observed[0].output_tokens, observed[0].total_tokens), (3, 0, None))
        self.assertEqual(result.usage.unmeasured_requests, 1)
        self.assertIn('hello', str(events))

    def test_partial_then_complete_stream_usage_keeps_separate_observations(self):
        from partial_usage import PartialUsageModel
        base = {'id': 'stream-1', 'object': 'chat.completion.chunk', 'created': 123, 'model': 'reported-model'}
        frames = [{**base, 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'hello'},
                                       'finish_reason': None}]},
                  {**base, 'choices': [], 'usage': {'prompt_tokens': 3}},
                  {**base, 'choices': [], 'usage': {'prompt_tokens': 3, 'completion_tokens': 2, 'total_tokens': 5}}]
        Double.stream = b''.join(('data: ' + json.dumps(f) + '\n\n').encode() for f in frames) + b'data: [DONE]\n\n'

        async def run():
            url = f'http://127.0.0.1:{self.server.server_port}/v1'
            async with AsyncOpenAI(base_url=url, api_key='synthetic-key', max_retries=0) as client:
                model = PartialUsageModel('requested-model', provider=OpenAICompatibleProvider('double', openai_client=client))
                async with direct.model_request_stream(model, [ModelRequest.user_text_prompt('hi')]) as stream:
                    async for _ in stream:
                        pass
                    return stream.get(), stream.observed_frames
        result, observed = asyncio.run(run())
        self.assertEqual([(x.input_tokens, x.output_tokens, x.total_tokens) for x in observed],
                         [(3, None, None), (3, 2, 5)])
        self.assertEqual((result.usage.input_tokens, result.usage.output_tokens), (3, 2))

    def test_cumulative_stream_totals_are_not_double_counted(self):
        from partial_usage import PartialUsageModel
        base = {'id': 'stream-1', 'object': 'chat.completion.chunk', 'created': 123, 'model': 'reported-model'}
        frames = [{**base, 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'hello'},
                                       'finish_reason': None}]},
                  {**base, 'choices': [], 'usage': {'prompt_tokens': 3, 'completion_tokens': 2, 'total_tokens': 5}},
                  {**base, 'choices': [], 'usage': {'prompt_tokens': 4, 'completion_tokens': 3, 'total_tokens': 7}}]
        Double.stream = b''.join(('data: ' + json.dumps(f) + '\n\n').encode() for f in frames) + b'data: [DONE]\n\n'

        async def run():
            url = f'http://127.0.0.1:{self.server.server_port}/v1'
            async with AsyncOpenAI(base_url=url, api_key='synthetic-key', max_retries=0) as client:
                model = PartialUsageModel('requested-model', provider=OpenAICompatibleProvider('double', openai_client=client))
                async with direct.model_request_stream(model, [ModelRequest.user_text_prompt('hi')],
                                                       model_settings={'openai_continuous_usage_stats': True}) as stream:
                    async for _ in stream:
                        pass
                    return stream.get(), stream.observed_frames
        result, observed = asyncio.run(run())
        self.assertEqual([(x.input_tokens, x.output_tokens, x.total_tokens) for x in observed],
                         [(3, 2, 5), (4, 3, 7)])
        self.assertEqual((result.usage.input_tokens, result.usage.output_tokens), (4, 3))

    def test_cancelled_stream_closes_http_response(self):
        class Body(httpx2.AsyncByteStream):
            closed = False
            waiting = None

            async def __aiter__(self):
                chunk = {'id': 'stream-1', 'object': 'chat.completion.chunk', 'created': 123,
                         'model': 'reported-model', 'choices': [{'index': 0,
                         'delta': {'role': 'assistant', 'content': 'first'}, 'finish_reason': None}]}
                yield ('data: ' + json.dumps(chunk) + '\n\n').encode()
                self.waiting.set()
                await asyncio.Event().wait()

            async def aclose(self):
                self.closed = True

        async def run():
            body = Body()
            body.waiting = asyncio.Event()
            transport = httpx2.MockTransport(lambda request: httpx2.Response(
                200, headers={'content-type': 'text/event-stream'}, stream=body))
            async with httpx2.AsyncClient(transport=transport) as http:
                async with AsyncOpenAI(base_url='http://double.invalid/v1', api_key='synthetic-key',
                                       max_retries=0, http_client=http) as client:
                    model = OpenAIChatModel('requested-model', provider=OpenAICompatibleProvider('double', openai_client=client))

                    async def consume():
                        async with direct.model_request_stream(model, [ModelRequest.user_text_prompt('hi')]) as stream:
                            async for _ in stream:
                                pass

                    task = asyncio.create_task(consume())
                    await asyncio.wait_for(body.waiting.wait(), timeout=5)
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    self.assertTrue(body.closed)

        asyncio.run(run())

    def test_stream_consumer_failure_closes_response_without_retry(self):
        class Body(httpx2.AsyncByteStream):
            closed = False

            async def __aiter__(self):
                chunk = {'id': 'stream-1', 'object': 'chat.completion.chunk', 'created': 123,
                         'model': 'reported-model', 'choices': [{'index': 0,
                         'delta': {'role': 'assistant', 'content': 'first'}, 'finish_reason': None}]}
                yield ('data: ' + json.dumps(chunk) + '\n\n').encode()
                await asyncio.Event().wait()

            async def aclose(self):
                self.closed = True

        async def run():
            body = Body()
            requests = []
            def handler(request):
                requests.append(request)
                return httpx2.Response(200, headers={'content-type': 'text/event-stream'}, stream=body)
            async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
                async with AsyncOpenAI(base_url='http://double.invalid/v1', api_key='synthetic-key',
                                       max_retries=0, http_client=http) as client:
                    model = OpenAIChatModel('requested-model', provider=OpenAICompatibleProvider('double', openai_client=client))
                    with self.assertRaisesRegex(RuntimeError, 'consumer failed'):
                        async with direct.model_request_stream(model, [ModelRequest.user_text_prompt('hi')]) as stream:
                            async for _ in stream:
                                raise RuntimeError('consumer failed')
            self.assertTrue(body.closed)
            self.assertEqual(len(requests), 1)
        asyncio.run(run())

    def test_probe_interrupted_stream_records_unknown_without_replay(self):
        from probe_adapter import execute_stream
        class Body(httpx2.AsyncByteStream):
            closed = False

            async def __aiter__(self):
                chunk = {'id': 'stream-1', 'object': 'chat.completion.chunk', 'created': 123,
                         'model': 'reported-model', 'choices': [{'index': 0,
                         'delta': {'role': 'assistant', 'content': 'partial'}, 'finish_reason': None}]}
                yield ('data: ' + json.dumps(chunk) + '\n\n').encode()
                raise httpx2.ReadError('synthetic-secret')

            async def aclose(self):
                self.closed = True

        async def run():
            body, events, requests, failed = Body(), [], [], []
            def handler(request):
                requests.append(request)
                return httpx2.Response(200, headers={'content-type': 'text/event-stream'}, stream=body)
            async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
                with patch.dict('os.environ', {'EXE004_KEY': 'synthetic-secret'}):
                    with self.assertRaises(ProbeFailure) as caught:
                        await execute_stream('http://double.invalid/v1', credential_env='EXE004_KEY',
                                             emit=events.append, failed_attempts=failed, http_client=http)
            self.assertIn('partial', str(events))
            self.assertEqual(len(requests), 1)
            self.assertEqual(len(failed), 1)
            self.assertIsNone(failed[0].input_tokens)
            self.assertIsNone(failed[0].cost)
            self.assertIsNone(caught.exception.__context__)
            self.assertNotIn('synthetic-secret', ''.join(traceback.format_exception(caught.exception)))
            self.assertTrue(body.closed)
        asyncio.run(run())

    def test_probe_stream_callback_failure_is_not_replayed(self):
        from probe_adapter import execute_stream
        class Body(httpx2.AsyncByteStream):
            closed = False

            async def __aiter__(self):
                chunk = {'id': 'stream-1', 'object': 'chat.completion.chunk', 'created': 123,
                         'model': 'reported-model', 'choices': [{'index': 0,
                         'delta': {'role': 'assistant', 'content': 'partial'}, 'finish_reason': None}]}
                yield ('data: ' + json.dumps(chunk) + '\n\n').encode()
                await asyncio.Event().wait()

            async def aclose(self):
                self.closed = True

        async def run(failure):
            body, requests, failed = Body(), [], []
            def handler(request):
                requests.append(request)
                return httpx2.Response(200, headers={'content-type': 'text/event-stream'}, stream=body)
            def emit(event):
                raise failure('callback failed')
            async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
                with patch.dict('os.environ', {'EXE004_KEY': 'synthetic-key'}):
                    with self.assertRaisesRegex(failure, 'callback failed'):
                        await execute_stream('http://double.invalid/v1', credential_env='EXE004_KEY',
                                             emit=emit, failed_attempts=failed, http_client=http)
            self.assertEqual(len(requests), 1)
            self.assertEqual(len(failed), 1)
            self.assertIsNone(failed[0].cost)
            self.assertTrue(body.closed)
        for failure in (RuntimeError, ValueError):
            with self.subTest(failure=failure.__name__):
                asyncio.run(run(failure))

    def test_probe_stream_preflight_rejects_before_provider_call(self):
        from probe_adapter import execute_stream
        requests = []

        def handler(request):
            requests.append(request)
            return httpx2.Response(500)

        async def run():
            async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
                with patch.dict('os.environ', {}, clear=True):
                    with self.assertRaisesRegex(ProbeFailure, 'Missing required credential'):
                        await execute_stream('http://double.invalid/v1', credential_env='EXE004_KEY',
                                             emit=lambda event: None, http_client=http)
                with patch.dict('os.environ', {'EXE004_KEY': 'synthetic-key'}):
                    with self.assertRaisesRegex(ProbeFailure, 'Unsupported required constraint'):
                        await execute_stream('http://double.invalid/v1', credential_env='EXE004_KEY',
                                             required_constraints=('unknown',), emit=lambda event: None,
                                             http_client=http)
        asyncio.run(run())
        self.assertEqual(requests, [])

    def test_probe_stream_http_failure_category_is_sanitized(self):
        from probe_adapter import execute_stream
        async def run():
            def handler(request):
                return httpx2.Response(401, json={'error': {'message': 'synthetic-secret',
                                                             'type': 'invalid_api_key', 'code': 'invalid_api_key'}})
            async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
                with patch.dict('os.environ', {'EXE004_KEY': 'synthetic-secret'}):
                    with self.assertRaises(ProbeFailure) as caught:
                        await execute_stream('http://double.invalid/v1', credential_env='EXE004_KEY',
                                             emit=lambda event: None, http_client=http)
            self.assertEqual(caught.exception.category, 'authentication')
            self.assertIsNone(caught.exception.__context__)
            self.assertNotIn('synthetic-secret', ''.join(traceback.format_exception(caught.exception)))
        asyncio.run(run())

    def test_probe_stream_cancellation_closes_and_records_unknown(self):
        from probe_adapter import execute_stream
        class Body(httpx2.AsyncByteStream):
            closed = False

            async def __aiter__(self):
                chunk = {'id': 'stream-1', 'object': 'chat.completion.chunk', 'created': 123,
                         'model': 'reported-model', 'choices': [{'index': 0,
                         'delta': {'role': 'assistant', 'content': 'partial'}, 'finish_reason': None}]}
                yield ('data: ' + json.dumps(chunk) + '\n\n').encode()
                waiting.set()
                await asyncio.Event().wait()

            async def aclose(self):
                self.closed = True

        async def run():
            nonlocal waiting
            waiting = asyncio.Event()
            body, requests, failed = Body(), [], []
            def handler(request):
                requests.append(request)
                return httpx2.Response(200, headers={'content-type': 'text/event-stream'}, stream=body)
            async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
                with patch.dict('os.environ', {'EXE004_KEY': 'synthetic-key'}):
                    task = asyncio.create_task(execute_stream('http://double.invalid/v1', credential_env='EXE004_KEY',
                                                              emit=lambda event: None, failed_attempts=failed,
                                                              http_client=http))
                    await asyncio.wait_for(waiting.wait(), timeout=5)
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
            self.assertEqual(len(requests), 1)
            self.assertEqual(len(failed), 1)
            self.assertIsNone(failed[0].cost)
            self.assertTrue(body.closed)
        waiting = None
        asyncio.run(run())

    def test_interrupted_stream_has_partial_text_and_no_final_usage(self):
        class BrokenBody(httpx2.AsyncByteStream):
            closed = False

            async def __aiter__(self):
                chunk = {'id': 'stream-1', 'object': 'chat.completion.chunk', 'created': 123,
                         'model': 'reported-model', 'choices': [{'index': 0,
                         'delta': {'role': 'assistant', 'content': 'partial'}, 'finish_reason': None}]}
                yield ('data: ' + json.dumps(chunk) + '\n\n').encode()
                raise httpx2.ReadError('synthetic interrupted stream')

            async def aclose(self):
                self.closed = True

        async def run():
            body = BrokenBody()
            transport = httpx2.MockTransport(lambda request: httpx2.Response(
                200, headers={'content-type': 'text/event-stream'}, stream=body))
            async with httpx2.AsyncClient(transport=transport) as http:
                async with AsyncOpenAI(base_url='http://double.invalid/v1', api_key='synthetic-key',
                                       max_retries=0, http_client=http) as client:
                    model = OpenAIChatModel('requested-model', provider=OpenAICompatibleProvider('double', openai_client=client))
                    events = []
                    async with direct.model_request_stream(model, [ModelRequest.user_text_prompt('hi')]) as stream:
                        with self.assertRaises(ModelConnectionError):
                            async for event in stream:
                                events.append(event)
                        partial = stream.get()
                    self.assertTrue(body.closed)
                    self.assertIn('partial', str(events))
                    self.assertIn('partial', str(partial.parts))
                    # Interruption occurred before a terminal usage frame; this zero marker
                    # must not be interpreted as evidence that usage was measured.
                    self.assertEqual(partial.usage.unmeasured_requests, 0)
                    self.assertIsNone(partial.usage.cost)

        asyncio.run(run())


if __name__ == '__main__':
    unittest.main(verbosity=2)

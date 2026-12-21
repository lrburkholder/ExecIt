import asyncio
import json
import unittest

import httpx2

from execit import Execution, Generation, Message, ReasoningEffort, Request, Target
from support.chat_completions import chunk, completion, event_stream


class OllamaPortTests(unittest.TestCase):
    def execute(self, endpoint, *, stream=False, response=None, effort=ReasoningEffort.NONE, retries=0):
        calls = []

        def peer(http):
            calls.append((str(http.url), dict(http.headers), json.loads(http.content)))
            if response is not None:
                return response
            if stream:
                return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                                       content=event_stream([chunk({"content": "ok"}, finish_reason="stop")]))
            return httpx2.Response(200, json=completion())

        request = Request("port", Target("ollama", "qwen3.5:9b", endpoint),
                          (Message("user", "hello"),), None, (),
                          Generation(reasoning_effort=effort), retry_allowance=retries)
        result = asyncio.run(Execution(request, stream=stream, _transport=httpx2.MockTransport(peer)).run())
        return result, calls

    def test_selected_ports_dispatch_in_both_modes(self):
        for port in (1, 11434, 11435, 65535):
            for stream in (False, True):
                with self.subTest(port=port, stream=stream):
                    endpoint = f"http://127.0.0.1:{port}/v1"
                    result, calls = self.execute(endpoint, stream=stream)
                    self.assertEqual(result.status, "completed")
                    self.assertEqual(len(result.attempts), 1)
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(calls[0][0], endpoint + "/chat/completions")
                    self.assertNotIn("authorization", calls[0][1])
                    self.assertEqual(calls[0][2]["reasoning_effort"], "none")

    def test_invalid_endpoints_fail_before_dispatch(self):
        for endpoint in (None, "http://127.0.0.1/v1", "http://127.0.0.1:0/v1",
                         "http://127.0.0.1:65536/v1", "http://127.0.0.1:011435/v1",
                         "http://localhost:11435/v1", "http://127.0.0.2:11435/v1",
                         "http://user@127.0.0.1:11435/v1", "https://127.0.0.1:11435/v1",
                         "http://127.0.0.1:11435/v1/", "http://127.0.0.1:11435/v1?x=1",
                         "http://127.0.0.1:11435/v1#fragment", "http://127.0.0.1:11435/v1\n"):
            for stream in (False, True):
                with self.subTest(endpoint=endpoint, stream=stream):
                    result, calls = self.execute(endpoint, stream=stream)
                    self.assertEqual(result.failure.detail, "unsupported_target")
                    self.assertEqual(len(result.attempts), 0)
                    self.assertEqual(calls, [])

    def test_existing_model_default_applies_to_selected_port(self):
        result, calls = self.execute("http://127.0.0.1:11435/v1", effort=None)
        self.assertEqual(result.status, "completed")
        self.assertEqual(calls[0][2]["reasoning_effort"], "none")

    def test_redirect_and_failure_do_not_fallback(self):
        for stream in (False, True):
            for response in (httpx2.Response(307, headers={"location": "http://127.0.0.1:11434/v1/chat/completions"}),
                             httpx2.Response(503)):
                with self.subTest(stream=stream, status=response.status_code):
                    result, calls = self.execute("http://127.0.0.1:11435/v1", stream=stream,
                                                 response=response, retries=2)
                    self.assertEqual(result.status, "failed")
                    self.assertEqual(len(result.attempts), 1)
                    self.assertEqual([call[0] for call in calls], ["http://127.0.0.1:11435/v1/chat/completions"])

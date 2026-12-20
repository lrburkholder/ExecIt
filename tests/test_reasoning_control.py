import asyncio
import json
import unittest

import httpx2

from execit import Execution, Generation, Message, ReasoningEffort, Request, Target
from support.chat_completions import chunk, completion, event_stream


class ReasoningControlTests(unittest.TestCase):
    def execute(self, model, setting, *, stream=False, provider="ollama"):
        bodies, reports = [], []
        def peer(http):
            bodies.append(json.loads(http.content))
            if stream:
                wire = event_stream([chunk({"content": "ok"}, finish_reason="stop")])
                return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=wire)
            return httpx2.Response(200, json=completion())

        endpoint = "http://127.0.0.1:11434/v1" if provider == "ollama" else None
        request = Request("request", Target(provider, model, endpoint), (Message("user", "private prompt"),),
                          None if provider == "ollama" else "credential-ref", (),
                          Generation(reasoning_effort=setting), retry_allowance=0)
        result = asyncio.run(Execution(request, stream=stream, _transport=httpx2.MockTransport(peer),
                                       sink=reports.append).run())
        return result, reports[0], bodies

    def test_explicit_setting_for_canonical_and_alias_both_modes(self):
        for model in ("qwen3.5:9b", "qwen3.5:9b-q4_K_M", "team/custom-alias:v2"):
            for stream in (False, True):
                with self.subTest(model=model, stream=stream):
                    result, evidence, bodies = self.execute(model, ReasoningEffort.NONE, stream=stream)
                    self.assertEqual(result.status, "completed")
                    self.assertEqual(bodies[0]["model"], model)
                    self.assertEqual(bodies[0]["reasoning_effort"], "none")
                    self.assertEqual(evidence.requested_reasoning_effort, ReasoningEffort.NONE)
                    self.assertIsNone(evidence.observed_reasoning_effort)
                    self.assertNotIn("private prompt", repr(evidence))

    def test_compatibility_defaults_are_unchanged(self):
        for model, expected in (("qwen3.5:9b", "none"), ("qwen3.5:9b-q4_K_M", None)):
            result, evidence, bodies = self.execute(model, None)
            self.assertEqual(bodies[0].get("reasoning_effort"), expected)
            self.assertIsNone(evidence.requested_reasoning_effort)
            self.assertIsNone(evidence.observed_reasoning_effort)

    def test_unsupported_values_and_routes_fail_before_dispatch_without_echo(self):
        for model, value, provider in (("qwen3.5:9b", "private-secret", "ollama"),
                                       ("model", ReasoningEffort.NONE, "openai")):
            result, evidence, bodies = self.execute(model, value, provider=provider)
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.failure.phase, "preflight")
            self.assertEqual(bodies, [])
            self.assertNotIn("private-secret", repr(evidence))


if __name__ == "__main__":
    unittest.main()

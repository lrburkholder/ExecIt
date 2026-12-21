import asyncio
import unittest

try:
    import httpx2
    import pydantic_ai
except ModuleNotFoundError as exc:
    if exc.name not in ("httpx2", "pydantic_ai"):
        raise
    httpx2 = None

from execit import Constraint, Execution, Message, Request, Target


@unittest.skipUnless(httpx2, "Pydantic AI and httpx2 are required")
class RejectionDiagnosticsTests(unittest.TestCase):
    def test_unqualified_codes_remain_generic_and_sanitized(self):
        targets = (
            Target("openai", "model"),
            Target("ollama", "qwen3.5:9b", "http://127.0.0.1:11434/v1"),
            Target("groq", "openai/gpt-oss-20b", "https://api.groq.com/openai/v1"),
        )
        errors = (
            {"message": "BODY_SECRET", "code": "context_length_exceeded"},
            {"message": "BODY_SECRET"},
            {"message": "BODY_SECRET", "code": None},
            {"message": "BODY_SECRET", "code": {"nested": "CODE_SECRET"}},
            {"message": "BODY_SECRET", "code": "UNKNOWN_CODE_SECRET"},
        )
        for target in targets:
            for stream in (False, True):
                for error in errors:
                    with self.subTest(provider=target.provider, stream=stream, error=error):
                        calls = []

                        def peer(request):
                            calls.append(request)
                            return httpx2.Response(400, json={"error": error, "raw": "RAW_SECRET"})

                        async def run():
                            request = Request("safe-id", target, (Message("user", "PROMPT_SECRET"),),
                                              None if target.provider == "ollama" else "key-ref",
                                              (Constraint.NO_RETRIES,), retry_allowance=0)
                            transport = httpx2.MockTransport(peer)
                            return await Execution(request, credential_resolver=lambda _: "KEY_SECRET",
                                                   _transport=transport, stream=stream).run()

                        report = asyncio.run(run())
                        self.assertEqual(report.status, "failed")
                        self.assertEqual((report.failure.category, report.failure.detail,
                                          report.failure.retryability), ("provider", "rejected", "no"))
                        self.assertEqual(len(report.attempts), 1)
                        self.assertEqual(report.attempts[0].failure, report.failure)
                        self.assertEqual(len(calls), 1)
                        for marker in ("BODY_SECRET", "RAW_SECRET", "PROMPT_SECRET", "KEY_SECRET",
                                       "CODE_SECRET", "UNKNOWN_CODE_SECRET"):
                            self.assertNotIn(marker, repr(report))

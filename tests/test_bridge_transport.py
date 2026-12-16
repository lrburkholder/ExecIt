"""Safety properties of the contract bridge's test-only transport."""
import asyncio
import unittest

try:
    import httpx2
    from support.bridge_transport import BeforeSendFailure, LoopbackTransport
except ModuleNotFoundError as exc:
    if exc.name != "httpx2":
        raise
    httpx2 = None
from support.protocol_double import ProtocolDouble, Response


@unittest.skipUnless(httpx2, "httpx2 is required for the bridge transport")
class BridgeTransportTests(unittest.TestCase):
    def test_routes_only_the_expected_api_request_to_the_double(self):
        async def run(url):
            async with httpx2.AsyncClient(transport=LoopbackTransport(url), trust_env=False) as client:
                response = await client.post("https://api.openai.com/v1/chat/completions", json={"test": True})
                self.assertEqual(response.status_code, 200)
                with self.assertRaises(ValueError):
                    await client.post("https://other.invalid/v1/chat/completions")
                with self.assertRaises(ValueError):
                    await client.post("https://api.openai.com/v1/other")

        with ProtocolDouble([Response(200, {})]) as server:
            asyncio.run(run(server.url + "/v1"))
            self.assertEqual(len(server.requests), 1)
            self.assertEqual(server.requests[0].path, "/v1/chat/completions")

    def test_failure_occurs_before_any_bytes_are_sent(self):
        async def run(url):
            async with httpx2.AsyncClient(transport=LoopbackTransport(url, before_send_failures=1), trust_env=False) as client:
                with self.assertRaises(BeforeSendFailure):
                    await client.post("https://api.openai.com/v1/chat/completions")
                await client.post("https://api.openai.com/v1/chat/completions")

        with ProtocolDouble([Response(200, {})]) as server:
            asyncio.run(run(server.url + "/v1"))
            self.assertEqual(len(server.requests), 1)

    def test_rejects_non_loopback_destination(self):
        for url in ("http://localhost/v1", "https://127.0.0.1/v1", "http://127.0.0.2/v1",
                    "http://127.0.0.1/v1?credential=secret", "http://user@127.0.0.1/v1"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                LoopbackTransport(url)

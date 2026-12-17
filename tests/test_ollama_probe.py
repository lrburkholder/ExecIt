import asyncio
import io
import json
import unittest
from contextlib import redirect_stdout

from support.protocol_double import ProtocolDouble, Response
from test_direct_contract import chunk, completion, event_stream


class OllamaProbeTests(unittest.TestCase):
    def test_output_is_printed_and_saved_for_each_mode(self):
        from qualification.exe024.ollama_probe import run_probe
        from support.bridge_transport import LoopbackTransport

        model = "qwen3.5:4b"
        frames = [dict(chunk({"role": "assistant", "content": "hel"}), model=model),
                  dict(chunk({"content": "lo"}, finish_reason="stop"), model=model)]
        stream = Response(200, event_stream(frames), {"Content-Type": "text/event-stream"})
        saved = io.StringIO()
        console = io.StringIO()

        async def run(server):
            async with LoopbackTransport(server.url + "/v1", provider="ollama") as transport:
                return await run_probe(model, saved, transport=transport)

        with ProtocolDouble([Response(200, dict(completion(), model=model)), stream, stream]) as server:
            with redirect_stdout(console):
                self.assertTrue(asyncio.run(run(server)))
        rows = [json.loads(line) for line in saved.getvalue().splitlines()]
        self.assertEqual([row["mode"] for row in rows], ["normal", "stream", "cancel"])
        self.assertEqual([row["content"] for row in rows], ["hello", "hello", "hel"])
        self.assertEqual(rows[-1]["status"], "cancelled")
        self.assertEqual(console.getvalue().count("hello"), 2)

    def test_unsuccessful_probe_preserves_failure_and_stops(self):
        from qualification.exe024.ollama_probe import run_probe

        saved = io.StringIO()
        with redirect_stdout(io.StringIO()):
            self.assertFalse(asyncio.run(run_probe("unsupported-tag", saved)))
        self.assertEqual(json.loads(saved.getvalue())["failure"]["detail"], "unsupported_target")

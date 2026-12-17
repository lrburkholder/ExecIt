import asyncio
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from qualification.exe024 import ollama_probe
from support.bridge_transport import LoopbackTransport
from support.protocol_double import ProtocolDouble, Response
from test_direct_contract import chunk, completion, event_stream


class OllamaProbeTests(unittest.TestCase):
    async def run_with_peer(self, server, model, output):
        async with LoopbackTransport(server.url + "/v1", provider="ollama") as transport:
            return await ollama_probe.run_probe(model, output, transport=transport)

    def test_cli_passes_an_unlisted_model_unchanged(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
                ollama_probe, "run_probe", return_value=True) as probe:
            output = Path(directory) / "results.jsonl"
            self.assertEqual(ollama_probe.main(["team/custom-model:v2", "--output", str(output)]), 0)
            self.assertEqual(probe.await_args.args[0], "team/custom-model:v2")

    def test_output_is_printed_and_saved_for_each_mode(self):
        model = "team/custom-model:v2"
        frames = [dict(chunk({"role": "assistant", "content": "hel"}), model=model),
                  dict(chunk({"content": "lo"}, finish_reason="stop"), model=model)]
        stream = Response(200, event_stream(frames), {"Content-Type": "text/event-stream"})
        saved = io.StringIO()
        console = io.StringIO()

        with ProtocolDouble([Response(200, dict(completion(), model=model)), stream, stream]) as server:
            with redirect_stdout(console):
                self.assertTrue(asyncio.run(self.run_with_peer(server, model, saved)))
        rows = [json.loads(line) for line in saved.getvalue().splitlines()]
        self.assertEqual([row["mode"] for row in rows], ["normal", "stream", "cancel"])
        self.assertEqual([row["content"] for row in rows], ["hello", "hello", "hel"])
        self.assertEqual(rows[-1]["status"], "cancelled")
        self.assertEqual(console.getvalue().count("hello"), 2)

    def test_unsuccessful_probe_preserves_failure_and_stops(self):
        saved = io.StringIO()
        with ProtocolDouble([Response(404, {"error": {"message": "model missing"}})]) as server:
            with redirect_stdout(io.StringIO()):
                self.assertFalse(asyncio.run(self.run_with_peer(server, "missing-tag", saved)))
            self.assertEqual(len(server.requests), 1)
        self.assertEqual(json.loads(saved.getvalue())["failure"]["category"], "provider")

"""Verify the local protocol fixture used by direct inference regressions."""

import json
from http.client import IncompleteRead
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from support.protocol_double import ProtocolDouble, Response


class ProtocolDoubleTests(unittest.TestCase):
    def test_records_requests_and_returns_scripted_responses(self):
        with ProtocolDouble([Response(429, {"error": {"code": "rate_limit"}}),
                             Response(200, {"id": "response-1"})]) as server:
            request = Request(server.url + "/v1/chat/completions", data=b'{"model":"test"}',
                              headers={"Content-Type": "application/json"}, method="POST")
            with self.assertRaises(HTTPError) as error:
                urlopen(request, timeout=2)
            self.assertEqual(error.exception.code, 429)
            error.exception.close()
            with urlopen(request, timeout=2) as response:
                self.assertEqual(json.load(response), {"id": "response-1"})
            self.assertEqual([item.path for item in server.requests],
                             ["/v1/chat/completions", "/v1/chat/completions"])
            self.assertEqual(server.requests[0].body, {"model": "test"})

    def test_can_interrupt_a_response_after_partial_bytes(self):
        with ProtocolDouble([Response(200, b"partial", interrupt=True)]) as server:
            request = Request(server.url + "/stream", data=b"{}", method="POST")
            with urlopen(request, timeout=2) as response:
                with self.assertRaises(IncompleteRead) as error:
                    response.read()
            self.assertEqual(error.exception.partial, b"partial")

    def test_can_hold_a_response_until_released(self):
        with ProtocolDouble([Response(200, {"id": "released"}, hold=True)]) as server:
            received = []

            def client():
                request = Request(server.url + "/wait", data=b"{}", method="POST")
                with urlopen(request, timeout=3) as response:
                    received.append(json.load(response))

            thread = Thread(target=client)
            thread.start()
            try:
                self.assertTrue(server.request_received.wait(2))
                self.assertEqual(received, [])
                server.release()
                thread.join(2)
                self.assertFalse(thread.is_alive())
                self.assertEqual(received, [{"id": "released"}])
            finally:
                server.release()
                thread.join(3)


if __name__ == "__main__":
    unittest.main()

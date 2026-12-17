import unittest

from execit._sse import _SSECompletionTracker


class CompletionTrackerTests(unittest.TestCase):
    def test_completion_is_independent_of_chunk_boundaries(self):
        for newline in (b"\n", b"\r", b"\r\n"):
            payload = newline.join((b": comment", b"data:[DONE]", b"", b""))
            for split in range(len(payload) + 1):
                with self.subTest(newline=newline, split=split):
                    tracker = _SSECompletionTracker()
                    tracker.feed(payload[:split])
                    tracker.feed(payload[split:])
                    self.assertTrue(tracker.done)

    def test_invalid_event_does_not_hide_next_completion(self):
        for line in (b"data: " + b"x" * 200, b"data: " + b"x" * 17, b"data:", b":" + b"x" * 128):
            with self.subTest(line=line):
                tracker = _SSECompletionTracker()
                for byte in line + b"\r\ndata: [DONE]\r\n\r\n":
                    tracker.feed(bytes([byte]))
                self.assertFalse(tracker.done)
                tracker.feed(b"data: [DONE]\n\n")
                self.assertTrue(tracker.done)

    def test_sse_completion_marker_must_be_a_complete_standalone_event(self):
        tracker = _SSECompletionTracker()
        for chunk in (b"data: [DO", b"NE]\r\n", b"\r\n"):
            tracker.feed(chunk)
        self.assertTrue(tracker.done)
        tracker = _SSECompletionTracker()
        for chunk in (b"data: [DONE]\r", b"\r"):
            tracker.feed(chunk)
        self.assertTrue(tracker.done)
        for payload in (b"data: [DONE]\n", b"data:\ndata: [DONE]\n\n",
                        b"data: [DONE]\ndata: more\n\n"):
            with self.subTest(payload=payload):
                tracker = _SSECompletionTracker()
                tracker.feed(payload)
                self.assertFalse(tracker.done)

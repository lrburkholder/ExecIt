"""Bounded recognition of the Chat Completions SSE completion marker."""

import re


_LINE_END = re.compile(rb"\r\n?|\n")
_MAX_LINE = 128


class _SSECompletionTracker:
    """Recognize a complete [DONE] event across arbitrary transport chunks."""

    def __init__(self):
        self.done = False
        self._after_cr = False
        self._line = bytearray()
        self._discard_line = False
        self._marker = False
        self._invalid_event = False

    def feed(self, chunk: bytes):
        if self.done or not chunk:
            return
        # A CR at the end of the previous chunk already terminated its line.
        start = 1 if self._after_cr and chunk.startswith(b"\n") else 0
        self._after_cr = chunk.endswith(b"\r")
        for match in _LINE_END.finditer(chunk, start):
            self._append(chunk, start, match.start())
            self._end_line()
            if self.done:
                return
            start = match.end()
        self._append(chunk, start, len(chunk))

    def _append(self, chunk, start, end):
        if len(self._line) + end - start > _MAX_LINE:
            self._discard_line = True
        elif not self._discard_line:
            self._line.extend(chunk[start:end])

    def _end_line(self):
        if self._discard_line:
            self._invalid_event = True
        elif not self._line:
            self.done = self._marker and not self._invalid_event
            self._marker = False
            self._invalid_event = False
        elif self._line.startswith(b"data:"):
            # Multiple data fields join with LF, so only one can match [DONE].
            if self._marker or self._line not in (b"data:[DONE]", b"data: [DONE]"):
                self._invalid_event = True
            else:
                self._marker = True
        self._line.clear()
        self._discard_line = False

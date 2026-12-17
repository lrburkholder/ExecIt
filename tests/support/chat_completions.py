"""Synthetic Chat Completions payloads shared by the adapter and contract tests."""

import json


def completion(usage=None):
    payload = {
        "id": "response-1", "object": "chat.completion", "created": 123,
        "model": "reported-model", "choices": [{"index": 0,
            "message": {"role": "assistant", "content": "hello"}, "finish_reason": "stop"}],
    }
    if usage is not None:
        payload["usage"] = usage
    return payload


def chunk(delta, *, finish_reason=None, model="reported-model", response_id="response-1"):
    return {"id": response_id, "object": "chat.completion.chunk", "created": 123,
            "model": model, "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}


def usage_chunk(usage):
    return dict(chunk({}), choices=[], usage=usage)


def event_stream(frames, *, done=True):
    data = b"".join(("data: " + json.dumps(frame) + "\n\n").encode() for frame in frames)
    return data + (b"data: [DONE]\n\n" if done else b"")

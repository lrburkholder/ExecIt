"""Experimental single-attempt Chat Completions adapter.

The caller must enforce preflight, deadlines, cleanup and evidence delivery.
The transport parameter is a private test seam, not a supported endpoint API.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import asyncio
import inspect
from json import JSONDecodeError
import re
from importlib.metadata import PackageNotFoundError, version

import httpx2
from openai import AsyncOpenAI
from pydantic_ai import direct
from pydantic_ai.exceptions import (ModelAPIError, ModelConnectionError, ModelHTTPError, ModelInvalidResponseError,
                                    ModelQuotaExceededError, ModelRateLimitError, ModelTimeoutError)
from pydantic_ai.messages import (ModelRequest, ModelResponse, SystemPromptPart,
                                 TextPart, UserPromptPart, ThinkingPart, PartStartEvent,
                                 PartDeltaEvent, TextPartDelta, ThinkingPartDelta)
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIStreamedResponse
from pydantic_ai.providers.openai import OpenAIProvider

from .request import Failure, _GROQ, _OLLAMA_ENDPOINT, _OLLAMA_TARGETS, _QWEN35_TARGETS
from ._retry import is_before_send
from .evidence import Attempt, BackendIdentity
from .events import OutputPart, StreamEvent


@dataclass(frozen=True)
class AttemptResult:
    status: str
    attempts: tuple[Attempt, ...]
    failure: Failure | None = None
    content: str | None = None
    reported_model: str | None = None
    response_id: str | None = None
    before_send: bool = False
    backend: BackendIdentity | None = None
    finish_reason: str | None = None
    output_parts: tuple[OutputPart, ...] = ()


class _SSECompletionTracker:
    """Recognize a complete SSE [DONE] event without retaining response bodies."""
    def __init__(self):
        self.done = False
        self._line = bytearray()
        self._discard_line = False
        self._data = bytearray()
        self._has_data = False
        self._invalid_event = False
        self._after_cr = False

    def feed(self, chunk):
        offset = 0
        while offset < len(chunk):
            if self._after_cr:
                self._after_cr = False
                if chunk[offset] == 10:
                    offset += 1
                    if offset == len(chunk):
                        break
            cr = chunk.find(b"\r", offset)
            lf = chunk.find(b"\n", offset)
            endpoints = [position for position in (cr, lf) if position >= 0]
            end = min(endpoints) if endpoints else len(chunk)
            part = chunk[offset:end]
            if not self._discard_line:
                if len(self._line) + len(part) > 128:
                    self._line.clear()
                    self._discard_line = True
                else:
                    self._line.extend(part)
            if end == len(chunk):
                break
            self._after_cr = chunk[end] == 13
            offset = end + 1
            if self._discard_line:
                self._invalid_event = True
            else:
                line = bytes(self._line)
                if not line:
                    if not self._invalid_event and self._data == b"[DONE]":
                        self.done = True
                    self._data.clear()
                    self._has_data = False
                    self._invalid_event = False
                elif line.startswith(b"data:"):
                    value = line[5:]
                    if value.startswith(b" "):
                        value = value[1:]
                    if self._has_data:
                        self._data.extend(b"\n")
                    self._data.extend(value)
                    self._has_data = True
                    if len(self._data) > 16:
                        self._data.clear()
                        self._invalid_event = True
            self._line.clear()
            self._discard_line = False


class _TrackingStream(httpx2.AsyncByteStream):
    def __init__(self, stream, tracker):
        self._stream = stream
        self._tracker = tracker

    async def __aiter__(self):
        async for chunk in self._stream:
            self._tracker.feed(chunk)
            yield chunk

    async def aclose(self):
        await self._stream.aclose()


class _CompatibleClient(AsyncOpenAI):
    @property
    def default_headers(self):
        # Do not forward OpenAI organization, project or environment custom
        # headers to another service. The SDK adds bearer auth separately.
        return {"Accept": "application/json", "Content-Type": "application/json"}


def _chat_client(target, credential, http):
    # Use only fixed destinations, including when called through a test transport.
    if target.provider == "openai":
        return AsyncOpenAI(base_url="https://api.openai.com/v1", api_key=credential,
                           max_retries=0, http_client=http)
    if target in _OLLAMA_TARGETS:
        # The SDK requires a value. The transport strips it before dispatch.
        return _CompatibleClient(base_url=_OLLAMA_ENDPOINT, api_key="keyless", max_retries=0, http_client=http)
    if target == _GROQ:
        return _CompatibleClient(base_url=_GROQ.endpoint, api_key=credential, max_retries=0, http_client=http)
    raise ValueError("Unsupported target")


class _TrackingTransport(httpx2.AsyncBaseTransport):
    """Observe completion while retaining the caller's transport ownership."""
    def __init__(self, transport, *, owned, tracker, keyless):
        self.transport = transport
        self.owned = owned
        self.tracker = tracker
        self.keyless = keyless

    async def handle_async_request(self, request):
        if self.keyless:
            request.headers.pop("Authorization", None)
        response = await self.transport.handle_async_request(request)
        if self.tracker is not None:
            response.stream = _TrackingStream(response.stream, self.tracker)
        return response

    async def aclose(self):
        if self.owned:
            await self.transport.aclose()


class _UnsupportedResponse(Exception):
    pass


class _IncompleteStream(Exception):
    pass


def _counters(usage):
    values = tuple(getattr(usage, name, None) if usage is not None else None
                   for name in ("prompt_tokens", "completion_tokens", "total_tokens"))
    if any(value is not None and (type(value) is not int or value < 0) for value in values):
        raise ValueError("Invalid usage")
    return values


def _latest_counters(frames):
    """Select only agreeing observations when frame scope is unqualified."""
    if not frames:
        return (None, None, None)
    selected = []
    for index in range(3):
        values = [frame[index] for frame in frames if frame[index] is not None]
        conflict = len(set(values)) > 1
        selected.append(None if conflict else frames[-1][index])
    return tuple(selected)


class _ObservedStream(OpenAIStreamedResponse):
    async def validate_chunks(self):
        self.observed_frames = []
        self.identity_frames = []
        self.saw_finish_reason = False
        self.finish_reasons = []
        async for chunk in super().validate_chunks():
            self.identity_frames.append((chunk.model, chunk.id))
            if any(choice.index == 0 and choice.finish_reason is not None for choice in chunk.choices):
                self.saw_finish_reason = True
                self.finish_reasons.extend(choice.finish_reason for choice in chunk.choices
                                           if choice.index == 0 and choice.finish_reason is not None)
            if chunk.usage is not None:
                values = _counters(chunk.usage)
                self.observed_frames.append(values)
                if None in values:
                    chunk = chunk.model_copy(update={"usage": None})
            yield chunk


def _safe_identity(value, credential):
    if (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,256}", value)
            or (credential is not None and credential in value)):
        return None
    return value


def _stream_identity(streamed, credential):
    frames = getattr(streamed, "identity_frames", ()) if streamed is not None else ()
    observations = tuple((_safe_identity(model, credential), _safe_identity(response_id, credential))
                         for model, response_id in frames)
    def agreed(index):
        values = {frame[index] for frame in observations if frame[index] is not None}
        return next(iter(values)) if len(values) == 1 else None
    return agreed(0), agreed(1), observations


def _observed_finish_reasons(response, streamed, credential):
    if streamed is not None:
        values = getattr(streamed, "finish_reasons", ())
    elif response is not None:
        values = ((response.provider_details or {}).get("finish_reason"),)
    else:
        values = ()
    return tuple(safe for value in values if (safe := _safe_identity(value, credential)) is not None)


def _agreed_finish_reason(observations):
    values = set(observations)
    return next(iter(values)) if len(values) == 1 else None


def _qualified_connect_failure(exc, *, owned_transport, streamed, backend_version):
    """Recognize the pinned backend's documented pre-send connect failure."""
    if (not owned_transport or streamed is not None or exc.in_stream or
            isinstance(exc, ModelTimeoutError) or exc.phase != "connect" or backend_version != "2.79.0"):
        return False
    try:
        return (version("openai") == "3.65.0" and version("httpx2") == "2.18.0"
                and version("httpcore2") == "2.18.0")
    except PackageNotFoundError:
        return False


class _ObservedModel(OpenAIChatModel):
    observed_usage = None

    @property
    def streamed_response_cls(self):
        return _ObservedStream

    def validate_completion(self, response):
        usage = response.usage
        values = _counters(usage)
        if None in values:
            response = response.model_copy(update={"usage": None})
        result = super().validate_completion(response)
        self.observed_usage = values
        return result


async def execute_once(request, credential, *, transport=None, on_attempt=None, stream=False, on_event=None,
                       on_interrupted=None):
    """Issue one direct request; no retry or raw provider error is exposed."""
    started = datetime.now(timezone.utc)
    failure = None
    response = None
    observed = None
    initiated = False
    streamed = None
    content_parts = []
    output_parts = []
    callback_failed = False
    before_send = False
    owned_transport = transport is None
    tracker = _SSECompletionTracker() if stream else None
    try:
        backend_version = version("pydantic-ai-slim")
    except PackageNotFoundError:
        backend_version = None
    backend = BackendIdentity("pydantic-ai-slim", backend_version)
    try:
        messages = []
        for message in request.messages:
            if message.role == "assistant":
                messages.append(ModelResponse(parts=[TextPart(content=message.content)]))
            else:
                part = SystemPromptPart if message.role == "system" else UserPromptPart
                messages.append(ModelRequest(parts=[part(content=message.content)]))
        settings = {}
        for name, value in (("max_tokens", request.generation.max_output_tokens),
                            ("temperature", request.generation.temperature),
                            ("top_p", request.generation.top_p)):
            if value is not None:
                settings[name] = value
        if request.target == _GROQ:
            settings["extra_body"] = {"include_reasoning": False}
        elif request.target in _QWEN35_TARGETS:
            # Keep Qwen3.5 in text mode for both streaming and non-streaming calls.
            settings["extra_body"] = {"reasoning_effort": "none"}
        client_transport = _TrackingTransport(
            transport if transport is not None else httpx2.AsyncHTTPTransport(retries=0, trust_env=False),
            owned=owned_transport, tracker=tracker, keyless=request.target in _OLLAMA_TARGETS)
        async with httpx2.AsyncClient(transport=client_transport, trust_env=False, follow_redirects=False) as http:
            async with _chat_client(request.target, credential, http) as client:
                model = _ObservedModel(request.target.model, provider=OpenAIProvider(openai_client=client))
                started = datetime.now(timezone.utc)
                initiated = True
                if on_attempt is not None:
                    on_attempt(started)
                if stream:
                    async with direct.model_request_stream(model, messages, model_settings=settings) as streamed:
                        async for event in streamed:
                            part = event.part if isinstance(event, PartStartEvent) else event.delta if isinstance(event, PartDeltaEvent) else None
                            if isinstance(part, (TextPart, TextPartDelta)):
                                text = part.content if isinstance(part, TextPart) else part.content_delta
                                kind = "content"
                            elif isinstance(part, (ThinkingPart, ThinkingPartDelta)):
                                text = part.content if isinstance(part, ThinkingPart) else part.content_delta
                                kind = "reasoning"
                            else:
                                if isinstance(event, (PartStartEvent, PartDeltaEvent)):
                                    raise _UnsupportedResponse
                                continue
                            if text:
                                output_parts.append(OutputPart(kind, text))
                                if kind == "content":
                                    content_parts.append(text)
                                if on_event is not None:
                                    try:
                                        callback_result = on_event(StreamEvent(kind, text))
                                        if inspect.isawaitable(callback_result):
                                            await callback_result
                                    except Exception:
                                        callback_failed = True
                                        break
                        if not callback_failed and not (tracker.done or getattr(streamed, "saw_finish_reason", False)):
                            raise _IncompleteStream
                        response = streamed.get()
                        frames = getattr(streamed, "observed_frames", ())
                        observed = _latest_counters(frames)
                else:
                    response = await direct.model_request(model, messages, model_settings=settings)
                    observed = model.observed_usage
                    if any(not isinstance(part, TextPart) for part in response.parts):
                        raise _UnsupportedResponse
    except asyncio.CancelledError:
        if initiated and on_interrupted is not None:
            frames = getattr(streamed, "observed_frames", ()) if streamed is not None else ()
            partial = _latest_counters(frames)
            reported_model, response_id, identities = _stream_identity(streamed, credential)
            finish_observations = _observed_finish_reasons(None, streamed, credential)
            finish_reason = _agreed_finish_reason(finish_observations)
            failure = Failure("cancelled", "Execution cancelled", phase="provider")
            attempt = Attempt(1, started, datetime.now(timezone.utc), "cancelled", partial[0], partial[1],
                              failure, "interrupted" if stream else "not_streamed", tuple(frames),
                              reported_model, response_id, identities, finish_reason, finish_observations)
            on_interrupted(AttemptResult("cancelled", (attempt,), failure,
                                         content="".join(content_parts) if content_parts else None,
                                         reported_model=reported_model, response_id=response_id, backend=backend,
                                         finish_reason=finish_reason, output_parts=tuple(output_parts)))
        raise
    except ModelQuotaExceededError:
        failure = Failure("provider", "Provider request failed", phase="provider", detail="quota")
    except ModelRateLimitError:
        failure = Failure("provider", "Provider request failed", phase="provider", retryability="unknown",
                          detail="rate_limit")
    except ModelHTTPError as exc:
        category = "authentication" if exc.status_code in (401, 403) else "provider"
        detail = ("authentication" if category == "authentication" else
                  "rate_limit" if exc.status_code == 429 else
                  "timeout" if exc.status_code == 408 else
                  "server" if 500 <= exc.status_code <= 599 else "rejected")
        retryability = "unknown" if detail in ("rate_limit", "server", "timeout") else "no"
        failure = Failure(category, "Provider request failed", phase="provider", retryability=retryability,
                          detail=detail)
    except ModelInvalidResponseError:
        failure = Failure("provider", "Provider response was invalid", phase="provider", detail="invalid_response")
    except ModelConnectionError as exc:
        before_send = initiated and (is_before_send(exc) or _qualified_connect_failure(
            exc, owned_transport=owned_transport, streamed=streamed, backend_version=backend_version))
        detail = "timeout" if isinstance(exc, ModelTimeoutError) else "connection"
        phase = exc.phase if exc.phase in ("pool", "connect", "write", "read") else None
        failure = Failure("provider", "Provider request failed", phase="provider",
                          retryability="yes" if before_send else "unknown", detail=detail,
                          transport_phase=phase)
    except ModelAPIError as exc:
        if isinstance(exc.__cause__, JSONDecodeError):
            failure = Failure("provider", "Provider response was invalid", phase="provider", detail="invalid_response")
        else:
            failure = Failure("provider", "Provider request failed", phase="provider", retryability="unknown")
    except _UnsupportedResponse:
        failure = Failure("unsupported", "Unsupported response", phase="provider")
    except _IncompleteStream:
        failure = Failure("provider", "Stream ended before completion", phase="provider", detail="incomplete_stream")
    except Exception as exc:
        before_send = initiated and is_before_send(exc)
        failure = Failure("provider", "Provider request failed", phase="provider",
                          retryability="yes" if before_send else "unknown")
    if callback_failed:
        failure = Failure("callback", "Stream callback failed", phase="callback")
    ended = datetime.now(timezone.utc)
    if failure is not None:
        frames = (getattr(streamed, "observed_frames", ()) if stream else
                  ((observed,) if observed is not None and any(value is not None for value in observed) else ()))
        partial = _latest_counters(frames)
        if not stream and response is not None:
            reported_model = _safe_identity(response.model_name, credential)
            response_id = _safe_identity(response.provider_response_id, credential)
            identities = ((reported_model, response_id),)
        else:
            reported_model, response_id, identities = _stream_identity(streamed, credential)
        finish_observations = _observed_finish_reasons(response, streamed, credential)
        finish_reason = _agreed_finish_reason(finish_observations)
        attempts = (Attempt(1, started, ended, "failed", partial[0], partial[1], failure,
                            "interrupted" if stream else "not_streamed", tuple(frames),
                            reported_model, response_id, identities, finish_reason, finish_observations),) if initiated else ()
        return AttemptResult("failed", attempts, failure, content="".join(content_parts) if content_parts else None,
                             reported_model=reported_model, response_id=response_id, before_send=before_send,
                             backend=backend, finish_reason=finish_reason, output_parts=tuple(output_parts))
    input_tokens, output_tokens, _ = observed
    frames = tuple(getattr(streamed, "observed_frames", ())) if stream else ((observed,) if any(v is not None for v in observed) else ())
    if stream:
        model_id, response_id, identities = _stream_identity(streamed, credential)
    else:
        model_id = _safe_identity(response.model_name, credential)
        response_id = _safe_identity(response.provider_response_id, credential)
        identities = ((model_id, response_id),)
    finish_observations = _observed_finish_reasons(response, streamed, credential)
    finish_reason = _agreed_finish_reason(finish_observations)
    return AttemptResult("completed", (Attempt(1, started, ended, "completed", input_tokens, output_tokens,
                                                stream_state="completed" if stream else "not_streamed",
                                                usage_observations=frames,
                                                reported_model=model_id, response_id=response_id,
                                                identity_observations=identities, finish_reason=finish_reason,
                                                finish_reason_observations=finish_observations),),
                         content="".join(content_parts) if stream else "".join(part.content for part in response.parts),
                         reported_model=model_id, response_id=response_id, backend=backend,
                         finish_reason=finish_reason, output_parts=tuple(output_parts) if stream else
                         tuple(OutputPart("content", part.content) for part in response.parts))

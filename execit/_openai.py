"""Experimental single-attempt Chat Completions adapter.

The caller must enforce preflight, deadlines, cleanup and evidence delivery.
The transport parameter is a private test seam, not a supported endpoint API.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import asyncio
import inspect
from json import JSONDecodeError
import json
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

from . import _routes
from .request import CountKind, Failure, Target, TokenCount, count_binding
from ._retry import is_before_send
from ._sse import _SSECompletionTracker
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


class _OllamaProvider(OpenAIProvider):
    @staticmethod
    def model_profile(model_name):
        # OpenAI name heuristics can drop sampling settings or rewrite system roles.
        return {"supports_inline_system_prompts": True}


class _CompatibleClient(AsyncOpenAI):
    @property
    def default_headers(self):
        # Do not forward OpenAI organization, project or environment custom
        # headers to another service. The SDK adds bearer auth separately.
        return {"Accept": "application/json", "Content-Type": "application/json"}


def _chat_client(route, credential, http):
    client = AsyncOpenAI if route is _routes.OPENAI else _CompatibleClient
    # The SDK requires a value. The transport strips it before keyless dispatch.
    key = "keyless" if route.keyless else credential
    return client(base_url=route.base_url, api_key=key, max_retries=0, http_client=http)


class _TrackingTransport(httpx2.AsyncBaseTransport):
    """Observe completion while retaining the caller's transport ownership."""
    def __init__(self, transport, *, owned, tracker, keyless, policy=None, target=None,
                 counter=None, on_count=None, on_admitted=None, can_dispatch=None):
        self.transport = transport
        self.owned = owned
        self.tracker = tracker
        self.keyless = keyless
        self.policy, self.counter = policy, counter
        self.target = Target(target.provider, target.model, target.endpoint) if target is not None else None
        self.on_count, self.on_admitted = on_count, on_admitted
        self.can_dispatch = can_dispatch
        self.rejection = None

    async def handle_async_request(self, request):
        if self.policy is not None or self.counter is not None:
            recorded = False
            try:
                body = request.content
                payload = json.loads(body)
                if (payload.get("model") != self.target.model or
                        (self.policy is not None and
                         payload.get("max_completion_tokens") != self.policy.output_reservation)):
                    raise ValueError("Unexpected prepared request")
                target = Target(self.target.provider, self.target.model, self.target.endpoint)
                count = await self.counter(target, body)
                if self.can_dispatch is not None and not self.can_dispatch():
                    raise asyncio.CancelledError
                if (type(count) is not TokenCount or type(count.kind) is not CountKind or
                        (count.kind is CountKind.UNAVAILABLE and count.value is not None) or
                        (count.kind is not CountKind.UNAVAILABLE and
                         (type(count.value) is not int or count.value < 0)) or
                        (count.provenance is not None and
                         (type(count.provenance) is not str or
                          re.fullmatch(r"[0-9a-f]{64}", count.provenance) is None)) or
                        (count.context_limit is not None and
                         (type(count.context_limit) is not int or count.context_limit < 1))):
                    raise ValueError("Invalid count")
                qualified = count.kind in (CountKind.EXACT, CountKind.CONSERVATIVE)
                if qualified and (count.provenance is None or
                                  count.binding != count_binding(self.target, body)):
                    raise ValueError("Unbound count")
                if self.policy is not None and (not qualified or
                                                (count.context_limit is not None and
                                                 self.policy.limit > count.context_limit)):
                    if self.on_count is not None and count.kind in (CountKind.ESTIMATED, CountKind.UNAVAILABLE):
                        self.on_count(TokenCount(count.kind, count.value, count.provenance))
                        recorded = True
                    raise ValueError("Unqualified count")
                if self.on_count is not None:
                    self.on_count(TokenCount(count.kind, count.value, count.provenance,
                                             context_limit=count.context_limit))
                    recorded = True
                if (self.policy is not None and
                        count.value + self.policy.output_reservation + self.policy.safety_margin > self.policy.limit):
                    self.rejection = "context_limit_exceeded"
                    raise ValueError("Context limit exceeded")
            except Exception:
                if not recorded and self.on_count is not None:
                    self.on_count(TokenCount(CountKind.UNAVAILABLE, None))
                if self.policy is not None:
                    self.rejection = self.rejection or "context_count_unavailable"
                    raise
            if self.can_dispatch is not None and not self.can_dispatch():
                raise asyncio.CancelledError
            if self.policy is not None and self.on_admitted is not None:
                self.on_admitted()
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


def _map_request(request, route):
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
    extra_body = dict(route.extra_body)
    if request.generation.reasoning_effort is not None:
        extra_body["reasoning_effort"] = request.generation.reasoning_effort.value
    if extra_body:
        settings["extra_body"] = extra_body
    return messages, settings


def _output_part(event):
    if isinstance(event, PartStartEvent):
        part = event.part
    elif isinstance(event, PartDeltaEvent):
        part = event.delta
    else:
        return None

    if isinstance(part, (TextPart, TextPartDelta)):
        kind = "content"
    elif isinstance(part, (ThinkingPart, ThinkingPartDelta)):
        kind = "reasoning"
    else:
        raise _UnsupportedResponse
    text = part.content if isinstance(part, (TextPart, ThinkingPart)) else part.content_delta
    return OutputPart(kind, text) if text else None


async def _consume_stream(streamed, tracker, evidence, on_event):
    # Keep the stream available for evidence even if iteration is interrupted.
    evidence.streamed = streamed
    async for event in streamed:
        part = _output_part(event)
        if part is None:
            continue
        evidence.output_parts.append(part)
        if on_event is not None:
            try:
                value = on_event(StreamEvent(part.kind, part.text))
                if inspect.isawaitable(value):
                    await value
            except Exception:
                evidence.callback_failed = True
                break
    if not evidence.callback_failed and not (tracker.done or getattr(streamed, "saw_finish_reason", False)):
        raise _IncompleteStream
    evidence.response = streamed.get()


@dataclass(repr=False)
class _AttemptEvidence:
    """Observations available when an attempt completes, fails or is interrupted."""

    backend: BackendIdentity
    stream: bool
    started: datetime | None = None
    streamed: _ObservedStream | None = None
    response: ModelResponse | None = None
    usage: tuple | None = None
    output_parts: list[OutputPart] = field(default_factory=list)
    callback_failed: bool = False

    def usage_frames(self, status):
        if self.stream:
            return tuple(getattr(self.streamed, "observed_frames", ()))
        if status == "cancelled" or self.usage is None or not any(v is not None for v in self.usage):
            return ()
        return (self.usage,)

    def output(self, status):
        if not self.stream and status == "completed":
            parts = tuple(OutputPart("content", part.content) for part in self.response.parts)
        else:
            parts = tuple(self.output_parts)
        text = "".join(part.text for part in parts if part.kind == "content")
        # An empty completion is distinct from no text before interruption.
        return (text if text or status == "completed" else None), parts

    def result(self, status, credential, failure=None, *, before_send=False):
        ended = datetime.now(timezone.utc)
        frames = self.usage_frames(status)
        input_tokens, output_tokens, _ = _latest_counters(frames)
        # Cancellation captures only observations already made on the stream.
        response = None if status == "cancelled" else self.response
        if not self.stream and response is not None:
            model = _safe_identity(response.model_name, credential)
            response_id = _safe_identity(response.provider_response_id, credential)
            identities = ((model, response_id),)
        else:
            model, response_id, identities = _stream_identity(self.streamed, credential)
        reasons = _observed_finish_reasons(response, self.streamed, credential)
        reason = _agreed_finish_reason(reasons)

        attempts = ()
        if self.started is not None:
            stream_state = "not_streamed"
            if self.stream:
                stream_state = "completed" if status == "completed" else "interrupted"
            attempt = Attempt(
                1, self.started, ended, status, input_tokens, output_tokens, failure,
                stream_state=stream_state, usage_observations=frames,
                reported_model=model, response_id=response_id, identity_observations=identities,
                finish_reason=reason, finish_reason_observations=reasons,
            )
            attempts = (attempt,)
        content, parts = self.output(status)
        return AttemptResult(status, attempts, failure, content=content, reported_model=model,
                             response_id=response_id, before_send=before_send, backend=self.backend,
                             finish_reason=reason, output_parts=parts)


def _http_failure(status_code):
    if status_code in (401, 403):
        return Failure("authentication", "Provider request failed", phase="provider", detail="authentication")
    if status_code == 429:
        detail = "rate_limit"
    elif status_code == 408:
        detail = "timeout"
    elif 500 <= status_code <= 599:
        detail = "server"
    else:
        detail = "rejected"
    return Failure("provider", "Provider request failed", phase="provider", detail=detail,
                   retryability="no" if detail == "rejected" else "unknown")


def _classify_failure(exc, evidence, *, owned_transport):
    """Return a sanitized failure and whether non-execution was established."""
    before_send = False
    if isinstance(exc, ModelQuotaExceededError):
        failure = Failure("provider", "Provider request failed", phase="provider", detail="quota")
    elif isinstance(exc, ModelRateLimitError):
        failure = Failure("provider", "Provider request failed", phase="provider", retryability="unknown",
                          detail="rate_limit")
    elif isinstance(exc, ModelHTTPError):
        failure = _http_failure(exc.status_code)
    elif isinstance(exc, ModelInvalidResponseError):
        failure = Failure("provider", "Provider response was invalid", phase="provider", detail="invalid_response")
    elif isinstance(exc, ModelConnectionError):
        before_send = evidence.started is not None and (is_before_send(exc) or _qualified_connect_failure(
            exc, owned_transport=owned_transport, streamed=evidence.streamed, backend_version=evidence.backend.version))
        detail = "timeout" if isinstance(exc, ModelTimeoutError) else "connection"
        phase = exc.phase if exc.phase in ("pool", "connect", "write", "read") else None
        failure = Failure("provider", "Provider request failed", phase="provider",
                          retryability="yes" if before_send else "unknown", detail=detail,
                          transport_phase=phase)
    elif isinstance(exc, ModelAPIError):
        if isinstance(exc.__cause__, JSONDecodeError):
            failure = Failure("provider", "Provider response was invalid", phase="provider", detail="invalid_response")
        else:
            failure = Failure("provider", "Provider request failed", phase="provider", retryability="unknown")
    elif isinstance(exc, _UnsupportedResponse):
        failure = Failure("unsupported", "Unsupported response", phase="provider")
    elif isinstance(exc, _IncompleteStream):
        failure = Failure("provider", "Stream ended before completion", phase="provider", detail="incomplete_stream")
    else:
        before_send = evidence.started is not None and is_before_send(exc)
        failure = Failure("provider", "Provider request failed", phase="provider",
                          retryability="yes" if before_send else "unknown")
    return failure, before_send


async def execute_once(request, credential, *, transport=None, on_attempt=None, stream=False, on_event=None,
                       on_interrupted=None, token_counter=None, on_count=None, can_dispatch=None):
    """Issue one direct request; no retry or raw provider error is exposed."""
    try:
        backend_version = version("pydantic-ai-slim")
    except PackageNotFoundError:
        backend_version = None
    evidence = _AttemptEvidence(BackendIdentity("pydantic-ai-slim", backend_version), stream)
    tracker = _SSECompletionTracker() if stream else None
    owned_transport = transport is None
    failure = None
    before_send = False
    client_transport = None
    def start_attempt():
        evidence.started = datetime.now(timezone.utc)
        if on_attempt is not None:
            on_attempt(evidence.started)
    try:
        route = _routes.route_for(request.target)
        if route is None:
            raise ValueError("Unsupported target")
        messages, settings = _map_request(request, route)
        client_transport = _TrackingTransport(
            transport if transport is not None else httpx2.AsyncHTTPTransport(retries=0, trust_env=False),
            owned=owned_transport, tracker=tracker, keyless=route.keyless,
            policy=request.context_limit, target=request.target, counter=token_counter,
            on_count=on_count, on_admitted=start_attempt, can_dispatch=can_dispatch)
        async with httpx2.AsyncClient(transport=client_transport, trust_env=False, follow_redirects=False) as http:
            async with _chat_client(route, credential, http) as client:
                provider = _OllamaProvider if request.target.provider == "ollama" else OpenAIProvider
                model = _ObservedModel(request.target.model, provider=provider(openai_client=client))
                if request.context_limit is None:
                    start_attempt()
                if stream:
                    async with direct.model_request_stream(model, messages, model_settings=settings) as streamed:
                        await _consume_stream(streamed, tracker, evidence, on_event)
                else:
                    evidence.response = await direct.model_request(model, messages, model_settings=settings)
                    evidence.usage = model.observed_usage
                    if any(not isinstance(part, TextPart) for part in evidence.response.parts):
                        raise _UnsupportedResponse
    except asyncio.CancelledError:
        if evidence.started is not None and on_interrupted is not None:
            failure = Failure("cancelled", "Execution cancelled", phase="provider")
            on_interrupted(evidence.result("cancelled", credential, failure))
        raise
    except Exception as exc:
        if client_transport is not None and client_transport.rejection is not None:
            failure = Failure("constraint", "Request failed preflight", detail=client_transport.rejection)
        else:
            failure, before_send = _classify_failure(exc, evidence, owned_transport=owned_transport)

    if evidence.callback_failed:
        failure = Failure("callback", "Stream callback failed", phase="callback")
    status = "failed" if failure is not None else "completed"
    return evidence.result(status, credential, failure, before_send=before_send)

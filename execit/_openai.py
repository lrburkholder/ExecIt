"""Experimental single-attempt OpenAI adapter.

The caller must enforce preflight, deadlines, cleanup and evidence delivery.
The transport parameter is a private test seam, not a supported endpoint API.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import asyncio
import re

import httpx2
from openai import AsyncOpenAI
from pydantic_ai import direct
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import (ModelRequest, ModelResponse, SystemPromptPart,
                                 TextPart, UserPromptPart, ThinkingPart, PartStartEvent,
                                 PartDeltaEvent, TextPartDelta, ThinkingPartDelta)
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIStreamedResponse
from pydantic_ai.providers.openai import OpenAIProvider

from .request import Failure
from ._retry import is_before_send
from .evidence import CostEvidence, IdentityClaim, TokenObservation


@dataclass(frozen=True)
class Attempt:
    ordinal: int
    started_at: datetime
    ended_at: datetime
    outcome: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    failure: Failure | None = None
    stream_state: str = "not_streamed"
    usage_observations: tuple[tuple[int | None, int | None, int | None], ...] = ()
    reported_model: str | None = None
    response_id: str | None = None
    identity_observations: tuple[tuple[str | None, str | None], ...] = ()

    @property
    def input_token_source(self):
        return "provider_reported" if self.input_tokens is not None else None

    @property
    def output_token_source(self):
        return "provider_reported" if self.output_tokens is not None else None

    @property
    def token_observations(self):
        if self.outcome != "completed" or self.stream_state == "interrupted":
            completeness = "partial"
        elif len(self.usage_observations) == 1:
            completeness = "complete"
        else:
            completeness = "unknown"
        names = ("input_tokens", "output_tokens", "total_tokens")
        return tuple(TokenObservation(name, value, "tokens", "provider_reported", self.ordinal,
                                      "attempt", completeness, index)
                     for index, frame in enumerate(self.usage_observations, start=1)
                     for name, value in zip(names, frame) if value is not None)

    @property
    def identity_claims(self):
        return tuple(IdentityClaim(subject, value, "provider_reported", self.ordinal, "attempt", index)
                     for index, frame in enumerate(self.identity_observations, start=1)
                     for subject, value in zip(("model", "response_id"), frame) if value is not None)

    @property
    def cost_evidence(self):
        return CostEvidence()


@dataclass(frozen=True)
class AttemptResult:
    status: str
    attempts: tuple[Attempt, ...]
    failure: Failure | None = None
    content: str | None = None
    reported_model: str | None = None
    response_id: str | None = None
    before_send: bool = False


class _BorrowedTransport(httpx2.AsyncBaseTransport):
    """A client may close this wrapper without closing the owner's transport."""
    def __init__(self, transport):
        self.transport = transport

    async def handle_async_request(self, request):
        return await self.transport.handle_async_request(request)


@dataclass(frozen=True)
class StreamEvent:
    kind: str
    text: str


class _UnsupportedResponse(Exception):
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
        async for chunk in super().validate_chunks():
            self.identity_frames.append((chunk.model, chunk.id))
            if chunk.usage is not None:
                values = _counters(chunk.usage)
                self.observed_frames.append(values)
                if None in values:
                    chunk = chunk.model_copy(update={"usage": None})
            yield chunk


def _safe_identity(value, credential):
    if (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,256}", value)
            or credential in value):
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
    callback_failed = False
    before_send = False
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
        client_transport = _BorrowedTransport(transport) if transport is not None else None
        async with httpx2.AsyncClient(transport=client_transport, trust_env=False, follow_redirects=False) as http:
            async with AsyncOpenAI(base_url="https://api.openai.com/v1", api_key=credential,
                                   max_retries=0, http_client=http) as client:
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
                                if kind == "content":
                                    content_parts.append(text)
                                if on_event is not None:
                                    try:
                                        on_event(StreamEvent(kind, text))
                                    except Exception:
                                        callback_failed = True
                                        break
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
            failure = Failure("cancelled", "Execution cancelled", phase="provider")
            attempt = Attempt(1, started, datetime.now(timezone.utc), "cancelled", partial[0], partial[1],
                              failure, "interrupted" if stream else "not_streamed", tuple(frames),
                              reported_model, response_id, identities)
            on_interrupted(AttemptResult("cancelled", (attempt,), failure,
                                         content="".join(content_parts) if content_parts else None,
                                         reported_model=reported_model, response_id=response_id))
        raise
    except ModelHTTPError as exc:
        category = "authentication" if exc.status_code in (401, 403) else "provider"
        failure = Failure(category, "Provider request failed", phase="provider")
    except _UnsupportedResponse:
        failure = Failure("unsupported", "Unsupported response", phase="provider")
    except Exception as exc:
        before_send = initiated and is_before_send(exc)
        failure = Failure("provider", "Provider request failed", phase="provider",
                          retryability="yes" if before_send else "unknown")
    if callback_failed:
        failure = Failure("callback", "Stream callback failed", phase="callback")
    ended = datetime.now(timezone.utc)
    if failure is not None:
        frames = getattr(streamed, "observed_frames", ()) if streamed is not None else ()
        partial = _latest_counters(frames)
        reported_model, response_id, identities = _stream_identity(streamed, credential)
        attempts = (Attempt(1, started, ended, "failed", partial[0], partial[1], failure,
                            "interrupted" if stream else "not_streamed", tuple(frames),
                            reported_model, response_id, identities),) if initiated else ()
        return AttemptResult("failed", attempts, failure, content="".join(content_parts) if content_parts else None,
                             reported_model=reported_model, response_id=response_id, before_send=before_send)
    input_tokens, output_tokens, _ = observed
    frames = tuple(getattr(streamed, "observed_frames", ())) if stream else ((observed,) if any(v is not None for v in observed) else ())
    if stream:
        model_id, response_id, identities = _stream_identity(streamed, credential)
    else:
        model_id = _safe_identity(response.model_name, credential)
        response_id = _safe_identity(response.provider_response_id, credential)
        identities = ((model_id, response_id),)
    return AttemptResult("completed", (Attempt(1, started, ended, "completed", input_tokens, output_tokens,
                                                stream_state="completed" if stream else "not_streamed",
                                                usage_observations=frames,
                                                reported_model=model_id, response_id=response_id,
                                                identity_observations=identities),),
                         content="".join(content_parts) if stream else "".join(part.content for part in response.parts),
                         reported_model=model_id, response_id=response_id)

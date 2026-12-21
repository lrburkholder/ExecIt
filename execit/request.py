"""Request boundary for explicitly selected Chat Completions targets."""

from dataclasses import dataclass
from enum import Enum
import math
import hashlib
import json

from . import _routes


@dataclass(frozen=True)
class Target:
    provider: str
    model: str
    endpoint: str | None = None


@dataclass(frozen=True)
class Message:
    role: str
    content: str


class ReasoningEffort(Enum):
    """Explicit reasoning settings for a caller-qualified target."""

    NONE = "none"


@dataclass(frozen=True)
class Generation:
    max_output_tokens: int | None = None
    temperature: float | None = None
    top_p: float | None = None
    reasoning_effort: ReasoningEffort | None = None


class Constraint(Enum):
    """Mandatory requirements for one execution, including all attempts."""

    STREAMING = "streaming"
    NON_STREAMING = "non_streaming"
    NO_RETRIES = "no_retries"
    TOOL_CALLS = "tool_calls"
    LOCAL_ONLY = "local_only"
    ZERO_COST = "zero_cost"
    REMOTE_TERMINATION = "remote_termination"


class CountKind(Enum):
    EXACT = "exact"
    CONSERVATIVE = "conservative"
    ESTIMATED = "estimated"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class TokenCount:
    kind: CountKind
    value: int | None
    provenance: str | None = None
    binding: str | None = None
    context_limit: int | None = None

    @property
    def source(self):
        return "caller_counter"


def count_binding(target: Target, body: bytes) -> str:
    """Bind a counter result to the selected target and serialized request."""
    identity = json.dumps([target.provider, target.model, target.endpoint],
                          ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(len(identity).to_bytes(8, "big") + identity + body).hexdigest()


@dataclass(frozen=True)
class ContextLimit:
    limit: int
    output_reservation: int
    safety_margin: int


@dataclass(frozen=True)
class Request:
    request_id: str
    target: Target
    messages: tuple[Message, ...]
    credential: str | None
    constraints: tuple[Constraint, ...]
    generation: Generation = Generation()
    retry_allowance: int = 1
    timeout: float = 30
    cleanup_timeout: float = 5
    context_limit: ContextLimit | None = None


@dataclass(frozen=True)
class Failure:
    category: str
    message: str
    phase: str = "preflight"
    retryability: str = "no"
    detail: str | None = None
    transport_phase: str | None = None


def _positive(value):
    if type(value) not in (int, float) or value <= 0:
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _constraint_error(request: Request, stream: bool) -> str | None:
    """Return only fixed reason codes. Never copy untrusted constraint values."""
    if any(type(item) is not Constraint for item in request.constraints):
        return "unsupported_constraint"
    if Constraint.STREAMING in request.constraints and Constraint.NON_STREAMING in request.constraints:
        return "conflicting_stream_modes"
    # Only an explicit None admits a requirement on this adapter.
    decisions = {
        Constraint.STREAMING: None if stream else "streaming_required",
        Constraint.NON_STREAMING: None if not stream else "non_streaming_required",
        Constraint.NO_RETRIES: None if request.retry_allowance == 0 else "retries_disallowed",
        Constraint.TOOL_CALLS: "tool_calls_unsupported",
        Constraint.LOCAL_ONLY: "locality_unverified",
        Constraint.ZERO_COST: "zero_cost_unverified",
        Constraint.REMOTE_TERMINATION: "remote_termination_unverified",
    }
    for item in request.constraints:
        reason = decisions.get(item, "unsupported_constraint")
        if reason is not None:
            return reason
    return None


def _reject(category, detail=None):
    return Failure(category, "Request failed preflight", detail=detail)


def _validate_target(target: Target) -> _routes.Route | Failure:
    if type(target) is not Target or type(target.provider) is not str:
        return _reject("unsupported")
    if type(target.model) is not str or not target.model:
        return _reject("configuration")
    if target.provider == "ollama" and (not target.model.isprintable() or " " in target.model):
        return _reject("configuration")
    route = _routes.route_for(target)
    if route is None:
        detail = "custom_endpoint_unsupported" if target.provider == "openai" else "unsupported_target"
        return _reject("unsupported", detail)
    return route


def _validate_credential(reference, route: _routes.Route) -> Failure | None:
    if route.keyless:
        if reference is not None:
            return _reject("configuration", "credential_not_allowed")
    elif not isinstance(reference, str) or not reference.strip():
        return _reject("configuration", "credential_reference_required")
    return None


def _validate_controls(request: Request, stream: bool) -> Failure | None:
    if type(request.retry_allowance) is not int or request.retry_allowance < 0:
        return _reject("configuration")
    if not _positive(request.timeout) or not _positive(request.cleanup_timeout):
        return _reject("configuration")
    if type(stream) is not bool or not isinstance(request.constraints, tuple):
        return _reject("configuration")
    detail = _constraint_error(request, stream)
    if detail is not None:
        return _reject("constraint", detail)
    return None


def _validate_messages(messages) -> Failure | None:
    if not isinstance(messages, tuple) or not messages:
        return _reject("unsupported")
    for message in messages:
        if (not isinstance(message, Message) or message.role not in ("system", "user", "assistant")
                or not isinstance(message.content, str)):
            return _reject("unsupported")
    return None


def _validate_generation(generation: Generation, target: Target) -> Failure | None:
    if not isinstance(generation, Generation):
        return _reject("unsupported")
    limit = generation.max_output_tokens
    if limit is not None and (type(limit) is not int or limit < 1):
        return _reject("configuration")
    for value, upper in ((generation.temperature, 2), (generation.top_p, 1)):
        if value is not None and (type(value) not in (int, float) or not 0 <= value <= upper):
            return _reject("configuration")
    effort = generation.reasoning_effort
    if effort is not None:
        if type(effort) is not ReasoningEffort:
            return _reject("unsupported", "reasoning_effort_unsupported")
        if not _routes.supports_reasoning_effort(target, effort.value):
            return _reject("unsupported", "reasoning_effort_unsupported")
    return None


def preflight(request: Request, *, stream: bool = False) -> Failure | None:
    """Return the first rejection without resolving credentials or initiating a request."""
    route = _validate_target(request.target)
    if isinstance(route, Failure):
        return route
    if not isinstance(request.request_id, str) or not request.request_id:
        return _reject("configuration")
    failure = (_validate_credential(request.credential, route)
            or _validate_controls(request, stream)
            or _validate_messages(request.messages)
            or _validate_generation(request.generation, request.target))
    if failure is not None or request.context_limit is None:
        return failure
    policy = request.context_limit
    if (type(policy) is not ContextLimit or type(policy.limit) is not int or policy.limit < 1
            or type(policy.output_reservation) is not int or policy.output_reservation < 1
            or type(policy.safety_margin) is not int or policy.safety_margin < 0
            or request.generation.max_output_tokens != policy.output_reservation):
        return _reject("constraint", "context_policy_invalid")
    return None

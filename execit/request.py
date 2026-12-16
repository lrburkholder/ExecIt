"""Request boundary for explicitly selected Chat Completions targets."""

from dataclasses import dataclass
from enum import Enum
import math


@dataclass(frozen=True)
class Target:
    provider: str
    model: str
    endpoint: str | None = None


_OLLAMA_ENDPOINT = "http://127.0.0.1:11434/v1"
_QWEN35_TARGETS = tuple(Target("ollama", name, _OLLAMA_ENDPOINT) for name in ("qwen3.5:4b", "qwen3.5:9b"))
_OLLAMA_TARGETS = (Target("ollama", "qwen2.5:0.5b", _OLLAMA_ENDPOINT), *_QWEN35_TARGETS)
_GROQ = Target("groq", "openai/gpt-oss-20b", "https://api.groq.com/openai/v1")


@dataclass(frozen=True)
class Message:
    role: str
    content: str


@dataclass(frozen=True)
class Generation:
    max_output_tokens: int | None = None
    temperature: float | None = None
    top_p: float | None = None


class Constraint(Enum):
    """Mandatory requirements for one execution, including all attempts."""

    STREAMING = "streaming"
    NON_STREAMING = "non_streaming"
    NO_RETRIES = "no_retries"
    TOOL_CALLS = "tool_calls"
    LOCAL_ONLY = "local_only"
    ZERO_COST = "zero_cost"
    REMOTE_TERMINATION = "remote_termination"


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


def preflight(request: Request, *, stream: bool = False) -> Failure | None:
    """Validate without resolving credentials or initiating a request."""
    def fail(category, detail=None):
        return Failure(category, "Request failed preflight", detail=detail)

    target = request.target
    if type(target) is not Target or type(target.provider) is not str:
        return fail("unsupported")
    if type(target.model) is not str or not target.model:
        return fail("configuration")
    if target.provider == "openai":
        if target.endpoint is not None:
            return fail("unsupported", "custom_endpoint_unsupported")
    elif type(target.endpoint) is not str or target not in (*_OLLAMA_TARGETS, _GROQ):
        return fail("unsupported", "unsupported_target")
    if not isinstance(request.request_id, str) or not request.request_id:
        return fail("configuration")
    if target in _OLLAMA_TARGETS:
        if request.credential is not None:
            return fail("configuration", "credential_not_allowed")
    elif not isinstance(request.credential, str) or not request.credential.strip():
        return fail("configuration", "credential_reference_required")
    if type(request.retry_allowance) is not int or request.retry_allowance < 0:
        return fail("configuration")
    if not _positive(request.timeout) or not _positive(request.cleanup_timeout):
        return fail("configuration")
    if type(stream) is not bool or not isinstance(request.constraints, tuple):
        return fail("configuration")
    detail = _constraint_error(request, stream)
    if detail is not None:
        return fail("constraint", detail)
    if not isinstance(request.messages, tuple) or not request.messages:
        return fail("unsupported")
    if any(not isinstance(m, Message) or m.role not in ("system", "user", "assistant")
           or not isinstance(m.content, str) for m in request.messages):
        return fail("unsupported")
    generation = request.generation
    if not isinstance(generation, Generation):
        return fail("unsupported")
    if generation.max_output_tokens is not None and (type(generation.max_output_tokens) is not int or generation.max_output_tokens < 1):
        return fail("configuration")
    for value, upper in ((generation.temperature, 2), (generation.top_p, 1)):
        if value is not None and (type(value) not in (int, float) or not 0 <= value <= upper or not math.isfinite(value)):
            return fail("configuration")
    return None

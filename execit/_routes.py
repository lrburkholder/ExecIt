"""Qualified Chat Completions routes shared by preflight and the adapter."""

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Route:
    base_url: str
    keyless: bool = False
    extra_body: tuple[tuple[str, str | bool], ...] = ()


OPENAI = Route("https://api.openai.com/v1")
_GROQ = Route("https://api.groq.com/openai/v1", extra_body=(("include_reasoning", False),))


def _ollama_endpoint(endpoint):
    if type(endpoint) is not str:
        return False
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1", endpoint)
    return match is not None and int(match.group(1)) <= 65535


def supports_reasoning_effort(target, value):
    # The caller qualifies the selected model; tags cannot establish capability.
    return (target.provider == "ollama" and _ollama_endpoint(target.endpoint)
            and value == "none")


def route_for(target) -> Route | None:
    """Restrict destinations independently of the caller's model name."""
    if target.provider == "openai":
        return OPENAI if target.endpoint is None else None
    if type(target.endpoint) is not str:
        return None
    if target.provider == "ollama" and _ollama_endpoint(target.endpoint):
        extra = (("reasoning_effort", "none"),) if target.model in ("qwen3.5:4b", "qwen3.5:9b") else ()
        return Route(target.endpoint, keyless=True, extra_body=extra)
    if (target.provider == "groq" and target.endpoint == _GROQ.base_url
            and target.model == "openai/gpt-oss-20b"):
        return _GROQ
    return None

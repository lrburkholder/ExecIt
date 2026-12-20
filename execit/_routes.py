"""Fixed Chat Completions routes shared by preflight and the adapter."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Route:
    base_url: str
    keyless: bool = False
    extra_body: tuple[tuple[str, str | bool], ...] = ()


OPENAI = Route("https://api.openai.com/v1")
_OLLAMA_URL = "http://127.0.0.1:11434/v1"
_OLLAMA = Route(_OLLAMA_URL, keyless=True)
_QWEN35 = Route(_OLLAMA_URL, keyless=True, extra_body=(("reasoning_effort", "none"),))
_GROQ = Route("https://api.groq.com/openai/v1", extra_body=(("include_reasoning", False),))


def supports_reasoning_effort(target, value):
    # The caller qualifies the selected model; tags cannot establish capability.
    return (target.provider == "ollama" and target.endpoint == _OLLAMA_URL
            and value == "none")


def route_for(target) -> Route | None:
    """Keep destinations fixed independently of the caller's model name."""
    if target.provider == "openai":
        return OPENAI if target.endpoint is None else None
    if type(target.endpoint) is not str:
        return None
    if target.provider == "ollama" and target.endpoint == _OLLAMA_URL:
        return _QWEN35 if target.model in ("qwen3.5:4b", "qwen3.5:9b") else _OLLAMA
    if (target.provider == "groq" and target.endpoint == _GROQ.base_url
            and target.model == "openai/gpt-oss-20b"):
        return _GROQ
    return None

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

_FIXED_MODELS = {
    ("ollama", "qwen2.5:0.5b"): _OLLAMA,
    ("ollama", "qwen3.5:4b"): _QWEN35,
    ("ollama", "qwen3.5:9b"): _QWEN35,
    ("groq", "openai/gpt-oss-20b"): _GROQ,
}


def route_for(target) -> Route | None:
    """Only OpenAI accepts an arbitrary model name and requires an omitted endpoint."""
    if target.provider == "openai":
        return OPENAI if target.endpoint is None else None
    route = _FIXED_MODELS.get((target.provider, target.model))
    if route is not None and type(target.endpoint) is str and target.endpoint == route.base_url:
        return route
    return None

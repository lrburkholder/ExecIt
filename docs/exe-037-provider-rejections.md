# EXE-037: provider rejection diagnostics

## Decision

Do not introduce a context-limit rejection reason yet. No provider and version
combination used by ExecIt's Chat Completions routes has been qualified as
emitting a stable, documented context-limit error code. The allowlist for this
proposed reason is empty. An HTTP 400, an error message, or a code copied from
another API is insufficient evidence of a context-limit rejection. For a 400
response the existing sanitized `provider` failure with detail `rejected` and
retryability `no` remains unchanged. No raw response or exception text is
returned. This decision does not change existing classifications for other
statuses, including rate limits and quota failures.

## Evidence and limits

Reviewed 2026-12-21 for ExecIt 0.1.0's fixed OpenAI, Ollama and Groq Chat
Completions routes, with pydantic-ai-slim 2.79.0, openai 3.65.0, httpx2 2.18.0
and httpcore2 2.18.0. SDK versions do not establish the server's code contract.

| Route | Evidence | Qualified context-limit code |
| --- | --- | --- |
| Ollama local | The [Chat Completions documentation](https://docs.ollama.com/api/openai-chat-completions) shows a 400 example with a null code. The issue's Ollama 0.40.24 observations and synthetic response do not establish a stable context code. | None; behavior across Ollama versions is unknown. |
| Groq | The [error documentation](https://console.groq.com/docs/errors) describes HTTP statuses and a general error type, but does not establish a stable context-limit code for this route. | None; server version and code stability are unknown. |
| OpenAI | OpenAI documents `context_length_exceeded` for [agent session turns](https://developers.openai.com/api/docs/guides/agents-api/errors). That is a different API and does not qualify a Chat Completions HTTP 400 code. | None; Chat Completions code stability is unverified. |

The regression tests use in-process synthetic HTTP responses on all three
routes, in streaming and non-streaming modes. They check a plausible but
unqualified code, missing, null, malformed and unknown codes, and sensitive
markers in the prompt, credential, body and code. These tests qualify the
fallback and sanitization in the pinned client stack, not provider behavior.

Before adding a reason, document the provider, endpoint and applicable server
versions, cite a stable provider contract, qualify the pinned SDK's error
representation and test the exact provider-qualified mapping and fallback. A
consumer remains responsible for context policy and may use a separately
qualified counting and enforcement mechanism.

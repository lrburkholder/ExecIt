# ADR 0001: Select Pydantic AI Slim for direct inference

- **Status:** Accepted
- **Date:** 2026-12-07
- **Decision owner:** ExecIt project owner
- **Related:** [EXE-004](https://github.com/lrburkholder/ExecIt/issues/4), [EXE-009](https://github.com/lrburkholder/ExecIt/issues/9), [EXE-011](https://github.com/lrburkholder/ExecIt/issues/11), [EXE-014](https://github.com/lrburkholder/ExecIt/issues/14)

## Context

ExecIt needs an application-independent direct inference backend for explicitly selected targets. Battalion currently uses LiteLLM, so its behavior is a reference for the integration, while its roles, workflow, policy choices and durable Run records remain outside ExecIt.

The [EXE-004 qualification](../exe-004-direct-inference-qualification.md) compared LiteLLM with Pydantic AI Slim using clean installs, synthetic inference and local protocol doubles. On the tested Windows/Python 3.14 environment, Pydantic AI Slim 2.79.0 with the OpenAI extra had a smaller installed footprint than LiteLLM 1.112.2. The direct request interface, typed responses and stream events fit ExecIt's intended boundary. These measurements are environment-specific and do not establish a general performance comparison.

The proof is credential-free and synthetic: no authenticated provider, paid inference or production endpoint was tested. The prototypes are not a production adapter. In particular, unmodified Pydantic AI rejects or loses some partial usage, interruption can leave usage markers ambiguous, and calculated prices are not provider-reported charges. The qualification records experiments and remaining limitations rather than asserting full backend or Battalion parity.

## Decision

Select **Pydantic AI Slim** as ExecIt's direct inference backend for the initial implementation. Use its direct model request interfaces; do not require Pydantic AI agent orchestration. The initial supported target is the **paid OpenAI API using API credentials**, with an explicit OpenAI Chat Completions model and provider for the path exercised in the qualification. Only the standard OpenAI API endpoint is supported initially; reject custom endpoints before credential resolution or dispatch. A loopback endpoint remains a test-only injection. The implementation may use Pydantic AI's public extension points where needed to preserve ExecIt's evidence contract.

The qualification pins are evidence of what was tested, not an automatically chosen production dependency range. [EXE-014](https://github.com/lrburkholder/ExecIt/issues/14) must establish supported versions and test the actual implementation. OpenAI model availability and authenticated behavior remain unverified until separately tested.

Free local and hosted model qualification is tracked in [EXE-024](https://github.com/lrburkholder/ExecIt/issues/24); [EXE-016](https://github.com/lrburkholder/ExecIt/issues/16) retains Battalion migration and parity verification. ChatGPT subscription sign-in, Codex, Claude Code and other coding-agent or subscription integrations are outside this initial direct-inference decision. A local protocol double is part of testing, not a claim of local-model support. Agent execution remains a separate concern.

### EXE-024 scope update

EXE-014 retains its fixed OpenAI endpoint. [EXE-024](../exe-024-free-model-qualification.md)
adds two explicitly selected Chat Completions providers using the same backend.
The keyless Ollama route fixes the loopback host and path, permits an explicitly
selected port, and passes through the
caller's model name. The [compatibility matrix](../exe-024-free-model-qualification.md#ollama-compatibility-matrix)
records test evidence independently of model admission. Groq fixes both
the address and model and requires its own credential reference. Neither permits arbitrary
compatible servers. Groq evidence is synthetic. EXE-016 owns the decision
to adopt each route in Battalion and verify parity.

## Implementation consequences

[EXE-009](https://github.com/lrburkholder/ExecIt/issues/9), [EXE-011](https://github.com/lrburkholder/ExecIt/issues/11), [EXE-013](https://github.com/lrburkholder/ExecIt/issues/13) and [EXE-014](https://github.com/lrburkholder/ExecIt/issues/14) should carry these requirements into the contracts, regression suite and implementation:

- Preserve missing or partial usage as unknown, separately from reported zero. Track interrupted streams and failed attempts without treating incomplete or unavailable evidence as measured usage.
- Distinguish provider-reported charges, estimates and unknown cost. Record the inputs and provenance needed to interpret an estimate; do not present an estimate as an invoice, cash paid or preventive spending control.
- Resolve credentials at the request boundary, reject missing credentials and unenforceable mandatory constraints before a provider request, and avoid disclosing secrets in errors, logs and evidence.
- Apply the configurable overall execution deadline and separate cleanup timeout specified by EXE-009. Retain the sanitized report on a caller-accessible handle before optional sink delivery.
- Bound and record attempts, disable hidden SDK retries, and retry only when non-execution can be established. Implement and qualify bounded backoff with jitter and applicable `Retry-After` handling within the deadline; do not retry partial streams or ambiguous remote execution. The default allowance is one additional attempt, not a guarantee that any particular failure is eligible.
- Replace callback exceptions with sanitized ExecIt-owned errors without exposing original exception context, while preserving cancellation semantics.
- Preserve requested and provider-reported identities separately; propagate stream events, cancellation and cleanup without claiming local cancellation stops remote work or billing. No silent fallback or autonomous target selection.
- Keep the default regression and qualification suite credential-free; authenticated testing, when undertaken, is separate evidence and may incur charges.

Before migrating Battalion, [EXE-016](https://github.com/lrburkholder/ExecIt/issues/16) must reconcile the supported target set and existing Battalion architecture decisions, then run the relevant regression suite. This ADR selects ExecIt's backend; it does not itself migrate Battalion or supersede its ADRs.

## Alternatives considered

**Retain LiteLLM.** It is Battalion's incumbent and remains a viable fallback if implementation qualification fails. We selected Pydantic AI Slim for the narrower initial scope because its direct API and synthetic fixtures fit the desired boundary and its tested installation was smaller. The experiment did not establish that LiteLLM fails the evidence requirements or that Pydantic AI has full provider parity.

**Build a provider client from scratch or use an agent framework as the execution boundary.** A custom transport would duplicate existing SDK and provider work. Requiring agent orchestration would add a broader execution model than direct inference needs. Neither is selected.

## Revisit when

Reconsider this decision if the production adapter cannot preserve the required evidence and constraints, if supported OpenAI behavior or dependency compatibility changes materially, or if qualifying additional local, free or hosted providers shows that the selected backend is a poor fit. A change in selection requires a new or superseding ADR and explicit integration planning.

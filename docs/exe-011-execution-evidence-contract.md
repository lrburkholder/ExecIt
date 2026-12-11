# EXE-011: execution evidence contract

This design specifies logical evidence types, not an implemented API or a stable wire format. It extends the [direct inference contract](exe-009-direct-inference-contract.md); [EXE-014](https://github.com/lrburkholder/ExecIt/issues/14) must implement and qualify the concrete interface. Evidence describes what was observed, not an assurance that a provider behaved as requested. ExecIt does not own a consumer's durable Run record, policy or orchestration.

## Report and attempts

An execution report contains the request ID, a distinct report ID, execution status, requested target, backend identity, timestamps, ordered attempts, usage and optional terminal failure from EXE-009. IDs are opaque correlation values, not idempotency keys. Timestamps are timezone-aware UTC instants; capture report start and end and each attempt's start and end when known. Missing timestamps are absent, not inferred. Durations, if exposed, use a monotonic clock and are distinct from wall-clock timestamps. Reports for cancellation and callback errors are available on the execution handle as specified by EXE-009; local cleanup, timeout or cancellation does not establish remote termination or billing.

An attempt is one initiated provider request, including requests initiated by an SDK. Preflight rejection has zero attempts. `attempt_count` equals the length of the ordered attempt list, with contiguous one-based ordinals; the configured retry allowance limits the total to one plus the allowance. Disable hidden SDK retries and count each initiated request; an adapter that cannot enforce and account for this limit must not claim compliance. A request whose remote execution is ambiguous still counts once initiated. Each attempt contains:

| Field | Meaning |
| --- | --- |
| `ordinal`, `started_at`, `ended_at` | Attempt order and observed timing; end may be absent if unavailable. |
| `outcome` | `completed`, `failed`, `cancelled`, or `interrupted`; completion of an attempt is separate from provider finish reason and report status. |
| `failure` | Absent on success; otherwise the sanitized category, phase, optional provider code and retryability from EXE-009. Record intermediate failures even when a later attempt succeeds. |
| `reported_identity` | Optional provider-reported response and model identifiers, separately from the requested target. |
| `usage` | Per-metric evidence as described below, including any partial observations on failure. |
| `stream` | Whether streaming was requested, whether content was delivered, and completion state: `not_streamed`, `completed`, `interrupted`, or `unknown`. An interrupted stream is not a completed response. |

The report-level failure describes the terminal failure or cancellation and is absent for completed execution; it does not replace attempt failures. A preflight failure has no attempt and carries its failure at report level. No automatic replay of delivered output or an ambiguously executed request is implied. A failed or interrupted attempt with no measured usage has unknown usage, not zero. A provider response does not prove the remote execution's full work or charge unless the evidence actually supports that scope.

## Claims and qualification

Keep claims separate even when their values agree. Each claim records its subject, value, source, observation time when known, and scope; absence means no claim, not a negative claim. The source is one of:

- `requested`: supplied by the caller, such as a model or mandatory constraint.
- `advertised`: a provider or backend's documented capability or assertion, with document identity and version or retrieval time when available.
- `provider_reported`: a value actually returned by the provider for an attempt, such as a response model or usage counter.
- `inspected`: a finding from inspecting a named version or configuration; inspection alone does not establish runtime behavior.
- `independently_verified`: a named independent method and evidence reference support the particular claim. Do not promote a provider assertion to verification merely by recording it.

Qualification is separate from runtime claims. Record the specific capability and scenario, result, date, target and backend versions, environment, method and sanitized evidence reference. Label the evidence basis `advertised` or `documented`, `inspected`, `installed`, `synthetic`, or `authenticated`; retain multiple bases separately. Installed means installation was observed, synthetic means a controlled double or fixture was exercised, and authenticated means an authenticated target was exercised. None alone implies production parity or a different capability's qualification. Record unknown versions and environment properties as absent. Requested provider/model, provider-reported model/response ID, ExecIt version, backend package/version, and provider API or endpoint version where known are distinct; never infer one from another. Sanitize endpoint identity before recording it.

## Usage and cost

Represent each metric independently as a typed observation with a non-negative value and unit, or an absent value with an unknown reason if known. Each present value has a source (`provider_reported`, `estimated`, or `independently_verified`), scope (attempt and interval or final coverage), and completeness (`partial`, `complete`, or `unknown`). Zero is a valid present value and retains its source and completeness. Missing is never represented as zero. Independent verification identifies its method and reference; it does not overwrite the original provider report. Preserve differing observations rather than silently selecting one.

Token metrics include input and output counts when available, with separately named provider-specific counters and units where useful. Do not assume categories are disjoint or add a total to its components. Distinguish cumulative stream updates from deltas; replace cumulative observations only when their scope and ordering are known, and do not sum duplicate frames. A final usage frame can be absent even after content was delivered. An observation marked complete is complete only for its stated metric and scope.

Cost uses a finite, non-negative decimal amount and explicit currency for every present value. A provider-reported amount is a provider claim, not proof of an invoice or cash paid. An estimate also records the input usage observations, rates and units, rate-table identity/version or effective date, and assumptions including rounding and coverage. If any required input or pricing basis is unavailable, the estimate is unknown unless a separately labelled partial estimate can be calculated. No estimate is a preventive spending control. Unknown cost has no amount or currency; a reported zero has both and its source.

If report-level totals are offered, identify included attempts and metrics and their coverage. A total is complete only when all relevant attempt values are complete and compatible in unit, scope and currency; otherwise expose known subtotals with missing coverage and do not label them complete. Do not combine currencies without an explicit conversion observation and its rate, time and source. Do not turn an unknown failed attempt into zero to produce a total.

For example, if attempt 1 fails without usage and attempt 2 reports 0 input tokens and 3 output tokens, retain attempt 1's counters as unknown and attempt 2's zero and three as provider-reported. The known input subtotal is zero, but the execution-wide input total is incomplete. If a stream ends after a partial usage frame, retain the observed values with partial coverage and record interruption; do not fabricate a final frame.

## Disclosure and ownership

Evidence is data-minimized and sanitized before it reaches results, sinks, logs or exceptions. Never include credentials, authorization headers, tokens used as secrets, raw request/response bodies, prompts, generated content, tool arguments, or raw exception chains in evidence. Allowlist safe provider codes and metadata; sanitize free-text failures and remove URL user information, query strings and fragments. Omit values that cannot be safely sanitized. Correlation IDs, model names, endpoint hosts and evidence references may themselves be sensitive: consumers must choose safe opaque identifiers and control access. The separate content returned by EXE-009 is not an evidence log.

ExecIt supplies ephemeral typed evidence on the caller-retained execution handle and may deliver it to an optional sink, including on timeout, cancellation and callback errors as specified by EXE-009. Consumers decide whether and how to persist, redact further, retain, access, correlate or delete it. ExecIt does not create durable application Run records or promise persistence, delivery after process termination, or cross-version serialization compatibility. A future published serialization must explicitly version its schema and migration rules.

## Basis and limits

The [Battalion execution capture](https://github.com/lrburkholder/battalion/blob/main/battalion/execution.py) and [cost reporting tests](https://github.com/lrburkholder/battalion/blob/main/tests/test_cost_reporting.py) are consumer references, not an ExecIt persistence schema. The tests distinguish unknown cost, estimates, provider-reported amounts and requested versus reported models; their retry example records only the completed call, whereas this contract requires evidence for every initiated attempt. The [EXE-004 qualification](exe-004-direct-inference-qualification.md) records its inspected and installed versions and synthetic results, including partial-usage limitations. This document adds no installed, synthetic or authenticated qualification. Default qualification remains credential-free; authenticated tests are separate and do not establish general provider parity.

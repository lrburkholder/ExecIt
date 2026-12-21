# EXE-040: context counting and admission

This checkout adds a caller-supplied counter and an optional mandatory context
policy. This is not a claim about the published 0.1.0 release. ExecIt does not
automatically discover or verify arbitrary models or remote runtimes. It now
includes one optional, narrowly qualified local Qwen 3.5 counter, described
below, whose use depends on explicit trust and exclusive control of its local
runtime. The earlier Qwen template comparison remains an estimate.

The counting and admission interface is not specific to Qwen. It accepts a
caller-selected counter for each supported ExecIt target, subject to the
existing [route restrictions](exe-024-free-model-qualification.md#target-selection).
Those restrictions include a fixed Groq model and explicit Ollama loopback
endpoints; adding this interface does not add providers or models to a route.
Qualification remains specific to the selected model, tokenizer, template,
settings, runtime and effective context limit.

## Using a qualified counter

`ContextLimit(limit, output_reservation, safety_margin)` on a `Request` makes
admission mandatory. All three values are integer token counts: the limit and
reservation must be positive, the margin nonnegative, and
`Generation.max_output_tokens` must equal the reservation. ExecIt calls the
`Execution(token_counter=...)` asynchronous callback with the selected
`Target` and the immutable JSON bytes of the actual prepared Chat Completions
body immediately before the underlying transport is called. The callback must
count the provider's fully rendered input, including the model template,
special tokens, serialization effects and all relevant settings.

Return `TokenCount(kind, value, provenance, binding)`. `kind` is a `CountKind`
(`EXACT`, `CONSERVATIVE`, `ESTIMATED` or `UNAVAILABLE`). For a mandatory policy
only `EXACT` and `CONSERVATIVE` are admissible. `provenance` must be a
lowercase 64-character SHA-256 identifier for the caller's qualification
record; `binding` must be `count_binding(target, body)`. The caller owns the
record and the corresponding evidence. The binding prevents a count for
another target or payload from being accidentally reused; it is checked but
not copied into the result. ExecIt does not independently verify the record
or the counter's claim. Neither the digest nor a model alias proves that the
runtime actually uses the qualified model, tokenizer, template or limit.
An optional `TokenCount.context_limit` carries the counter's qualified upper
limit. If present, ExecIt rejects a policy that exceeds it; an absent limit is
not evidence that the runtime supports the requested context.

For example, after separately qualifying `count_prepared_request` and
recording its qualification under a SHA-256 identifier, a caller can supply:

```python
from execit import ContextLimit, CountKind, Execution, TokenCount, count_binding

async def counter(target, body):
    count = await count_prepared_request(target, body)  # caller's qualified counter
    return TokenCount(CountKind.CONSERVATIVE, count, qualification_digest,
                      count_binding(target, body))

# Set Request.generation.max_output_tokens=2048 and
# Request.context_limit=ContextLimit(8192, 2048, 128).
result = await Execution(request, token_counter=counter).run()
```

The example requires the caller to supply `request`, `count_prepared_request`
and `qualification_digest`; it is not a built-in counter.

The caller must control or otherwise qualify the endpoint, runtime, model and
template identity for the whole execution, including retries, and ensure the
configured limit is effective. A changed server or mutable model alias can
invalidate the guarantee between counting and dispatch. The counter is trusted
application code; the caller is responsible for its correctness, network
behavior, data handling and avoiding event-loop blocking. ExecIt does not
contact a counting service itself. Select and authorize any remote counting
route explicitly before supplying such a callback.

ExecIt admits when `count + output_reservation + safety_margin <= limit`.
Invalid policy, missing counter, failed counting, an estimate, unavailable
count, missing provenance or mismatched binding fails closed. A count above
the limit fails with `context_limit_exceeded`; other counting failures use
`context_count_unavailable`. These failures have no new provider attempt,
transport call, retry or fallback. The counter is called again before every
eligible retry. Static `preflight()` checks policy shape but cannot evaluate
the prepared payload or counter: only `Execution.run()` performs admission.
Payload preparation and credential resolution precede the counting callback;
neither the credential nor headers are passed to it. Counting is covered by
the execution deadline and cancellation rules.

An asynchronous counter may also be supplied without `context_limit` for
optional measurement. Estimates and failures then do not prevent dispatch;
this mode does not enforce a context limit. `Result.preflight_tokens` carries
the last sanitized `TokenCount` and its fixed `caller_counter` source, or
`None` if counting did not run. The result omits the request binding and raw
payload. An unavailable value stays `None`. This evidence is separate from
provider-reported `input_usage` and does not establish cost, provider usage
completeness, or that the runtime honored a requested output limit.
An exact or conservative count must include provenance and a matching binding
even when measurement is optional; an unbound claim is reported as
unavailable. Callers must not put prompts or secrets into provenance values.

## Cross-route synthetic validation

The credential-free [admission tests](../tests/test_context_admission.py)
exercise OpenAI `gpt-4o-mini` and `o3-mini`, Groq
`openai/gpt-oss-20b`, and Ollama `qwen3.5:9b` and `llama3.2:latest`.
For each target, in both stream modes, they compare the bytes counted with the
bytes passed to a transport double, including target-specific reasoning
settings. They check an at-limit conservative bound, an over-limit bound, an
estimate and an unavailable count. Rejected requests make no transport call
and preserve unknown usage and cost. These are synthetic model names and
counter results; they qualify the shared adapter path only, not a real model's
tokenizer, provider behavior or effective context limit. The backend may map
settings differently for different models, which is why counting receives the
prepared body rather than reconstructing it from the original request.

## Qualified local Qwen 3.5 counter

`execit.qwen35.Qwen35Counter` supports mandatory admission for one controlled
configuration and a deliberately restricted request shape:

- Windows x64, CPython 3.14.6, the pinned ExecIt backend dependencies,
  `tokenizers==0.22.2`, and Ollama server `0.40.24` on an explicit numeric
  loopback endpoint.
- The `exe040-qwen35:9b` model defined by the checked-in
  [Modelfile](../qualification/exe040/Modelfile), with model digest
  `5852b52876b93f88a1d3b8f6a9888e3f6f904a38dff024a18f28831f6cbc1048`,
  renderer and parser `qwen3.5`, and a reported 8,192-token serving context.
- Up to 64 text messages totaling at most 65,536 UTF-8 bytes: an optional
  leading system message followed by alternating user and assistant turns,
  ending with a user message. Messages must be nonempty after whitespace
  trimming. Unicode, tabs and line breaks are supported; `<`, `>`, invalid
  Unicode, and other C0/C1 controls except U+0085 are rejected. Structured,
  image and tool inputs are unsupported. Use `ReasoningEffort.NONE`.
  Streaming and nonstreaming modes are supported. Unknown request fields,
  other role orders and assistant-prefill requests fail closed.

Install this checkout with `python -m pip install -e ".[qwen35]"`, and place
the revision-pinned `tokenizer.json` described below at a caller-selected
path. With Ollama running locally, pull `qwen3.5:9b`, then create the test
model with `ollama create exe040-qwen35:9b -f qualification/exe040/Modelfile`.
The counter checks the tokenizer digest, platform and dependency versions,
and checks the server version, alias digest, template, renderer, parser and
serving context before and after counting. It returns unavailable if any
check or the request shape fails. It does not send prompt text to the identity
endpoints. The server checks are claims from the local server, not remote
attestation or independent proof of the executable's identity.

The caller **must** control and trust the server, port, model store and model
configuration throughout the execution, including the interval between the
last check and dispatch and all retries. The checks do not lock the model or
prevent another local process from changing it. `trust_local_runtime=True` is
an explicit assertion of that responsibility; without it the counter cannot
be constructed. Do not use this qualification for a shared or untrusted
server. The caller also chooses the output reservation and safety margin.

```python
from execit import ContextLimit, Execution, Generation, ReasoningEffort
from execit.qwen35 import Qwen35Counter

counter = Qwen35Counter("path/to/tokenizer.json", trust_local_runtime=True)
# Use Target("ollama", "exe040-qwen35:9b", "http://127.0.0.1:11434/v1")
# and a qualifying text conversation in request. Set:
# generation=Generation(max_output_tokens=2048, reasoning_effort=ReasoningEffort.NONE)
# context_limit=ContextLimit(8192, 2048, 0)
result = await Execution(request, token_counter=counter.count).run()
```

The pinned tokenizer's 248,044 base vocabulary entries, 26 added tokens and
247,587 merges matched the installed GGUF metadata. The restricted renderer
matches the relevant text-only path of Ollama's
[v0.40.24 Qwen renderer](https://github.com/ollama/ollama/blob/v0.40.24/model/renderers/qwen35.go).
The [identity probe](../qualification/exe040/inspect_qwen.py) reproduces the
metadata comparison, and the [observation record](../qualification/exe040/observations-2026-12-21.json)
contains the synthetic results without prompt or output text.
The counter's provenance digest identifies a canonical qualification record
covering its request-shape version, tokenizer and model digests, renderer,
normalizer, context limit, runtime, platform and pinned dependency versions.
This is a conditional qualification for the specified artifacts and input
shape, not a universal proof of tokenizer equivalence or a claim about other
platforms, Ollama builds, aliases or models.

The Hugging Face tokenizer file specifies NFC normalization. In the first
decomposed-Unicode comparison that produced a count of 20 while Ollama
reported 21. The counter therefore disables the tokenizer's NFC normalizer
and counts the unnormalized rendered text. The corrected case matched at 21.
Trimming uses the pinned Go runtime's whitespace set, not Python's broader
default whitespace behavior. A regression test preserves the mismatch and
the corrected count. This difference means the unmodified Hugging Face
tokenizer must not be substituted for the qualified counter.

In the live [boundary probe](../qualification/exe040/boundary_qwen.py),
provider input usage matched the counter for 6,143 and 6,144 input tokens with
a 2,048-token output reservation, and 4,095 and 4,096 with a 4,096-token
reservation. Inputs of 6,145 and 4,097 respectively were rejected before any
inference transport call. A separate
[full-output probe](../qualification/exe040/full_output_qwen.py) admitted
6,144 input tokens and observed 2,048 provider-reported output tokens with a
`length` finish. Ollama reported a loaded context of 8,192 for the tested
model. A first full-output attempt stopped naturally at 892 tokens; it did not
establish the full reservation. Five additional synthetic ASCII cases,
including streaming and punctuation, matched provider-reported input counts
in the [corpus probe](../qualification/exe040/corpus_qwen.py). These
observations do not establish all possible input behavior or prove that the
server did not truncate; the qualification depends on the source and
artifact checks as well as those observations.

The [Unicode corpus probe](../qualification/exe040/unicode_qwen.py) compared
18 cases covering CJK, decomposed and combining text, emoji, right-to-left
scripts, Hangul Jamo, non-Latin digits, format characters, astral symbols,
Unicode whitespace, system messages and multi-turn conversations, including
streaming. All matched provider-reported input usage after disabling NFC.
The [deterministic Unicode probe](../qualification/exe040/fuzz_unicode_qwen.py)
also matched provider usage in 60 generated cases with seed 40040, including
single- and multi-turn inputs. These finite samples cannot establish
equivalence for every Unicode input.
In the [Unicode multi-turn boundary probe](../qualification/exe040/unicode_boundary_qwen.py),
the 6,143/6,144 and 4,095/4,096 input counts matched provider usage for the
same respective 2,048 and 4,096 output reservations; the one-token-over
cases made zero inference calls. The separate
[Unicode full-output probe](../qualification/exe040/unicode_full_output_qwen.py)
observed 6,144 input and 2,048 output tokens, with a `length` finish. The
[Unicode observation record](../qualification/exe040/unicode-observations-2026-12-21.json)
includes the initial normalization mismatch and these results. These are
observations for the pinned runtime and tested examples, not proof of all
Unicode or conversation inputs.

The counter runs tokenizer loading and encoding in worker threads. When a
thread outlives the cleanup budget, the execution reports incomplete cleanup;
the thread may retain the input temporarily until it finishes. Counting and
identity checks are subject to the execution deadline. The local model and
tokenizer files remain caller-managed and are not included in the package.

## Local comparison, 2026-12-21

The [reproducible probe](../qualification/exe040/compare_qwen.py) passed
synthetic prompts through this checkout's actual ExecIt adapter, rendered the
prepared messages using a revision-pinned Qwen template and counted them
with `tokenizers`. It deliberately returns `ESTIMATED`, without mandatory
admission. Nonstreaming provider-reported input usage matched in these cases:

| Synthetic case | Local estimate | Provider input | Provider output |
| --- | ---: | ---: | ---: |
| Short single-user message | 16 | 16 | 2 |
| System and Unicode user messages | 28 | 28 | 2 |
| 500 repetitions of a synthetic phrase | 2,018 | 2,018 | 2 |

Ollama reported model digest
`56671c2ab9385f9cfcb404638e32cd62d88e3501d44822208363c010179a3c90`
and server version `0.40.24`. The Hugging Face tokenizer and template came
from revision `cc5442c03a5c0bff0bd4c6888d9a40029c637733`; their respective
SHA-256 digests were
`5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42`
and `9684dcb8bb705a1a52b90838d714ae635168d67937e258722185f415711ccdec`.
The probe used CPython 3.14.6, `tokenizers==0.22.2`, `jinja2==3.1.6`, and the
project's pinned adapter dependencies. It recorded only counts and identities,
not prompt or output text. Input usage completeness here is the adapter's
interpretation of the provider's reported counters, not independent proof.

To reproduce, install those packages and ExecIt's pinned dependencies in an
isolated environment; download `tokenizer.json`, `tokenizer_config.json`, and
`chat_template.jinja` from `Qwen/Qwen3.5-9B` at the revision above into
`.venv-exe040/qwen`; start Ollama on port 11434 with `qwen3.5:9b`; then run
`.venv-exe040/Scripts/python.exe -B qualification/exe040/compare_qwen.py`.
Confirm all recorded digests before comparing results. The probe sends no
private data, but it does run inference locally and may load a large model.

Those three matching cases alone do not prove equivalence for arbitrary
messages, settings or template versions. The qualification above applies
only to its stated text-conversation shape and controlled local runtime.

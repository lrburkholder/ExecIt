# EXE-024 · Local and hosted direct inference

**Updated 2026-12-17.** The synthetic checks use a scripted HTTP peer. The live
checks below use a local Ollama installation. Groq has synthetic coverage
only. [EXE-032](https://github.com/lrburkholder/ExecIt/issues/32) tracks
authenticated verification separately.

## Independent consumer proof

[EXE-017](https://github.com/lrburkholder/ExecIt/issues/17) closed with
[Jobwright PR #5](https://github.com/lrburkholder/Jobwright/pull/5).
Jobwright installed the `0.0.0.dev0` wheel from ExecIt commit `4ac1443`
in a clean CPython 3.14.6 environment outside this checkout. With
`PYTHONPATH` unset, `pip check` and all nine credential-free tests passed.
The [Jobwright handoff](https://github.com/lrburkholder/Jobwright/blob/ade62e29dc88e7db1fed5d1187efb70491308fd0/docs/hand-off/exe-017-jobwright-proof-2026-12-16.md)
records reproduction steps and a separate local Ollama observation.

The installed adapter streamed two ordered fragments from a simulated Groq
response. Jobwright validated the assessment and calculated the score.
Requested and reported model names remained distinct, and missing input
usage and cost stayed unknown. Adding `LOCAL_ONLY` returned
`locality_unverified` with zero attempts and no additional credential lookup
or transport call. The test harness depends on the adapter's current HTTPX2
transport construction. Groq authentication remains untested. The conditional
ACP example is deferred to [EXE-015](https://github.com/lrburkholder/ExecIt/issues/15).

## Target selection

Supply the exact `Target(provider, model, endpoint)` from the
[offline examples](../README.md#experimental-local-and-hosted-targets).
ExecIt appends `/chat/completions` to the selected base URL.

| Provider | Model | Required base URL | Credential |
| --- | --- | --- | --- |
| `ollama` | Caller-supplied model name | `http://127.0.0.1:<port>/v1`, with an explicit decimal port from 1 to 65535 and no leading zeroes | Explicit `None`. No resolver call or Authorization header. |
| `groq` | `openai/gpt-oss-20b` | `https://api.groq.com/openai/v1` | Opaque reference to a Groq key, resolved at execution. |

Trailing slashes, query strings, hosted Ollama endpoints,
routers and arbitrary compatible URLs are unsupported. A missing or
mismatched endpoint fails preflight. The `openai/` prefix in the Groq model
ID is part of the model name. ExecIt never selects another destination on
error. The original `openai` provider still requires `endpoint=None` and
uses only `https://api.openai.com/v1/chat/completions`.

The default Ollama port is 11434; a caller may select another qualifying port
explicitly. ExecIt does not discover ports, follow redirects, or fall back.
Loopback selection does not establish server ownership, privacy, isolation,
or zero cost. The caller is responsible for starting and identifying its server,
containing it, and protecting against unrelated local processes. Alternative
ports have synthetic coverage; the live model observations below used 11434.

### Ollama compatibility matrix

Any model that serves the requested text Chat Completions messages, settings
and response format through this endpoint can be used without a new ExecIt
release. Pass a nonempty printable name without whitespace, including any
namespace or tag. ExecIt sends it unchanged. Preflight does no model lookup.
Ollama decides whether the name exists and the request is supported. A
missing model can therefore fail at the provider after dispatch.

| Requested name | Ollama version | Non-streaming | Streaming | Cancel and retain partial text | Evidence |
| --- | --- | --- | --- | --- | --- |
| `qwen2.5:0.5b`, `library/qwen2.5:0.5b` | 0.40.23 | Pass | Pass | Pass | [Dec 17 live runs](../qualification/exe024/ollama-2026-12-17.jsonl), same weights under both names |
| `qwen3.5:4b` | 0.40.22 | Pass | Pass | Pass | [Dec 16 live run](../qualification/exe024/ollama-2026-12-16.jsonl) |
| `qwen3.5:9b` | 0.40.22 | Pass | Pass | Pass | [Dec 16 live run](../qualification/exe024/ollama-2026-12-16.jsonl) |
| `team/custom-model:v2` | HTTP double | Pass | Pass | Pass | [Synthetic probe](../tests/test_ollama_probe.py) only |
| `custom-alias`, `qwen3.5:latest`, `o1-mini:local`, `gpt-oss:20b` | HTTP double | Pass | Pass | Untested | [Synthetic request checks](../tests/test_direct_contract.py) only |
| Other names | Unknown | Unverified | Unverified | Unverified | Accepted for dispatch, subject to the same request checks |

The matrix records observations. ExecIt never reads it at runtime. To add
live evidence, run the [probe](#live-ollama-checks) with the exact name,
record the server version and model digest, and link the dated results here.
Report failures and untested modes separately. A successful run covers only
the tested settings and model revision.

### Ollama setup

Install [Ollama for Windows](https://docs.ollama.com/windows),
start its local server and pull the selected tag. The
[model catalog](https://ollama.com/library/qwen2.5:0.5b) lists a 398 MB
Q4_K_M artifact. Record `ollama --version` and `ollama list` at test time
because tags can change. Only for the exact names `qwen3.5:4b` and
`qwen3.5:9b`, ExecIt sends
[`reasoning_effort="none"`](https://docs.ollama.com/api/openai-compatibility)
in both modes to request text without thinking output. When the explicit
setting is omitted, other names, including aliases for those weights, use the
server's default reasoning behavior.

Callers can explicitly set `Generation(reasoning_effort=ReasoningEffort.NONE)`
for any model at a qualified Ollama endpoint; other providers and values fail
preflight. Selecting it asserts that the caller has qualified the setting for
their model and server. Both streaming and non-streaming dispatch for the
canonical name, the reported alias, and an arbitrary custom alias are checked
with a synthetic transport using Pydantic AI Slim 2.79.0,
OpenAI 3.65.0, HTTPX2 2.18.0, and HTTPCore2 2.18.0. The canonical names had
the live observations above on Ollama 0.40.22 with the existing default;
the explicit alias has only synthetic dispatch coverage. Jobwright observed
the alias and canonical name resolving to the same digest on Ollama 0.40.24,
but did not establish that the setting was honored. A model name is not proof
of installed weights or server capability: tags can change and the caller must
qualify its own deployment. ExecIt cannot fail closed against an Ollama server
that silently ignores this field; this option requests a setting rather than
enforcing a guarantee. The result and
content-free sink report the typed caller request separately from the always
unknown observed setting. An accepted request or successful completion does
not prove that Ollama applied it.

The [local compatibility API](https://docs.ollama.com/api/openai-compatibility)
ignores the SDK key. ExecIt supplies a placeholder to the SDK and removes the
header at the transport boundary. This route has no hosted quota configured.
Memory, local server capacity and host resource costs still apply. A loopback
service could forward work elsewhere. ExecIt cannot attest to its identity,
model weights or onward routing.

### Groq

Use a [Groq API key](https://console.groq.com/docs/quickstart) from the intended
organization. Verify its plan and limits before running. No Groq SDK or local
server is needed. The [compatible API](https://console.groq.com/docs/openai)
uses a bearer key. The [model](https://console.groq.com/docs/model/openai/gpt-oss-20b)
is available under multiple plans. ExecIt requests
[`include_reasoning=false`](https://console.groq.com/docs/reasoning) for
text output in both modes. This controls what is returned, not how much
computation the model performs.

The [published free-plan limits](https://console.groq.com/docs/rate-limits)
at review were 10 requests/minute, 100 requests/day, 8,000 tokens/minute and
200,000 tokens/day. These limits can change and apply across the organization.
No account quota, hosted server version, service tier or actual 429 payload
was observed. A paid account can incur charges at this same URL. ExecIt has
no way to infer the plan or the owner of a syntactically usable key.

**[EXE-032](https://github.com/lrburkholder/ExecIt/issues/32) follow-up.**
Resume with an explicitly authorized free-tier
account. Record the account limits and installed versions, then check
non-streaming output, ordered streaming, cancellation, cleanup, reported
identity, finish reason and usage against the selected model. Keep secrets
out of the evidence. Record any actual throttling separately from the
synthetic quota test. The hosted check is independent of the Jobwright
proof and ACP agent qualification.

## Live Ollama checks

Run from the checkout on the machine hosting Ollama. A remote shell can
invoke the probe without exposing the Ollama port. Use the Python environment
with ExecIt's dependencies installed. The probe never downloads or deletes
models. It appends a JSON line after each check, including a failed request,
and stops at the first failure with a nonzero exit code. The probe requires
the reported name to match the requested name exactly. If a server reports
a canonical name for an alias, inspect both fields in the saved result.

```powershell
$env:OLLAMA_HOST = '127.0.0.1:11434'
$output = Join-Path $PWD 'ollama-results.jsonl'
ollama --version
ollama list
$model = 'qwen2.5:0.5b'  # Replace with the installed model you want to test.
python -B -m qualification.exe024.ollama_probe $model --output $output
Get-Content -LiteralPath $output | ForEach-Object { $_ | ConvertFrom-Json } |
    Format-Table model,mode,status,seconds,content -Wrap
```

Repeat with another name and the same output path to compare models.
The file records timestamps, requested and reported models, output, token
counts, timings and local cleanup. The normal and streamed requests use the
same prompt, temperature zero, 48 output tokens, no retries and a 180-second
deadline. The third check deliberately cancels on the first content fragment.
Elapsed time includes setup and possible model loading. This checks transport
and reporting, not model quality or sustained throughput.

**2026-12-17.** Ollama 0.40.23 served `qwen2.5:0.5b` (digest prefix
`a8b0c5157701`) under both names in the matrix. The first three rows
test the newly admitted `library/` name. The last six repeat both names
after disabling OpenAI model-name heuristics for Ollama. Both completed
modes reported 46 input and 30 output tokens. Cancellation retained `1`
with unknown counts and completed local cleanup.

**2026-12-16.** On Windows 11 with Ollama 0.40.22 and an RTX 4060 Laptop GPU, the first
`qwen2.5:0.5b` request hit a 60-second deadline. A separate warm run with
a 120-second deadline returned the numbers 1 through 10 in both modes
(46 input and 30 output tokens), retained the first fragment on cancellation,
and finished local cleanup. Ollama reported digest prefix `a8b0c5157701`
and 100% GPU placement. Both mandatory locality and zero-cost checks failed
before dispatch as expected.

The [six Qwen3.5 checks](../qualification/exe024/ollama-2026-12-16.jsonl)
ran on the same laptop, first 4B and then 9B. Ollama
reported Q4_K_M, a 4,096-token context and 100% GPU placement for each.
The prompt was “Count from one to ten in English, separated by commas.
Only output the list.”

| Tag and digest prefix | Normal | Stream | Input / output tokens per completed call | Retained on cancellation |
| --- | --- | --- | --- | --- |
| `qwen3.5:4b` · `d8b0f5e9760c` | 36.438 s | 0.322 s | 29 / 20 | `one` |
| `qwen3.5:9b` · `56671c2ab938` | 8.300 s | 0.756 s | 29 / 30 | `1` |

Normal and streamed output matched for each model. 4B returned
`one, two, three, four, five, six, seven, eight, nine, ten` and 9B returned
`1, 2, 3, 4, 5, 6, 7, 8, 9, 10`. Both reported `stop` on completed requests.
Both cancellations left token counts unknown and local cleanup completed.
The first call included loading and the next reused the model. These single
observations cannot establish which model loads faster.

## Synthetic checks

**Installed environment.** Windows 11 AMD64 build 26300, CPython 3.14.6,
Pydantic AI Slim 2.79.0 with the OpenAI extra, OpenAI 3.65.0, HTTPX2 2.18.0
and HTTPCore2 2.18.0. The tests imported ExecIt from the checkout using
these installed dependencies. Follow the [development install](../README.md#status-and-installation)
and activate that environment first.

**Results on 2026-12-17.** All 32 contract tests passed, including six route tests with
multiple cases. All 141 tests in the full suite passed, including those 32.
Both runs had zero skips.

Run from the repository root in PowerShell. No keys or servers are needed.
Replace the last argument with the class name followed by any method from
the table to isolate a scenario.

```powershell
$env:PYTHONPATH = "$PWD;$PWD/tests"
$env:EXECIT_TEST_ADAPTER = 'support.execution_bridge'
python -B -m unittest -v test_direct_contract.FreeModelContractTests
python -B tests/run_contract.py
python -B -m unittest discover -s tests -q
```

The [test transport](../tests/support/bridge_transport.py) checks the original
POST URL independently and forwards only to the test peer on numeric loopback.
The peer records headers and body. Tests exercise Pydantic AI direct requests,
the OpenAI SDK, stream processing and the public execution handle.

| Method in [FreeModelContractTests](../tests/test_direct_contract.py) | Observed result |
| --- | --- |
| `test_explicit_route_headers_settings_and_evidence` | Both modes sent the selected model, message, temperature and token limit. Ambient OpenAI headers and URL did not cross providers. The peer received only the selected credential mode. Ordered deltas formed the expected content. Requested and reported models stayed distinct. The attempt retained counts of 3 input and 2 output tokens. |
| `test_route_mismatch_and_unverified_guarantees_precede_resolution` | Wrong endpoint, unsupported Groq model or wrong credential mode failed before resolution. Mandatory `LOCAL_ONLY` and `ZERO_COST` each produced a constraint failure with zero attempts and zero transport calls on both targets. |
| `test_unusable_hosted_credential_never_reaches_transport` | Empty, blank and malformed resolved keys failed configuration before any attempt. |
| `test_rejections_and_exhaustion_do_not_retry_or_redirect` | A 307, a 429 with `insufficient_quota` and a 429 rate limit each stopped after one request. The other peer received nothing. Groq's synthetic 401 was sanitized. Neither quota nor rate-limit responses triggered backoff, substitution or replay. |
| `test_retry_stays_on_route_and_interrupted_usage_stays_partial` | An injected failure before send allowed one retry on the same route. The interrupted stream retained partial text, identity and reported counts of 3 and 0. The first attempt's usage stayed unknown. No further replay occurred. |
| `test_stream_cancellation_cleans_up_without_replay` | Cancellation after dispatch propagated and retained the interrupted attempt. Local cleanup completed. Remote termination and billing remain unknown. |

### What zero means

| Evidence | Interpretation |
| --- | --- |
| Unknown cost | Both routes return unknown cost. The synthetic top-level `cost: 0` lacks a qualified field mapping, currency and scope. A measured zero token count cannot supply those. |
| Reported zero | Requires an explicit provider charge of zero with currency and scope. Neither route currently maps such a field. |
| Estimated zero | Requires a price source, applicable tier and usage inputs. ExecIt calculates no estimate for these routes. |
| Preventive guarantee | Requires independent controls covering every attempt and any in-flight work. Neither the endpoint nor a published plan provides such evidence. |

See the [constraint decisions](exe-012-constraint-qualification.md) and
[evidence contract](exe-011-execution-evidence-contract.md). An application
requiring locality or zero cost must keep the corresponding constraint enabled.

## EXE-016 handoff

**2026-12-17 follow-up.** With this checkout on `PYTHONPATH`, 22 of 23
[Battalion integration cases at fb5d14e](https://github.com/lrburkholder/battalion/blob/fb5d14e5db539a5318c2f1be8adde9145d815754/tests/test_execit_client.py#L175)
passed. The `unqualified-tag` case expects zero attempts for `ollama/other`.
The adapter now sends `other` once to the scripted peer. Move that name
to the successful request cases and keep a malformed endpoint in the
rejection cases. Consumers that require a model allowlist must check it
before calling ExecIt.

A temporary copy of the Battalion tests exercised `other`,
`team/custom-model:v2` and `o1-mini:local` in both success modes and
replaced the rejected tag with a trailing slash on the endpoint. All 29
cases passed against scripted responses. The Battalion checkout and its
installed wheel were unchanged.

### Original handoff

[ADR 0001](adr/0001-direct-inference-backend.md) keeps the EXE-014 OpenAI
boundary. EXE-024 supersedes the original [EXE-004](exe-004-direct-inference-qualification.md)
deferral for free-model work. EXE-016 owns Battalion integration and parity.

| Target | Verified here | Remaining work before adoption |
| --- | --- | --- |
| Ollama | Keyless loopback URL with an explicitly selected port, both modes and shared controls above. See the per-model live checks for observed behavior. | Map Battalion's LiteLLM `ollama_chat/` naming and native base address explicitly. Verify any additional model and its generation settings separately. |
| Groq | Fixed hosted URL, resolved bearer header, text request, synthetic error and stream handling | EXE-032 owns authenticated verification. Check Battalion transcript and credential mapping in EXE-016. |

For both, preserve unknown usage and cost in durable records. Reconcile
Battalion's broader retries and policy classifications with ExecIt's limited
before-send retry and mandatory constraint checks. Keep model selection,
budgets and durable state in the consumer.

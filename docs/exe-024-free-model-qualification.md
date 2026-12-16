# EXE-024 · Local and hosted direct inference

**Synthetic qualification only, 2026-12-16.** The two targets below passed
through ExecIt's installed backend to a scripted HTTP peer. No Ollama server,
model weights, Groq account or live inference service was exercised.

## Target selection

Supply the exact `Target(provider, model, endpoint)` from the
[offline examples](../README.md#experimental-local-and-hosted-targets).
ExecIt appends `/chat/completions` to the selected base URL.

| Provider | Model | Required base URL | Credential |
| --- | --- | --- | --- |
| `ollama` | `qwen2.5:0.5b` | `http://127.0.0.1:11434/v1` | Explicit `None`. No resolver call or Authorization header. |
| `groq` | `openai/gpt-oss-20b` | `https://api.groq.com/openai/v1` | Opaque reference to a Groq key, resolved at execution. |

Aliases, other tags, different ports, trailing slashes, query strings, hosted
Ollama, routers and arbitrary compatible URLs are unsupported. A missing or
mismatched endpoint fails preflight. The `openai/` prefix in the Groq model
ID is part of the model name. ExecIt never selects another destination on
error. The original `openai` provider still requires `endpoint=None` and
uses only `https://api.openai.com/v1/chat/completions`.

### Ollama

For a future local run, install [Ollama for Windows](https://docs.ollama.com/windows),
start its local server and run `ollama pull qwen2.5:0.5b`. The
[model catalog](https://ollama.com/library/qwen2.5:0.5b) lists a 398 MB
Q4_K_M artifact. Record `ollama --version` and `ollama list` at test time
because tags can change. No installation, version or digest was verified here.
The lightweight model makes it practical to check the protocol on a laptop.
Hardware fit, performance and answer quality remain unmeasured.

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

## Synthetic checks

**Installed environment.** Windows 11 AMD64 build 26300, CPython 3.14.6,
Pydantic AI Slim 2.79.0 with the OpenAI extra, OpenAI 3.65.0, HTTPX2 2.18.0
and HTTPCore2 2.18.0. The tests imported ExecIt from the checkout using
these installed dependencies. Follow the [development install](../README.md#status-and-installation)
and activate that environment first.

**Results.** All 32 contract tests passed, including six route tests with
multiple cases. All 127 tests in the full suite passed, including those 32.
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
| `test_route_mismatch_and_unverified_guarantees_precede_resolution` | Wrong endpoint, model or credential mode failed before resolution. Mandatory `LOCAL_ONLY` and `ZERO_COST` each produced a constraint failure with zero attempts and zero transport calls on both targets. |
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

[ADR 0001](adr/0001-direct-inference-backend.md) keeps the EXE-014 OpenAI
boundary. EXE-024 supersedes the original [EXE-004](exe-004-direct-inference-qualification.md)
deferral for free-model work. EXE-016 owns Battalion integration and parity.

| Target | Verified here | Remaining work before adoption |
| --- | --- | --- |
| Ollama | Keyless fixed URL, both modes and shared controls above | Verify the actual server, digest, generation parameters, stream usage and cancellation. Map Battalion's LiteLLM `ollama_chat/` naming and native base address explicitly. Other local models need separate checks. |
| Groq | Fixed hosted URL, resolved bearer header, text request, synthetic error and stream handling | Verify account eligibility, model availability, response format, reasoning suppression, usage frames and quota errors on a real free account. Check Battalion transcript and credential mapping. |

For both, preserve unknown usage and cost in durable records. Reconcile
Battalion's broader retries and policy classifications with ExecIt's limited
before-send retry and mandatory constraint checks. Keep model selection,
budgets and durable state in the consumer.

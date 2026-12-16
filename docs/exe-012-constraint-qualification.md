# EXE-012 · Mandatory execution constraints

The consumer chooses the target, policy and acceptable evidence. ExecIt can
enforce the outbound endpoint, credential presence, request mode and retry
allowance for its OpenAI Chat Completions adapter. It cannot verify where a model
runs, guarantee a zero bill, force remote termination or isolate an ACP process.

## Admission contract

Pass a tuple of `execit.Constraint` members in `Request.constraints`. All members
are mandatory for one execution, including every attempt. An empty tuple leaves
the standard target, credential and input checks in place. Use
`preflight(request, stream=False)` to validate locally without resolving secrets.
Pass the same boolean mode as for `Execution`. Admission says nothing about the
validity of the key, backend installation or remote model availability.

`Execution.run()` takes the frozen request and streaming mode at entry and runs
preflight again. Requirements check the caller's settings without changing them.
A failed constraint returns a preflight failure with category `constraint` and a
fixed `detail` code. Unknown values fail first, then conflicting modes, then the
first unmet requirement in tuple order. Invalid request configuration or an
unsupported target can fail earlier. Streaming preflight failures use the shared
cleanup budget for terminal delivery so an expired execution deadline cannot
turn a rejection into a provider timeout.

## Preventive checks

The target below is `Target("openai", "requested-model")` with the fixed
`https://api.openai.com/v1/chat/completions` URL. The test transport checks the
outgoing POST and URL before forwarding only to a selected loopback peer.
Each **admit** control completed with one attempt and one recorded request in
the expected mode. Every **preflight reject** below produced zero resolver
calls, zero attempts and zero requests. The table records expected decisions
and observed results. Test names refer to
[the direct contract suite](../tests/test_direct_contract.py) unless linked separately.

| Scope and required evidence | Expected decision and mechanism | Observed result and test |
| --- | --- | --- |
| Endpoint for each request | Admit the fixed route. Reject any public override before resolution. Disable ambient routing and redirects. | Both modes reached only the selected peer with the requested model. Other peer received nothing. Custom URL rejected with `custom_endpoint_unsupported`. A 307 failed after one request without forwarding. See `test_matching_constraints_reach_only_the_selected_target`, `test_custom_endpoint_is_rejected_before_credential_resolution` and `test_redirect_does_not_forward_credentials_or_change_target`. |
| Credential for this execution | Require a nonempty reference in preflight and a nonempty resolved string before dispatch. | Synthetic credential admitted. Missing reference rejected with `credential_reference_required`. Empty resolved key failed after resolution with zero attempts and requests. See `test_missing_credential_and_unsupported_constraint_fail_before_dispatch` and `test_local_address_missing_key_and_zero_charge_do_not_verify_guarantees`. |
| Adapter capability and selected mode | Admit `STREAMING` with `stream=True` and `NON_STREAMING` with `False`. Reject opposite or contradictory settings and unsupported tool calling. | Matching modes sent the expected wire flag and returned text. Preflight rejected mismatches with `streaming_required` or `non_streaming_required`, both modes with `conflicting_stream_modes`, and `TOOL_CALLS` with `tool_calls_unsupported`. See `test_matching_constraints_reach_only_the_selected_target` and `test_constraint_rejections_precede_credentials_and_dispatch`. |
| ExecIt attempts per execution | Admit `NO_RETRIES` only with zero additional attempts configured. SDK retries stay disabled. | Both matching controls succeeded. The default allowance of one failed preflight with `retries_disallowed`. An injected eligible failure with zero allowance produced one attempt, zero requests and no backoff. See the mode tests above and `test_zero_retry_allowance_does_not_replay_qualified_failure`. |
| Unknown requirements | Reject without echoing input, even alongside a supported requirement. | `unsupported_constraint` for unknown strings and malformed members. See `test_missing_credential_and_unsupported_constraint_fail_before_dispatch` and [preflight tests](../tests/test_preflight.py). |

The [adapter test](../tests/test_adapter.py)
`test_execution_keeps_the_admitted_request_and_mode_during_resolution` replaced
the handle's request and mode during credential resolution. The peer still saw
the admitted model and mode, and the report kept the original request ID.
The [deadline test](../tests/test_execution.py)
`test_stream_deadline_does_not_mask_constraint_rejection` retained the original
preflight reason. These controls cover ExecIt's own dispatch decisions. They
cannot constrain downstream routing, provider retries or calls made outside ExecIt.

## Unverifiable guarantees

All three cases in `test_constraint_rejections_precede_credentials_and_dispatch`
were expected to fail preflight and did so. Rejecting a request prevents its
dispatch. It establishes none of the requested remote guarantees.

| Requirement | Evidence that would be necessary | Observed failure detail |
| --- | --- | --- |
| `LOCAL_ONLY` | Independent evidence covering inference location and onward routing for all attempts | `locality_unverified` |
| `ZERO_COST` | A preventive control covering charges for this account, route, retries and in-flight work | `zero_cost_unverified` |
| `REMOTE_TERMINATION` | A mechanism to stop remote work on cancellation and independently confirm termination | `remote_termination_unverified` |

In `test_local_address_missing_key_and_zero_charge_do_not_verify_guarantees`,
a literal loopback endpoint was rejected and an empty key could satisfy neither
locality nor cost admission. The unconstrained control received a synthetic
`cost: 0` field. The adapter has no qualified charge mapping and returned
unknown cost as expected. A reported zero, an estimated zero and a verified
guarantee require different evidence. Zero token counts also leave cost unknown
(`test_missing_usage_stays_unknown_and_reported_zero_stays_zero`).

Under the [threat model](exe-003-threat-model.md), recording a charge would be
**observational**. Comparing it to policy after dispatch would be **detective**.
Stopping later work would be **reactive**. None prevents a charge already
incurred. Charge detection and account-level spending controls remain untested.

## Cancellation and agent isolation

Cancellation after dispatch is **reactive**. In
`test_cancellation_propagates_and_report_survives_sink_failure`, cancelling a
held request propagated cancellation and retained one attempt and one request.
As expected, `cleanup_incomplete=False` and the sink failure was recorded
separately. With a blocked synchronous callback,
[`test_cancellation_during_blocked_callback_retains_partial_report`](../tests/test_adapter.py)
retained partial output and set `cleanup_incomplete=True` as expected. The flag
describes observed local cleanup only. Remote termination and billing stayed unknown.

**ACP has no filesystem or process isolation in ExecIt.** The earlier
[EXE-005 Windows experiment](exe-005-acp-qualification.md) with ACP SDK 1.1.0
observed a descendant still responding after the direct child was reaped
([`test_descendant_survives_sdk_direct_child_shutdown`](../qualification/exe005/test_acp.py)).
Permission prompts and scoped tools cannot contain arbitrary processes.
Symlink, junction, tool and process escape resistance remain untested. No
containment is claimed. [EXE-015](https://github.com/lrburkholder/ExecIt/issues/15)
must reject mandatory isolation before launch unless a separate enforcer is qualified.

## Reproduction and handoff

- **Inspected and installed, 2026-12-16.** The source and tests committed as
  `62f6796` ran from the checkout on Windows 11, CPython 3.14.6, with Pydantic AI
  Slim 2.79.0, OpenAI 3.65.0, HTTPX2 2.18.0 and HTTPCore2 2.18.0 installed.
- **Synthetic.** The [bridge commands](../tests/README.md#exe-012-constraint-qualification)
  passed 26 contract tests and 120 tests in the full suite, including those 26.
  Both runs had zero skips. ACP evidence above comes from the earlier spike.
- **Authenticated.** No live provider, real model, billing account or external
  enforcer was exercised.

[EXE-024](https://github.com/lrburkholder/ExecIt/issues/24) should repeat these
controls for each concrete local and hosted free-tier route. Record the endpoint,
versions, routing, key or keyless mode, quota and evidence source separately.
Pair an allowed request with rejection of each unverifiable mandatory guarantee.
Check exhausted quota without fallback and distinguish synthetic, local and
authenticated observations. The OpenAI results do not qualify another route.

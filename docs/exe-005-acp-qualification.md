# EXE-005: ACP qualification

This is a qualification spike, not an ExecIt implementation or a backend selection. Both agents exercised are synthetic subprocesses; no real agent, credentials, paid inference or external provider has been tested.

## Environment and reproduction

**Installed and inspected:** On 2026-12-07, Windows, CPython 3.14.6, pip 26.1.2, the official `agent-client-protocol==1.1.0` wheel was installed without extras. Its bundled license is Apache 2.0. Its installed v1 generated schema identifies `schema-v1.35.0`, and `PROTOCOL_VERSION` is 1. This schema tag is distinct from the wire protocol version. The SDK also contains experimental v2 bindings; they were not exercised. The SDK directly requires `pydantic>=2.7` and `pydantic-core>=2.18.1`; the six resolved distributions are recorded in [requirements.txt](../qualification/exe005/requirements.txt). This is an environment snapshot, not a hashed cross-platform lockfile. Optional HTTP and telemetry extras were not installed.

```powershell
python -m venv .exe005
.\.exe005\Scripts\python.exe -m pip install -r qualification/exe005/requirements.txt
.\.exe005\Scripts\python.exe -B -m unittest discover -s qualification/exe005 -v
```

The 14 tests passed in the stated environment with local process and asyncio access outside the sandbox. The sandboxed Windows async runner hung before executing the test. No network or credentials are needed by these tests after installation.

## Evidence so far

**Synthetic:** The SDK client launches a separate SDK-based agent over stdio, negotiates protocol version 1, creates a session, receives a text update, and observes `end_turn`. An invalid prompt fixture returns JSON-RPC error `-32602`. The agent advertises no session loading and its explicit handler returns `-32601`. After a running prompt sends an update, `session/cancel` causes this cooperative double to return `cancelled`; cancelling the client task separately sends request cancellation that reaches the agent handler. A synthetic permission request reaches the client, which returns a cancelled outcome that the agent reports. The fixture does not run a tool and does not demonstrate containment.

**Synthetic:** An agent that exits with code 17 during a prompt produces `ConnectionError` and is reaped. A child that ignores stdin times out during initialization; with a 0.2-second shutdown timeout the SDK context exits with a reaped child on Windows. The installed SDK transport attempts stdin closure, waits, then terminates and, if needed, kills the direct process. These observations apply to the fixtures, not arbitrary agents. In particular, cooperative cancellation does not establish that remote work or descendants stop, and a reaped direct child does not establish process-tree cleanup. Forced-kill escalation, stderr saturation and non-Windows platforms were not tested.

**Synthetic, Windows process tree:** An SDK-launched agent starts a separate, bounded descendant with stdio disconnected. After the SDK context exits and the direct agent has a return code, the test signals the descendant through a temporary file; the descendant responds, showing it was still running after agent cleanup. The test releases it in a `finally` block and it also has a 20-second self-exit deadline. This establishes that the tested SDK shutdown does not by itself contain this descendant. It does not test Windows job objects, other launch configurations or operating systems. ExecIt needs an explicit process-tree containment and cleanup mechanism where that guarantee is required.

**Synthetic/inspected:** A separate fixture using the inherited SDK `Agent.load_session` stub returns a response despite advertising `load_session=False`; it does not raise method-not-found. This is a fixture/SDK behavior, not a claim about other agents. Check negotiated capabilities before optional calls, fail closed when required support is absent, and do not assume every agent rejects unsupported operations itself.

**Synthetic, independent wire peer:** A separate hand-written, Python standard-library JSON-RPC subprocess, with no SDK import, exchanges initialize, new session, a text prompt, a session update and completion with the SDK client. It also returns authentication-required before accepting a synthetic authentication method and then accepts a session load and prompt. This tests interoperability with one deliberately small peer, not a real agent or general ACP conformance. No credential or actual authentication system is involved; session loading does not test history replay or persistence.

**Synthetic, protocol boundaries:** The wire peer returns incompatible protocol version 999; the SDK exposes it as a normal initialize response rather than rejecting it. The consumer must check the negotiated version before proceeding. A malformed JSON line during initialization leaves the request pending until the caller's timeout; it does not yield a successful response in this fixture. Other invalid JSON-RPC envelopes, schema errors and recovery behavior are untested. The SDK-agent fixture also passes a selected permission option ID back to the agent; neither permission outcome enforces a constraint.

**Inspected/documented:** The SDK supplies protocol models, JSON-RPC connection machinery, stdio process helpers and capability fields. [ACP documents](https://agentclientprotocol.com/protocol/overview) the protocol and the SDK's [v1 guide](https://agentclientprotocol.github.io/python-sdk/protocol-features/) distinguishes session cancellation from request cancellation. ExecIt still needs explicit target and version admission, capability preflight, authentication handling, evidence, timeout and process lifecycle policy, and independently enforced constraints. ACP permissions are requests, not proof of operating-system containment. Keep SDK protocol models inside the integration until a separately qualified application contract is defined.

## Acceptance review

| EXE-005 criterion | Evidence and boundary |
| --- | --- |
| Protocol, SDK, license and dependencies | The installed SDK, wire version, schema tag, license and resolved dependency snapshot are identified above. The snapshot is not a production dependency decision or cross-platform lock. |
| Credential-free lifecycle double | The SDK-based and independent wire peers cover the requested lifecycle, event, error, cancellation and direct-process cases. The descendant test establishes a cleanup limitation, not a containment guarantee. |
| ACP versus ExecIt responsibilities | ACP provides communication and capability/permission exchanges; ExecIt must manage target admission, mandatory constraints, auth, evidence, deadlines and lifecycle as described above and in [EXE-003](exe-003-threat-model.md). |
| Unsupported capabilities | The rejecting fixture returns `-32601` and advertises no session load; the inherited-stub test shows why the client must check capabilities. Unknown or unqualified features are listed below. Production preflight and error reporting remain implementation work, with no fallback implied by this spike. |
| Application-facing boundary | The SDK types occur only in qualification fixtures. No public execution contract is introduced here; [EXE-010](https://github.com/lrburkholder/ExecIt/issues/10) will specify that boundary after qualification. |

## Requirement for ACP implementation

[EXE-015](https://github.com/lrburkholder/ExecIt/issues/15) must not treat SDK context exit or termination of the direct agent as proof that descendants stopped. When a caller requires process-tree containment or cleanup, the implementation must use a separately qualified mechanism for the actual platform and configuration, or reject the mandatory requirement before execution. Record the mechanism and observed cleanup outcome separately from agent-reported cancellation; if containment is not required or cannot be observed, report the limitation rather than claiming success. This is a requirement, not evidence that a suitable mechanism has been implemented.

## Remaining work and limits

The hand-written peer provides an independent wire implementation for a narrow happy path and the listed edge cases, not an independent conformance suite. Real authentication, session history replay, remote transports, process-tree containment, cross-platform behavior, real agents and actual containment remain unqualified. ACP capabilities and permission exchanges are peer reports, not evidence of enforcement. Do not silently substitute a capability or claim a supported execution path from this spike. The owner intends free-model implementation before agent qualification in EXE-006 and EXE-007; EXE-010 defines the application boundary and EXE-015 implements the integration.

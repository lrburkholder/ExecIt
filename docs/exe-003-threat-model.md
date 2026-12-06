# EXE-003: Execution threat model and constraint semantics

## Status and scope

This is a design contract for future implementation, not a claim that ExecIt currently enforces or verifies any constraint. It covers explicitly selected model/provider requests and external agent processes, including ACP sessions. Consumers choose policy, targets, required constraints, and what evidence is sufficient; ExecIt evaluates and enforces supported mechanics or invokes an explicitly selected external enforcer. Unsupported guarantees are not implied by an adapter, protocol, or provider name. ExecIt does not select replacement targets, orchestrate workflows, or own durable Run state.

The baseline is the [EXE-002 static audit](exe-002-battalion-audit.md), which pins inspected Battalion source to commit `c2a2a0ac03bf0fcd4c15d3c7e51f55e5cd86d699`. It found scoped tool binding and a cost admission policy, not a qualified agent sandbox or preventive charge control. [Battalion #411](https://github.com/lrburkholder/battalion/issues/411) is a proposed containment pilot, not proof of containment. No ExecIt implementation, runtime tests, installed enforcer, or authenticated provider behavior has been qualified here.

## Assets and trust boundaries

| Boundary | Threat and required treatment |
| --- | --- |
| Consumer → ExecIt | A caller supplies policy and authorization context; validate inputs and enforce declared requirements, but do not assume the caller's policy is correct. Treat prompts, tool arguments, and returned content as untrusted data, not authority to expand capabilities. |
| ExecIt → model/provider | The provider receives submitted content and any request credentials and may retain, disclose, misreport, route, or act on it outside the host's control. TLS or a provider assertion alone does not establish locality, retention, upstream identity, or cost. Consumer policy determines whether disclosure to that endpoint is acceptable. |
| ExecIt → agent/process | An agent can issue arbitrary actions within its actual authority, spawn children, and try to bypass cooperative tools. ACP is a communication protocol, **not a sandbox**. A scoped tool restricts actions through that tool only; direct shell, filesystem, network, inherited handles, and subprocesses require separately qualified OS/process containment. |
| Process → host | Host files, environment, network, credentials, devices, and other processes are assets. An explicit external enforcer must cover the requested operations, descendants and escape paths for the actual platform. A writable directory alone does not prevent symlink, path-race, inherited-handle, or network escape. Treat host compromise and a compromised enforcer as outside a guarantee unless specifically addressed. |
| Credentials → adapters and processes | Resolve secret references as late as practical and disclose only to the intended component. Do not place secret values in persisted configuration, command arguments, logs, exceptions, stream events or evidence. Control inherited environment, files and handles; an agent with access to a credential can use or exfiltrate it. Redaction is defense in depth, not a guarantee against arbitrary generated output. |
| Execution → evidence consumer | Provider output, usage, routing, and cost are provider-reported claims; agent output is agent-reported. Local observations and independently verified measurements must be labeled with their source, scope and limitations. Evidence may be absent, forged, incomplete or delayed; never turn unknown into zero or infer verification from an assertion. Protect transport and storage according to consumer requirements; ExecIt does not supply durable or tamper-proof storage by default. |

Prompt injection, malicious or faulty providers and agents, misconfiguration, credential leakage, unexpected side effects and incomplete evidence are in scope. Physical host compromise, a malicious consumer, provider internals, and guarantees outside an explicitly qualified enforcer are not assumed controlled by ExecIt.

## Constraint contract

Each requested constraint must identify its target and scope, mandatory or optional status, enforcement or verification mechanism, required evidence and timing. A capability is usable only when its mechanism is supported and qualified for the actual backend, platform and configuration. The following categories describe what a mechanism does, not its marketing label:

| Category | Semantics and examples | Limit |
| --- | --- | --- |
| Preventive | Blocks a prohibited action before it occurs, within the enforcer's stated boundary; for example, an OS-enforced network deny or a request rejected before dispatch. | Only as complete as the enforcement boundary and its assumptions. A cooperative tool's path check prevents access through that tool, not through the process generally. |
| Detective | Identifies an observed violation, such as an independently monitored prohibited access attempt. | Detection does not undo an action and may miss unobserved activity. |
| Reactive | Responds after a trigger, such as terminating a process or stopping further attempts after a violation. | Prior effects and in-flight requests may already have happened; termination may not reach escaped descendants. |
| Observational | Records an event or claim, such as provider-reported tokens, cost or routing. | Reporting neither prevents nor proves absence of violations. Missing information stays unknown. |

Before any execution or external side effect, evaluate every mandatory constraint against the actual target and applicable enforcer, including whether required verification is available. Reject when a mandatory constraint is unsupported, unavailable, unverifiable, contradictory or cannot be established; report the constraint and reason without secrets. Unknown is not success. An optional constraint may be unmet only when the consumer has explicitly made it optional; disclose the resulting limitation. Never silently weaken constraints, change target, or substitute a backend/enforcer. Preflight itself must not make a paid inference request unless explicitly authorized.

Preflight is not a permanent guarantee: bind checks to the configuration and execution they cover, revalidate when material conditions change, and fail closed before further actions when a mandatory guarantee is lost. Stop or terminate where supported, report partial execution and uncertain side effects, and do not claim rollback. Consumers decide recovery and reconciliation. Bounded retries must not bypass constraints or automatically replay operations with uncertain side effects.

For example, a mandatory “no network for this agent and descendants” requires an enforcer qualified to deny all relevant egress for that process tree on the actual host. A restricted file tool or an ACP permission prompt is insufficient; if that enforcer cannot be established, reject before starting the agent. A reported network violation after execution is detection, not prevention.

## Locality and spending

Consumers define their local/free/paid admission policies and acceptable evidence. A local-looking URL, keyless configuration, model name, or provider claim does not independently prove where inference runs or that upstream routing cannot occur. A free classification is scoped to its source, target and time; pricing, quotas, routing and billing can change. Unknown locality or cost cannot satisfy a mandatory verified local or zero-cost condition.

Preflight can reject targets lacking the consumer's required evidence before dispatch. It cannot guarantee no charges solely from a provider's pricing description or a post-call usage report. A reported charge can trigger a reactive stop and be recorded as a claim, but cannot reverse a charge already incurred. A hard spending limit requires an independently effective preventive mechanism covering the actual account, requests, retries and in-flight work; if unavailable or unverifiable, reject a mandatory hard limit. Missing usage or cost remains unknown, including for failed attempts.

## Qualification and evidence

Record evidence separately by kind: **advertised/documented** claims from named sources; **inspected** source or configuration at a pinned revision; **installed** component and version on a named platform; **synthetic** tests with their harness and inputs; and **authenticated** tests against a named real service and account context, without exposing credentials. Identify dates, versions, environment, constraint scope, assumptions, result, and evidence source. These categories are not interchangeable: installation does not prove enforcement, a synthetic double does not prove live provider behavior, and authenticated observations do not prove all future behavior. Mark unsupported and untested claims explicitly. Default qualification must run without paid inference; paid or authenticated checks require explicit authorization and are supplementary.

Future implementation and qualification should cover rejection before side effects, unavailable and lost enforcers, scoped-tool escape attempts, secret-safe errors, partial execution, missing or conflicting evidence, and changing cost/locality claims. Choose existing standards and mechanisms where suitable, and document precisely what each one enforces and verifies.

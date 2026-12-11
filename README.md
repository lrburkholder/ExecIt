# ExecIt

ExecIt is a lightweight Python library for governed AI model and agent execution. Its mission is to provide reliable, observable and constrained execution through existing open standards, with minimal application coupling.

## Project identity

- Repository: [lrburkholder/ExecIt](https://github.com/lrburkholder/ExecIt)
- Planned Python distribution and import name: `execit`
- License: [MIT](LICENSE), copyright 2026 Luke Burkholder

The distribution and import names are provisional until the first release is accepted by PyPI. There is no published package or supported installation yet. Version, Python compatibility, dependencies and build metadata will be established for the first useful release.

## Scope

ExecIt is intended to provide application-independent execution mechanisms for explicitly selected model and agent targets, including constraints and execution evidence. Consumers retain decisions about policy, orchestration, roles and durable application state. Battalion is an initial consumer, not an architectural dependency or owner; ExecIt is not a workflow engine or agent orchestration framework.

The initial direct inference backend is selected in [ADR 0001](docs/adr/0001-direct-inference-backend.md).
The proposed request, result and streaming boundary is specified in the [direct inference contract](docs/exe-009-direct-inference-contract.md).
The proposed usage, attempt and qualification evidence is specified in the [execution evidence contract](docs/exe-011-execution-evidence-contract.md).

## Release status

This repository is at the planning stage; no implementation is available yet. The first release is tracked in [issue #18](https://github.com/lrburkholder/ExecIt/issues/18) and is gated on a useful implementation and its qualification. At release time, confirm that PyPI accepts `execit`; an absent project page does not establish registration eligibility or reserve the name. PyPI may reject a name for other reasons, including similarity or a prohibited name; see [PyPI's naming guidance](https://docs.pypi.org/project-management/choosing-a-name/). Do not publish an empty package to reserve the name.

# Project instructions

## Branches

- Create a new branch for each ticket named `EXE-{ticket number}` (for example, `EXE-18`).

## Commits

- Use [Conventional Commits](https://www.conventionalcommits.org/) for commit messages, such as `feat: add execution limits` or `fix: reject invalid targets`.
- Use an appropriate type and optional scope, and describe the change in the imperative. Mark breaking changes according to the Conventional Commits specification.

## Development workflow

- Follow red-green-refactor for behavior changes:
  1. **Red:** Write a focused test that describes the desired behavior, and run it to confirm it fails for the expected reason.
  2. **Green:** Make the smallest change that makes the test pass, then run it again.
  3. **Refactor:** Improve the design while keeping the tests passing.
- Run the relevant tests after refactoring and any broader checks appropriate to the change.
- Documentation-only and other changes without testable behavior do not require an artificial failing test.

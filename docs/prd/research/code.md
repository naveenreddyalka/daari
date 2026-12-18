# R4 — Use execution evidence to evaluate code

**Proposed · depends on [R0](index.md) · informed by [Model Cascading for Code](../../research/literature.md).**

## Problem and scope

Routing a request to a test command is not the same as checking whether a
generated patch works. A developer needs an independent reason to trust a
candidate and a reliable distinction between a broken patch and a broken
test environment. Begin with offline Python functions and small repairs in
licensed public fixtures. No automatic execution in a user's checkout.

**Implemented pilot:** the [local paired runner](../../research/evidence.md#paired-local-pilot)
tests restricted model-generated integer-list expressions in disposable
containers. It does not accept arbitrary patches or run repository tests.
The separate replay below still needs neither Docker nor a model.

## Replay the decision rule

Run `python -m daari.eval.code_fixture` from an installed checkout.
This is a **synthetic replay**, not a sandbox or an execution benchmark.
It neither accepts patches nor runs code from a candidate. The records
simulate two observations each of the unchanged base and the proposed
repair. The digests identify fixture labels, not real build artifacts.

The classifier requires a matching base, candidate, environment, suite
and check list. An unrelated failure present before and after is not a
regression. A target must fail consistently on the base and pass consistently
on the repair. Previously passing checks must stay green. Missing permission,
missing isolation, timeouts, inconsistent observations and checks marked
vacuous cannot produce a pass. The replay does not detect vacuous tests
from source or verify a runner's isolation itself.

Two of the three cases pass the public checks. Only one receives a passing
final grade; the other fails a separate synthetic criterion. The third
leaves the target unfixed. Join `decisions` to `ledger.episodes` by episode
ID to see the distinction. All charges are unknown, so the [R0](index.md)
summary reports `null` for cost per success. These counts are examples,
not estimates of a real false-pass rate.

## Requirements

1. Pin a clean base snapshot, trusted harness, public checks, resource limits
   and a separate final grader. Run the unchanged base first. Identify existing
   failures and unstable tests. Keep tests and grading rules outside the
   candidate's writable tree; reject edits to the grading surface.
2. Run only approved checks in a fresh, disposable isolated environment with
   no network, credentials, host workspace writes or persistent state. Bound
   CPU, memory, time, processes and output. If isolation or authorization is
   missing, **do not execute**. Model text cannot specify a host command.
3. Attribute `pass`, `regression`, `target_unfixed`, `flaky`, `timeout`,
   `unavailable` or `denied` to the precise candidate and environment
   digest. A lint pass is not a functional pass. A new regression or still
   failing target disqualifies a candidate; ambiguous infrastructure results
   are unknown. Skip further attempts on policy denial.
4. In a separate self-test arm generate a bounded pool of candidate functions
   and assertions. Reject malformed or vacuous assertions and record
   disagreement across candidates. Use public pass fractions only as weak
   ranking evidence. A self-test cannot overrule a trusted failure. Count all
   test generation and execution against the same episode cap.
5. Return structured evidence to [R1](scoring.md) or [R3](cascade.md).
   No raw stdout or source in public records. Recheck a repair from a fresh
   snapshot. Only the independent harness evaluates the final, frozen choice
   on hidden tests. After all decisions are frozen, the [blinded audit](../../research/protocol.md)
   separately grades discarded candidates to measure false passes. Those
   audit labels never enter the controller or change the episode grade.

## Acceptance

- [ ] Fixtures cover a syntax-valid wrong answer, a correct patch, a test
  that passes trivially, an existing baseline failure, a new regression,
  a flaky test, a timeout and a changed candidate after a pass. Evidence
  cannot transfer between digests.
- [ ] Isolation unavailable or access denied yields no invocation. The
  original snapshot and trusted checks are unchanged after each trial.
  A hidden-test failure counts against final success even if all visible
  checks pass.
- [ ] Compare no checks, compile only, public tests, bounded self-tests and
  their combination at the same full budget. Report false passes against
  hidden tests, unnecessary escalations, grader overhead and verified
  successes per dollar. Include an always-strong model with identical
  checks so test access is not confounded with routing.
- [ ] Keep self-testing off if it adds cost without improving held-out
  success at a matched budget. Do not promote live execution as part of
  this offline study.

## Tradeoff

Repository tests are cheap to reuse but may encode the same assumptions
as the code. Generated tests extend coverage yet may reproduce the
generator's error. Paying for an independent grader and retaining failures
is necessary to measure both effects.

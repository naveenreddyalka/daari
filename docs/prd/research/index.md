# R0 — Evidence for local execution decisions

**Product requirements · proposed · 16 December 2026**

Parent: [daari PRD](../PRD.md). Research: [technical report](../../research/paper.md)
and [evaluation protocol](../../research/protocol.md). No new runtime,
configuration key, data collection or model is enabled by this specification.

## User problem

An operator can see that an IDE request went to L3, but not whether the
result solved the problem, whether L4 would have helped, or what the failed
attempts cost. A developer wants a correct result within the project's
permissions, not merely a cheap response. The first deliverable is therefore
a trustworthy measurement path, not a new model.

## Delivery order

1. **R0: reproduce before optimizing.** Build an offline harness for public
   fixtures, record every attempted action and compare existing policies.
   Ship the harness independently even if the following experiments fail.
2. **[R4: code checks](code.md)** supplies optional, execution-based evidence.
   Start with fixed trusted checks and no learned component.
3. **[R1: answer scoring](scoring.md)** and **[R2: first-model selection](selection.md)**
   can proceed independently on the same split manifest. R1 needs graded
   candidates; R2 needs paired outcomes. Neither may train on the final grader's
   sealed test partition.
4. **[R3: bounded cascade](cascade.md)** compares those estimates with the
   simple fixed ladder. Test with and without R4. Do not require a learned
   component that fails its own gate.
5. **[R5: plan reuse](plans.md)** is a separate read-only experiment after
   R0. It does not block the primary paper or share a cache with R1–R4.

The [first offline fixture](../../research/index.md#try-the-accounting-example)
implements the worked example below. The [paired pilot](../../research/evidence.md#paired-local-pilot)
now uses that ledger for model-generated candidates. The
[decision helpers](https://github.com/naveenreddyalka/daari/blob/main/daari/eval/decision.py)
implement a frequency classifier with disjoint calibration, pairwise
outcome counts, legal-action filtering and bounded gain ranking. The list
pilot tests fallback only. A [separate schema study](../../research/evidence.md#json-schema-development-cohort)
fits the first-model baseline on 389 examples and validates on disjoint
keyword blocks. It did not improve over fixed 8B. The study does not meet
the independent-project requirement for promotion.
No production dispatch, paid reservation, live learning or deployment
is enabled. The full experiment contract below remains proposed.

## Shared contract

Use a versioned offline event stream. Preserve nulls and distinguish a zero
charge from an unknown charge. Logical records, not a required storage backend:

- **Run:** schema version, code and config digests, dataset and split digests,
  policy and model revisions, seed, device, rates, limits and allowed actions.
- **Episode:** random ID, public task ID, group, split, initial-state digest,
  permission profile, monotonic start/end, terminal reason and final grade.
- **Attempt:** episode ID and increasing sequence, parent, candidate/action ID,
  eligibility reason, decision-time evidence, score and model version if any,
  result or failure reason, elapsed time, token counts, local occupancy,
  external bytes, USD and provenance (`billed`, `estimated`, `unknown`).
  Include rejected candidates, retries, checks, model loads and shadow calls;
  identify background work separately.
- **Grade:** candidate or final episode ID, independent grader revision,
  result (`pass`, `fail`, `unknown`), reason and visibility (`routing` or
  `evaluation_only`). The online decision view cannot access evaluation-only
  fields or future events.

**Worked ledger:** a failed local attempt costs $0.002 in device time, a
check $0.001 and the successful retry $0.007. This episode contributes
$0.010 and one success. A second episode costing $0.004 that times out
brings the equally weighted cost per success to $0.014, not $0.007.
These are illustrative values. Missing metering blocks the cost claim.

## Constraints across all five proposals

- Existing behavior is the default. New paths are opt-in, initially offline,
  then observation-only with no extra execution unless separately authorized.
  A disabled path adds no calls, model loads, writes or response fields.
- Intersect request, project, tenant, capability, region, budget, time,
  retention and permission limits before ranking and again before dispatch.
  A denial wins. Enforce device-only restrictions on every destination,
  including shared stores, judges and shadows. No frontier is not equivalent
  to no network. Respect cache bypass and zero retention.
- Public experiments use synthetic or licensed fixtures. Production learning
  requires separate informed consent. No raw prompts, code, tool results,
  private paths, credentials or embeddings in exported records. Keep scope
  identifiers local; do not publish hashes of private text. Proposed local
  retention ceiling: seven days or the shorter operator limit; delete derived
  examples and retire affected fitted artifacts on consent withdrawal.
- A missing optional artifact restores the shipped path **before** experimental
  execution. After an attempt, preserve debits and permissions; never restart
  with a fresh budget. Never cache a rejected, uncertain or incomplete answer.
  Streaming stays unchanged in the initial release.

## Acceptance and ownership

- [ ] Evaluation maintainer: repeated seeded fixtures produce identical
  decisions and grades with deterministic executors. Run schema validation
  and verify totals for success, discard, error, timeout and missing price.
- [ ] Router maintainer: test that held-out labels are unreadable at decision
  time, duplicated events cannot double bill, and denied actions never dispatch.
  Record a reason for each missing comparison; missing is neither tie nor loss.
- [ ] Operator: demonstrate no recording under zero retention, no cross-scope
  reuse, no extra work when disabled, and rollback by disabling the policy.
- [ ] Research reviewer: regenerate [the baseline](../../research/evidence.md),
  reconcile every assigned episode and publish the split and analysis plan
  before inspecting test results. Apply the [shared gates](../../research/protocol.md)
  before any claim of overall improvement.

**Tradeoff:** complete paired data is expensive and can increase exposure.
Restrict full comparisons to public offline tasks. Production telemetry alone
cannot answer what an unchosen model would have done.

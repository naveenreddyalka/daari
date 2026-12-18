# R2 — Which model should run first?

**Proposed · depends on [R0](index.md) · informed by [RouteLLM](../../research/literature.md).**

## Problem and scope

The on-device centroid classifier can recognize a coding prompt without
knowing whether a larger model would fix it. After permitted non-model
paths miss, an operator wants to spend more only when a different first
choice is likely to help. Start with one pair of eligible local models.
This component ranks an initial call; it cannot accept an answer, expand
permissions, override a pinned model or skip a required check.

## Requirements

1. Run both model revisions on the same public development task, snapshot,
   decoding budget and grader. Keep four outcomes: only A passes, only B
   passes, both pass, both fail. Missing labels are separate. Record the cost
   and time of both calls. Do not infer the losing outcome from a router log.
2. Train a lightweight local comparison model on **pre-call** features:
   task representation, requested capabilities, context length, model pair
   and device profile. Prohibit answer text, subsequent tool output, served
   tier and final grade as input. Evaluate human preferences separately;
   they are not executable correctness labels.
3. Estimate `P(B only) − P(A only)` as the expected change in binary
   success. Compare it with the incremental cost and time penalties from
   [R3](cascade.md). If both pass, prefer the cheaper eligible option.
   If both usually fail, flag poor absolute support for the controller;
   do not report a relative winner as good enough.
4. Return versioned pair probabilities, support and the reason for the
   recommendation. An unseen pair, fewer than 200 graded development pairs
   in the task family, an invalid embedding or a net advantage within 0.01
   of zero leaves the existing eligible initial choice in place.
   No speculative second call on live traffic.

## Acceptance

- [ ] Swap the A/B identifiers and reverse predicted advantage, retaining
  tie semantics. Test unequal costs, an unavailable favorite, an explicit
  override and forbidden frontier. A high predicted win never bypasses a cap.
- [ ] Compare fixed A, fixed B, shipped heuristics, centroid routing and
  pairwise selection on paired held-out tasks. Report tie and both-fail
  shares, abstentions, calibration, cost at matched success and regret
  against the best allowed observed outcome per task. Label that oracle
  unattainable at serving time.
- [ ] A held-out family and a new model pair are reported separately with
  coverage and fallback frequency. Fallback on an unseen pair tests safe
  degradation, not transfer. A transfer claim requires a separately frozen
  cross-pair predictor that actually selects on unseen pairs.
  If validation cannot beat the cheaper
  fixed model at equal success within budget, leave selection in shadow.
- [ ] Demonstrate invalidation on a changed model digest and no additional
  live calls in observation mode. Report the number of episodes needed to
  amortize offline labeling, or no break-even if savings are nonpositive.

## Tradeoff

Paired execution identifies who actually helps, but it is expensive and
specific to a model pool. A two-model experiment keeps costs bounded.
Adding every pair grows quadratically; require new evidence before extending
the pool. A strong category baseline is cheaper to maintain.

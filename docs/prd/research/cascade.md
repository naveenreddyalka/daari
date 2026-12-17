# R3 — When to check, escalate or stop

**Proposed · requires [R0](index.md); consumes [R1](scoring.md), [R2](selection.md) and optional [R4](code.md).**

## Problem and scope

An ordered ladder may buy a middle model that rarely improves a particular
task. A more expensive first choice can also waste money. Compare a bounded
next-action policy with the existing ladder on non-streaming, independently
gradable requests. Availability failover remains distinct from quality
escalation. Do not replace streaming semantics, user model overrides or
authorization logic.

## Decision contract

1. Honor the existing deterministic paths. Build a feasible set from allowed
   models, checks, returning a qualified candidate and abstention. Exclude
   incompatible capabilities, disallowed destinations, expired deadlines,
   unaffordable actions and repeated identical attempts. Unknown upper cost
   cannot authorize a paid action under a hard cap.
2. Use R2 for the first model if supported. After each observation, keep
   eligible candidates and R1 evidence. Never return an answer that failed
   a mandatory check. For each action estimate incremental success under
   the [report's decision rule](../../research/paper.md), using development
   episodes branched from the same pre-action state. For lookahead, a
   generation runs its required checks then stops with the best qualified
   answer or abstains. An optional check that fails permits one repair on
   the same model, including required checks, if affordable; otherwise stop.
   Include all continuation costs. Recompute after the actual next action;
   these rollouts estimate value, not a commitment. Never branch live effects.
3. Choose the highest positive net gain. Break ties by lower upper-bound
   cost, then lower predicted latency, then stable action ID. If estimates
   are unsupported use the remaining eligible fixed ladder, without
   restarting it. Limit the initial experiment to three model generations
   and two checks per episode, including retries and repairs.
4. Reserve worst-case paid spend atomically before dispatch, bound generation
   length, recheck permissions and cancel at the deadline. Reconcile actual
   charges including failures; keep an unresolved reservation until settled.
   Never assume a timed-out provider cost zero. No downstream call may use
   another tenant's budget.
5. Stop with the best qualified result or an explicit insufficient-evidence
   outcome when no worthwhile legal path remains. An abstention is not a
   successful completion. Log estimates, exclusions, attempted paths, debits
   and the stop reason via the shared record. No uncertain cache writes.

## Choosing the tradeoff

Normalize dollars and seconds by the episode caps, both positive in this
experiment. Search weights from `{0, 0.01, 0.1, 1}` per normalized unit
and acceptance thresholds from `{0.7, 0.8, 0.9, 0.95}` on policy-selection
groups only. Among points satisfying the success and latency margins on those
groups with no violation, minimize cost per verified success; break ties by
higher success then lower p95 then lexicographic parameter order. If none
qualifies, retain the fixed controller. Freeze one policy before the test.

## Acceptance

- [ ] A deterministic fixture skips an unhelpful L4 from L3, another chooses
  a check over L5, and a third keeps an earlier qualified answer when the
  latest is worse. Include a negative-gain stop and an all-failed abstention.
- [ ] Test no-frontier, device-only, explicit override, exhausted deadline,
  lost permission, changed capabilities and two concurrent calls competing
  for the last reservation. Denials cause zero forbidden dispatches,
  including shadows, and no duplicated side effects.
- [ ] Unavailable estimators leave the existing policy usable. No switching
  after a streamed token; unchanged disabled-path responses, headers,
  cache behavior and accounting in gateway integration tests.
- [ ] Compare with fixed order, first-model-only and scorer-only controls at
  identical limits. Require all [primary gates](../../research/protocol.md)
  to claim a win over the equal-check fixed comparator. Report stock
  separately; do not infer which component helped without the ablations.

## Tradeoff

Skipping an intermediate call can save time, but estimating gains from
already selected traffic is biased. Collect paired branches offline,
disclose unsupported states and prefer the fixed ladder when evidence is
sparse. A greedy controller can miss a useful sequence; do not describe it
as optimal.

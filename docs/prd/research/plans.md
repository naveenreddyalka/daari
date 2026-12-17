# R5 — Reuse a procedure, not a stale answer

**Offline pilot only · depends on [R0](index.md) · informed by [Agentic Plan Caching](../../research/literature.md).**

The [six-arm simulation](../../research/evidence.md#read-only-plan-experiment)
found no stale answers in six typed reuses, but the cost including cold
starts exceeded fresh planning. The pilot did not pass the cost gate.
Do not enable live reuse on the strength of these fixtures.

## Problem and scope

“List the failing tests” may have the same wording before and after a patch.
An old list is not evidence about the new tree. The procedure *obtain the
current test report, filter failures, return names* may still be useful.
Pilot read-only queries over controlled snapshots. No replay of writes,
messages, purchases, approvals, arbitrary commands or previously granted
authority. No change to general L0/L1 behavior outside the experiment.

## Requirements

1. Identify state-dependent requests **before** ordinary answer lookup in
   this arm. Bypass answer caches and stored tool output unless freshness
   of every relevant input can be established. If the task cannot be
   classified safely, replan without reuse. Never turn an invalid template
   into a fallback to the stale answer.
2. Admit only independently successful, authorized read-only trajectories.
   Extract an intent and typed slots, allowed read operations, input and
   output schemas, dependency declarations, preconditions, postconditions,
   tool versions, scope, policy revision and expiry. Store no prior answer,
   private literal, original arguments or raw transcript. Isolate tenant,
   project and actor; default to session-local storage. Respect bypass,
   zero retention and deletion.
3. Retrieve by canonical intent and schema within scope. Similarity can
   shortlist but cannot authorize a match. Compare keyword retrieval with
   typed intent matching. Bind current arguments deterministically first;
   optionally let a small local model propose slot values only. It cannot
   add steps, alter a tool or expand scope.
4. Revalidate intent, slot types, versions, permissions, dependency freshness
   and execution budget before each step. Reread mutable values from the
   current snapshot. A data change may allow the same procedure with fresh
   reads; a changed contract invalidates it. Unknown freshness, ambiguous
   intent, permission loss, expiry or invalid output stops reuse. Replan
   only when authorized and within the original budget.
5. Record eligibility, candidate count, veto reason, adaptations, fresh
   reads, final grade and total cost. Stop reuse and quarantine the template
   on an incorrect accepted result. Revoke by version or scope, with a
   global disable path that does not require purging ordinary answer caches.

## Acceptance

- [ ] Same intent, new report: reuse the procedure and return the new names.
  “List failed tests” versus “rerun failed tests” must not share authority.
  A tool schema change triggers a miss. A different tenant cannot retrieve
  a template even when every other field matches.
- [ ] Exercise missing dependencies, contradictory slots, revoked permission
  between reads, expired entries and a proposed new action. No prohibited
  writes, automatic authorizations, stale fallback or raw-value persistence.
- [ ] Compare all [plan experiment arms](../../research/protocol.md) with
  identical state transitions and permissions. Include empty-cache costs.
  Report stale accepts, useful coverage, final success, total cost and p95.
  Never grade by exact tool sequence alone.
- [ ] For a pilot require no observed stale accept on designated changed-state
  fixtures, no scope violation and lower total cost than fresh planning
  at the declared repeat rate. For a promotion decision, preselect one
  changed-state trial per independent task group. With zero stale accepts
  in `n` accepted independent trials the exact one-sided 95% binomial
  upper bound is `1 − 0.05^(1/n)`. Require it below 1% (at least 299
  accepted trials), and report coverage over **all** assigned groups.
  If independence or support is inadequate, remain offline. This bound
  concerns the sampled distribution only, not future safety.

## Tradeoff

A typed template gives up recall and incurs validation work. Prefer fresh
planning for infrequent tasks or mutable inputs without a trustworthy read.
If extraction costs `F` and validated replay saves `D` per use after all
checks, break-even requires at least `ceil(F / D)` successful reuses for
`D > 0`; include miss costs in the workload comparison. When `D <= 0`
there is no economic case for this plan.

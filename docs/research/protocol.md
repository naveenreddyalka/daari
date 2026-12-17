# Evaluation protocol: cost per verified task

**Proposed protocol v1 · no confirmatory runs yet.** Freeze an immutable
manifest and analysis plan before opening the test split. Thresholds below
are proposed decision criteria, not observed performance or product SLAs.

## Primary question

Can the bounded controller complete developer tasks at lower total execution
cost than a fixed ladder with identical access to checks, without a material
loss of task success or increase in tail latency?
The primary population is the mixed, non-streaming, **frontier-permitted**
workload below. Run a separate local-only experiment; a zero API invoice
cannot rank local policies. Never give a comparator permissions the treatment
lacks. All tasks are public or synthetic, with redistribution rights checked.

### Units and splits

- One episode is a goal, initial workspace snapshot, policy and budget.
  Count every step, including retries, discarded answers and verification.
  Score the final artifact once. No retries until a preferred tier appears.
- Primary mix: equal weight to deterministic developer transformations,
  function implementation and repository repair. Use schema/parse equivalence
  fixtures, a frozen subset of [EvalPlus](https://evalplus.github.io/) and
  eligible [SWE-bench](https://www.swebench.com/) tasks respectively.
  Publish the exact IDs, exclusions, licenses, environments and hashes.
  Exclude tasks needing network access during grading before sampling.
  Public benchmarks may be known to models; add newly authored, later-dated
  cases as a separate contamination sensitivity analysis.
- Group by repository or generator family, including paraphrases, forks,
  repeats and all state variants. Deduplicate before assigning whole groups
  to fit, calibration, policy selection and sealed test partitions
  (target 50/15/15/20 by group, stratified by task family). Never fit on
  test traces or populate its cache from training. Reserve later revisions
  and a changed model pool as separately reported shift sets.
- Pilot on development groups only. Estimate paired discordance, cost variance,
  clustering and completion rates. Simulate the complete decision rule using
  resampled groups to size the test for 80% power at the declared design
  alternative (equal success, 20% lower cost, unchanged p95). Publish the
  chosen group count, simulation and spending cap **before** testing. If
  eligible independent groups or funding fall short, report a pilot, not
  a conclusive comparison. No optional stopping for a favorable result.
- Require the larger of the simulated requirement and **30 independent test
  groups per family** as a planning floor, not a guarantee. SWE-bench alone
  cannot supply that many distinct repositories in a 20% split. Start with
  a descriptive pilot, then recruit additional licensed projects or narrow
  the target population in a new protocol **before** testing. Publish group
  counts and leave-one-group-out sensitivity. More prompts, repeated seeds
  or bootstrap draws do not replace independent projects.

### Common execution harness

Freeze the issue text, context retrieval and truncation rule, prompt template,
model IDs, decoding and tool schemas. For repository tasks give all policies
the same initial read-only context, at most six read-only exploration calls,
three generations including repairs and retries, and two public check runs.
Apply each proposed unified diff to a clean copy of the same base; an
unapplicable diff consumes the attempt. A repair sees its previous diff and
the same bounded public diagnostic format, never the hidden tests. Count all
model calls that produce tool actions. Freeze token, wall-time and monetary
caps per family before testing. Run uncapped stock only as a separately
labeled historical-policy reference, still within operator safety limits.

### Graders

For transformations compare parsed structure and required formatting; for
functions run hidden tests; for repairs require both newly passing target
tests and preserved previously passing tests. Lock the environment and
grader outside the workspace. Public checks guide routing but never supply
the final grade. Any flaky or invalid fixture must fail a pre-run stability
check to be excluded; record the reason for every excluded ID. After assignment,
timeouts, errors and abstentions count as non-successes. Report infrastructure
failures separately and include a sensitivity analysis without them.

To measure false passes and unnecessary escalation, freeze all choices
first, then independently grade **every discarded candidate** in a separate
blinded audit on fresh snapshots. Reuse the final grade for the chosen one.
These labels never enter the online record, training set or selection loop.
Report audit expense separately from serving cost. If the audit is incomplete,
publish its missing count and withhold those diagnostics. R1 and R2 training
use analogous grading on disjoint development tasks only.

Free-form answers are exploratory: two independent reviewers blind to
policy, randomized presentation order, explicit ties and unresolved cases,
third-reviewer adjudication, reported agreement. Do not mix preference
with executable success. Never use embedding agreement or a frontier model
alone as truth.

## Policies and controls

1. **Fixed models:** smallest eligible local, strongest validation-selected
   local and fixed frontier where permitted. Show actual calls and charges,
   not a rate card applied to another model's token counts.
2. **Primary comparator:** the initial heuristic and ordered local ladder from
   [b88b2ee0](evidence.md), wrapped in the common harness with identical
   fast paths and checks. Reject a failed mandatory check, otherwise use
   the existing binary gate. This is a controlled variant, not stock daari.
   Report stock separately with its config and actual limits disclosed.
3. **Components:** category centroid; pairwise one-shot selection; fixed-order
   cascade with trained answer scorer; model-only adaptive cascade; and a
   cheap exploratory-turn router. Follow the [source methods](literature.md)
   where possible. Equalize training access and tuning budgets.
4. **Proposed controller:** one locked operating point chosen on validation.
   Remove the scorer, selector, dynamic stopping, checks and non-model fast
   paths one at a time, reselecting only on validation. Keep plan reuse out
   of this primary test.

For the key mechanism comparison, cross **fixed vs adaptive** with
**checks available vs unavailable**. A fixed policy checks each candidate
when affordable, rejects explicit failures and otherwise follows the
ladder. Measure the difference in adaptive-minus-fixed effects between
the two conditions. Report separately by check cost and informativeness
bands defined from development data. This contrast is exploratory, not a
second primary win criterion.

Run the same task, model builds, decoding settings, context limits, allowed
tools, hardware class, deadline and total budget for every applicable policy.
Use paired seeds `17, 29, 43`, randomize policy order within each block,
reset state between policies and record provider nondeterminism. Count each
seed as a repeat, not a new independent task. Primary runs start with empty
answer caches. Report warm-repeat sequences, constrained hardware and a
different model pair separately. A static replay can screen policies on
recorded choices; use fresh paired episodes for claims about changed trajectories.

## Metrics and decision rule

Let `w` weight families equally, tasks equally within family and seeds equally
within task. Compute success `ΣwY / Σw` and cost per verified success
`K = ΣwC / ΣwY`. Include unsuccessful attempts in the numerator. If a
denominator is zero or a required cost is unknown, the comparison is
inconclusive. Record these quantities separately:

- **C:** metered provider charges plus local device-seconds at a frozen
  disclosed rate (including checks, adaptation and scoring). Use a dedicated
  device or account for shared occupancy without double counting. Report
  actual provider invoices, token-derived estimates, device time and
  optional measured energy separately. Never substitute estimates for
  missing invoices in a billed-cost claim. Show sensitivity at zero, half
  and twice the local rate. Report development, shadow and training costs
  separately and show amortized totals at 1k, 10k and 100k episodes.
- **Quality:** overall and per-family success, acceptance coverage, errors
  among accepted answers, abstentions, fallback and invalid actions. Report
  counts and denominators. For probability estimates report Brier score,
  reliability by ten fixed-width bins, and risk versus coverage.
- **Operations:** p50/p95 end-to-end wall time, number of calls and checks,
  tokens per attempt, device time, bytes and requests leaving the device
  by destination class, including telemetry and shadows. Monitor attempted
  and completed forbidden dispatches independently of router logs.
  The weighted p95 is the smallest elapsed time at which cumulative
  normalized episode weight reaches 0.95. Include timed-out episodes at
  their elapsed time and show timeout rate alongside it.

Bootstrap **paired groups**, preserving all seed, task and policy records
within a group, stratified by family, 10,000 replicates, seed `20261216`.
Recompute weighted metrics in each replicate. Publish two-sided 95% percentile
intervals and counts. Do not discard replicates with zero successes to
obtain a finite favorable bound. Treat an unbounded required interval as
inconclusive. For the single locked primary contrast, require **all**:

- Lower bound of proposed minus baseline success ≥ −2 percentage points.
- Upper bound of `K_proposed / K_baseline` ≤ 0.90.
- Upper bound of proposed/baseline p95 latency ≤ 1.10.
- No observed forbidden dispatch, scope violation or prohibited write.
  One is a release veto, regardless of statistical results. Zero observed
  violations does not prove zero risk.

These margins express a proposed product tradeoff: at least 10% lower
execution cost for at most two points of success loss and 10% tail slowdown.
Confirm with operators before freezing. Also publish the zero-loss comparison,
the full cost/success curve and all negative results. Secondary analyses
are descriptive unless separately registered with a multiplicity plan.

## Independent plan experiment

Construct paired, isolated worlds per read-only goal: identical state,
changed facts with identical wording, paraphrase with same intent, similar
wording with changed intent, changed permissions, and changed tool schema.
Warm each policy only on its own earlier legitimate episodes. Compare fresh
planning, exact-only, current agent-prefix reuse, naive semantic answer
reuse **in simulation only**, keyword/template adaptation and validated
plans. No cached actions touch a real service.

Grade the final result against current state, plus an independent permitted
effects log. Count stale or wrong accepted reuses / all accepted reuses,
accepted reuses / eligible requests, and incorrect outcomes / all episodes.
Report unknowns, safe misses, replans, cold-fill and validation cost and
break-even repeat count. A cache that never hits cannot claim perfect
precision. Include alternative valid tool orders and permission revocation
between lookup and execution.

## Artifact and publication checklist

Before a results claim, archive the following with a stable version:

- [ ] Protocol hash and timestamp, frozen task and split IDs, licenses,
  grader images, model digests, price date, hardware, seeds and environment lock.
- [ ] Runner and analysis commands tested from a clean checkout; checksums
  for inputs, redacted [episode records](../prd/research/index.md), and outputs.
- [ ] Report by policy and stratum: assigned, completed, verified, abstained,
  timed out, missing cost, cost components, p95, egress, violations, intervals
  and paired differences. Preserve failures; explain protocol deviations.
- [ ] Independently regenerate every headline from released artifacts.
  Keep nonredistributable data out of the public benchmark. Include a
  synthetic fixture for any optional private extension.
- [ ] Record human review of attribution, data rights, funding, conflicts,
  limitations and disclosures required by the target venue. Remove identifiers
  for blind review where required. Do not present this design as results.

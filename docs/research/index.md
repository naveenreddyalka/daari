# Research: when is a model call worth it?

If a developer asks for the failing test names again **after the code changes**,
the old answer can be wrong even when the wording is identical. The procedure
for finding the answer may still be useful. When should a router reuse that
procedure, run a tool, try a local model, or pay for another attempt?

**[Read the technical report](paper.md)** · [Reproduce the observations](evidence.md) ·
[Inspect the study design](protocol.md) · [Read the sources](literature.md)

## What we know

**[Refit the model selectors offline](evidence.md#json-schema-development-cohort).**
On three validation blocks from the JSON Schema Test Suite, both fitted
rules always chose 8B (83/141 correct). A post-hoc check that always
answered “valid” got 86 right. The [paper](paper.md#54-selection-on-external-schema-examples)
explains why this is a negative result and why one suite is not enough.

**[Replay the paired pilot](evidence.md#paired-local-pilot).** On eight
integer-list tasks with three seeds each, a checked 3B-first ladder
matched 8B alone on verified success (11/24) but used 41 calls instead of
24. In a post-hoc replay, checking 8B alone also retained the ladder's
13 abstentions. These are development observations, not a deployment
recommendation.

**[Run the separate plan experiment](evidence.md#read-only-plan-experiment).**
`python -m daari.eval.plan_pilot` compares six simulated policies. Reusing
a typed procedure avoided stale answers on these fixtures, but cost more
than planning afresh with one follow-up per cold start.

The existing router combines answer caches, rules, tools and models.
Its ordinary local answer check returns only zero or one. A threshold change
from 0.5 to 0.9 therefore cannot change that check's decision. The
[two-answer probe](evidence.md) shows why this matters.

The [live benchmark](../developer/resources/benchmarks.md) measures tier
selection and timing. It does **not** say how many developer tasks were
solved. No comparison here establishes that daari beats a published router.

## Try the accounting example

From a current checkout with daari installed, run
`python -m daari.eval.research_fixture`. This replays the
[R0 worked example](../prd/research/index.md) offline. A check rejects a
lexicographic sort, the retry sorts numerically, and a second task simulates
a timeout. The independent grader sees the selected answer only after both
decisions are frozen. No models, gateway, user data or network are involved.

The JSON report contains a `daari.offline.v1` ledger and a summary. The
estimated charges are **invented for this example**, in integer millionths
of a dollar. The failed candidate, check and retry cost $0.010 together.
Counting the timeout adds $0.004, so `usd_per_success` is `"0.014"` for
one success in two assignments. Missing prices or no successes make that
field `null`. Episode IDs change on replay; decisions and grades do not.

This first fixture covers serial, equally weighted development tasks only.
It does not measure provider bills, run a router or implement the full
study. To test reconciliation, including malformed and incomplete records,
run `python -m pytest -q tests/unit/test_research_ledger.py` with dev dependencies.

To see why a passing public check is not a final grade, run
`python -m daari.eval.code_fixture`. The [R4 replay](../prd/research/code.md#replay-the-decision-rule)
uses synthetic observations only and never executes candidate code.

## What we propose

Measure the cost of **completed, independently checked tasks**, including
discarded attempts. Compare an adaptive router with a fixed ladder that
can use the same checks. Report the unmodified router separately. Add
components only when their individual benefit survives a held-out test.

- [Evidence and rollout requirements](../prd/research/index.md) — the common contract.
- [Score an answer](../prd/research/scoring.md) and [choose a first model](../prd/research/selection.md) — different questions, different labels.
- [Choose the next action](../prd/research/cascade.md) — including stopping without a satisfactory answer.
- [Check code](../prd/research/code.md) and [reuse read-only plans](../prd/research/plans.md) — independent, optional extensions.

The offline decision helpers and development pilots are not gateway
configuration options. The report is a working
systems manuscript, not a peer-reviewed result. The protocol is a proposal,
not a registered study. To cite software, use the repository's
[citation metadata](https://github.com/naveenreddyalka/daari/blob/main/CITATION.cff)
and record the commit you evaluated.

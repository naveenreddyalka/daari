# Research: when is a model call worth it?

If a developer asks for the failing test names again **after the code changes**,
the old answer can be wrong even when the wording is identical. The procedure
for finding the answer may still be useful. When should a router reuse that
procedure, run a tool, try a local model, or pay for another attempt?

**[Read the technical report](paper.md)** · [Reproduce the observations](evidence.md) ·
[Inspect the study design](protocol.md) · [Read the sources](literature.md)

## What we know

The existing router combines answer caches, rules, tools and models.
Its ordinary local answer check returns only zero or one. A threshold change
from 0.5 to 0.9 therefore cannot change that check's decision. The
[two-answer probe](evidence.md) shows why this matters.

The [live benchmark](../developer/resources/benchmarks.md) measures tier
selection and timing. It does **not** say how many developer tasks were
solved. No comparison here establishes that daari beats a published router.

## What we propose

Measure the cost of **completed, independently checked tasks**, including
discarded attempts. Compare an adaptive router with a fixed ladder that
can use the same checks. Report the unmodified router separately. Add
components only when their individual benefit survives a held-out test.

- [Evidence and rollout requirements](../prd/research/index.md) — the common contract.
- [Score an answer](../prd/research/scoring.md) and [choose a first model](../prd/research/selection.md) — different questions, different labels.
- [Choose the next action](../prd/research/cascade.md) — including stopping without a satisfactory answer.
- [Check code](../prd/research/code.md) and [reuse read-only plans](../prd/research/plans.md) — independent, optional extensions.

These are proposals, not configuration instructions. The report is a working
systems manuscript, not a peer-reviewed result. The protocol is a proposal,
not a registered study. To cite software, use the repository's
[citation metadata](https://github.com/naveenreddyalka/daari/blob/main/CITATION.cff)
and record the commit you evaluated.

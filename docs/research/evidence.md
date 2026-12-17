# Evidence and reproduction record

**Scope:** static analysis, a constructed counterexample, regression tests
and a re-reading of archived product benchmarks. No new live inference or
paid comparison. The commands below reproduce diagnostics, not the proposed
[study](protocol.md).

## Reproduce the local checks

Use a fresh clone and Python 3.12. Installation requires package access;
the checks do not need a provider account, user traces or a running model.

```bash
git clone https://github.com/naveenreddyalka/daari.git daari-baseline
cd daari-baseline
git switch --detach b88b2ee0b7c309db51dba3915ea75c690d2843d6
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pytest -q -s tests/unit/test_confidence.py \
  tests/unit/test_l1_verification_corpus.py tests/integration/test_agent_prefix_l1.py \
  tests/unit/test_learned_router.py tests/unit/test_routing_tuner.py
```

Observed 16 December 2026 on macOS, Python 3.12.12, existing development
environment: **36 tests passed**. The revision pins source, not all transitive
packages. Record `python -m pip freeze` and hardware for replications.
Pass counts are software checks, not model wins.

```python
from daari.router.confidence import score_l3_confidence

for answer in ("4", "The sum of two and two is five."):
    score = score_l3_confidence(answer)
    print(answer, score, [score >= t for t in (0.5, 0.7, 0.9)])
```

Observed: `4` scores `0.0` and fails all three comparisons. The false
sentence scores `1.0` and passes all three. The function takes only the
answer; “What is two plus two?” supplies the interpretation, not an input
to the scorer. Inspect [the scorer](https://github.com/naveenreddyalka/daari/blob/b88b2ee0/daari/router/confidence.py),
[tuner bounds](https://github.com/naveenreddyalka/daari/blob/b88b2ee0/daari/learning/tuner.py)
and [the gate in `_maybe_escalate`](https://github.com/naveenreddyalka/daari/blob/b88b2ee0/daari/router/router.py#L6483-L6555).
The tuner test using a substituted fractional score tests wiring, not that
the production scorer can emit that value.

## Cache and router checks

- [`LexicalVerifier`](https://github.com/naveenreddyalka/daari/blob/b88b2ee0/daari/cache/verify.py)
  receives an already selected pair. On the
  [fixture set](https://github.com/naveenreddyalka/daari/blob/b88b2ee0/evals/cache/verification.jsonl)
  it accepted 12/12 paraphrases and 6/6 synonym substitutions and rejected
  18/18 near misses. These are small, curated regression cases used in
  development. No retrieval, model generation or live false-hit rate was tested.
- [Agent-prefix tests](https://github.com/naveenreddyalka/daari/blob/b88b2ee0/tests/integration/test_agent_prefix_l1.py)
  distinguish identical history (L0), changed call ID with unchanged result
  (prefix L1 in the fixture), and changed tool output (miss).
  [The key](https://github.com/naveenreddyalka/daari/blob/b88b2ee0/daari/cache/semantic.py)
  cannot attest to unseen external changes.
- [The learned router](https://github.com/naveenreddyalka/daari/blob/b88b2ee0/daari/learning/router_model.py)
  trains on categories. [Shadow checks](https://github.com/naveenreddyalka/daari/blob/b88b2ee0/daari/router/router.py#L2049-L2219)
  compare embeddings with a cosine cutoff of 0.80. Two wrong answers can
  agree and two valid answers can disagree. A missing replay is not a win.

## Historical observations, not new runs

**Tier matching.** The [27 August report](https://github.com/naveenreddyalka/daari/blob/b88b2ee0/docs/developer/resources/benchmarks.md)
records run revision `5345641`, M4 Pro, 48 GB, Ollama 0.18.2. Of 20 rows,
GP-08 was excluded; GP-10, GP-12 and GP-19 missed the expected tier.
That leaves 16/19 matches. The L1 path retained 11/18 positives and rejected
18/18 near misses. The reported $0.0344 is reference pricing, not a paid
counterfactual. Retrying until a tier matches is not solving a coding task.

**Latency.** The [21 August comparison](https://github.com/naveenreddyalka/daari/blob/b88b2ee0/docs/developer/resources/benchmark-vs-litellm.md)
records run revision `5740d3b` with LiteLLM 1.97.0's SDK adapter and the same
local Ollama backend. Divide LiteLLM milliseconds by daari milliseconds
**within** each comparable row, then take the median. GP-08 is excluded.
For GP-03, 05, 06, 07 and 19 the middle ratio is `2023 / 76 ≈ 26.62`;
over all 19 it is `838 / 857 ≈ 0.98`. Only nine of 19 ratios exceed one.
The following reanalysis uses the displayed, rounded timings in the pinned
checkout, not raw sample distributions:

```python
from pathlib import Path
from statistics import median

rows = Path("docs/developer/resources/benchmark-vs-litellm.md").read_text().splitlines()
ratios = {}
for row in rows:
    if row.startswith("| GP-"):
        key, adapter, router, tier, _ = map(str.strip, row.strip("|").split("|"))
        if tier != "excluded":
            ratios[key] = int(adapter) / int(router)
fast = ["GP-03", "GP-05", "GP-06", "GP-07", "GP-19"]
print(len(ratios), sum(r > 1 for r in ratios.values()))
print(median(ratios.values()), median(ratios[k] for k in fast))
```

The [live guide](../developer/guides/observability/live-benchmark.md) describes
a different operation: collecting a fresh benchmark and rewriting its report.
Run it only in a disposable checkout. Neither historical study establishes
task-level superiority, a representative workload mix or zero network traffic.

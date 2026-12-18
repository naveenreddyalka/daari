# Evidence and reproduction record

**Scope:** a local development pilot, a read-only simulation, regression diagnostics and historical
benchmarks. No paid comparison or confirmatory [study](protocol.md).

## Paired local pilot

From the repository root with Python 3.12 and `pip install -e '.[dev]'`,
recompute the [paper's pilot](paper.md#51-local-development-pilot-was-the-second-call-worth-it)
without Docker, inference or network access:

```bash
python -m daari.eval.local_pilot --replay evals/routing/paired-lists-v1.json
python -m daari.eval.local_pilot --replay evals/routing/paired-lists-v2.json
python -m pytest -q tests/unit/test_local_pilot.py
```

The [first run](https://github.com/naveenreddyalka/daari/blob/main/evals/routing/paired-lists-v1.json)
is accepted only with its original canonical digest. The
[repeat](https://github.com/naveenreddyalka/daari/blob/main/evals/routing/paired-lists-v2.json)
also binds each grade to the task, seed, model revision, candidate, audit
cases and environment. File SHA-256 values, respectively:

- `34cf2470d6db91c7ed05425f369ed84bcca681aede6b19e89fb625ef0f41e501`
- `3f5467dfb5d9c4318c8aecc58e25e701fe609661eb117c11b8f5c7453dc65270`

**What the rows mean.** Each run contains eight hand-authored list
transformations × three seeds × two local model revisions. `order` records
the seeded generation order. Observations and grades are indexed by
model (0 = 3B, 1 = 8B), not execution order. A `null` choice is an
abstention. All 48 calls per run produced a response. Of the 48 candidates,
14 were invalid for the restricted evaluator, nine left the target unfixed,
seven broke a preservation case and 18 passed the public checks. The 18
also passed the independent cases here. The tiny fixture set cannot
establish a reliable false-pass rate.

`small` and `large` always submit that model's output. `binary` tries
3B then 8B and stops at the first extracted expression meeting the
existing 0.7 threshold. `checks_only` instead requires the public target
and preservation cases to pass. `checked` requires both conditions.
`adaptive` is a **fallback control**: no development pairs or calibrated
scores are supplied. `posthoc_large_with_checks` was computed after the
two runs and is not a preregistered policy. These are selectors over the
same frozen outputs. They do not call the production gateway.

`checks` counts logical acceptance checks, including the binary gate;
`public_checks` counts public validations, each with two executions for
well-formed candidates. `check_us` includes validation, startup and
execution, not just computation. `replayed_us` sums observed wall times
for the selected path. `p95_us` uses the 23rd ordered duration out of 24.
These are replay estimates, not measured deployment latency. Model
residency, generation order and startup time can change them. For example,
the checks-only ladder took an estimated 38.83 s in aggregate in run one
and 29.52 s in run two. Baseline setup (3.75 s and 3.61 s) and independent
grading (8.33 s and 8.41 s) are reported separately. Local cost is unknown;
neither token counts nor these timings are dollar savings.

### Collect another development run

This is opt-in. The original environment was an Apple M4 Pro with 48 GiB,
macOS 26.6.2, Ollama 0.34.4, `llama3.2:3b` and `llama3.1:8b` (both Q4_K_M),
Docker 29.9.2, Linux arm64 with cgroup v2. The manifest pins both local
model digests, task and prompt digests, decoding settings and the Python
image. Preinstall these versions; the runner does not pull them.

```bash
python -m daari.eval.local_pilot --run-local new-run.json
python -m daari.eval.local_pilot --replay new-run.json
```

The [collector](https://github.com/naveenreddyalka/daari/blob/main/daari/eval/local_pilot.py)
calls only loopback Ollama with fixed [development tasks](https://github.com/naveenreddyalka/daari/blob/main/daari/eval/pilot_tasks.py).
Target and preservation cases are checked twice against the unchanged
identity function first. The candidate must be a constrained integer-list
expression. A fresh, non-root Docker container runs each allowed check
with no network or host mounts, a read-only root, 64 MiB memory, half
a CPU, 16 processes and a six-second Docker run timeout. The expression
is never evaluated by host Python. This is not a general-purpose code runner.
All choices freeze before the three independent cases are used, even for
discarded candidates. The export contains no raw expressions or prompts.
Replay can verify assignments and recompute decisions, **not regenerate
grades from redacted source**. Fresh generation need not be bit identical.

## Read-only plan experiment

Run `python -m daari.eval.plan_pilot` and
`python -m pytest -q tests/unit/test_plan_pilot.py`. This independent
[simulation](https://github.com/naveenreddyalka/daari/blob/main/daari/eval/plan_pilot.py)
has no network, live tools, model inference or production cache access.
Each arm starts with one independently graded cold request per scenario
and gets one follow-up. Changed facts may or may not be reflected in a
previously observed report revision. Typed reuse checks scope, schema,
policy, expiry and the requested status. It reads the current names and
outcomes. No prior answer is stored in that arm.

Of 15 follow-ups, 11 are answerable. Every policy returned no answer for
the other four. The six results below give verified answers, **wrong
answers among accepted reuses**, and total simulated cost including cold
starts. They are deliberately simple controls, not measurements of actual
daari L0/L1 or an embedding model.

- Fresh planning: 11 verified, no reuse (error rate undefined), 161 units.
- Exact wording: 8 verified, 3 wrong out of 4 hits, 181 units.
- Prefix proxy (intent and observed revision): 8 verified, 3/5 wrong, 174 units.
- Broad semantic proxy (all test-list questions): 6 verified, 5/7 wrong, 160 units.
- Keyword template: 11 verified, 0/4 wrong, 190 units.
- Typed template: 11 verified, 0/6 wrong, 180 units.

Planning costs four units, each column read one, and lookup/validation
and insertion one each. All are assumptions, not dollars or measured
compute time. A cold typed plan costs eight versus six for fresh planning.
A successful repeat costs three versus six, so one hit pays back the
two-unit initial premium **if there are no misses**. In the tested mix,
15 cold starts cost 120 versus 90; follow-ups cost 60 versus 71. That
leaves the typed plan 19 units behind. No prohibited effects were observed.
`p95_ns` measures local simulator work on the follow-up only. With 15
observations it is the maximum and varies across runs. It is not service
latency. The fixtures are correlated; do not apply a binomial bound.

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

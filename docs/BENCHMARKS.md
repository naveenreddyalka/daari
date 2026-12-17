# Benchmarks

Historical timing notes. For the [technical report](research/paper.md), see
[reproducible evidence](research/evidence.md) and the [proposed study](research/protocol.md).

> Measured 2026-07-23 on an Apple Silicon MacBook (M-series), daari v1.2.x, Ollama `llama3.2:3b` as L3.
> Reproduce: `./scripts/bench.sh` against a running daemon (median of 3 runs shown).

## Tier latency (wall clock, localhost)

| Tier | What it does | p50 latency | vs L3 local model |
|------|--------------|------------:|------------------:|
| L0/L1 repeat hit | exact/semantic cache, identical prompt | **~30 ms** | 26× faster |
| L1 semantic hit | paraphrased prompt, embedding match | **~86 ms** | 9× faster |
| L2 rules | deterministic transform (JSON/YAML) | **~30 ms** | 26× faster |
| Lt tool | CLI execution (`git status`) without a model | **~80 ms** | 10× faster |
| L3 local model | `llama3.2:3b` full generation | **~790 ms** | baseline |

These local rows incurred no frontier token charge. They do consume device
resources. The run did not time a matched frontier baseline or grade task outcomes.

## What that means in money

Cost model used by daari's savings ledger (`daari report`): each request served locally is
priced against what the same tokens would have cost on a frontier model (input + output at
published per-million-token rates, GPT-4o-class default). Illustrative math at 2026 list
prices (~$2.50/M input, ~$10/M output):

| Monthly volume | Typical mix* | Frontier-only cost | With daari | Saved |
|---------------:|--------------|-------------------:|-----------:|------:|
| 10k requests | 35% cache/rules/tools, 55% local, 10% frontier | ~$95 | ~$10 | **~90%** |
| 100k requests | same mix | ~$950 | ~$95 | **~90%** |

*Illustrative workload mix. `daari report` estimates avoided spend from usage;
it does not measure what a different model would have generated or billed.

## Cache trust

Semantic-cache hits are only savings if they're *correct*. daari shadow-samples a fraction
of L1 hits and compares them with fresh answers. Its **false-hit rate** is a
disagreement signal, not independently graded correctness. Check labeled
examples before tuning `cache.l1.similarity_threshold`.

## Decisions and System One

Typed judgments are timed by [`scripts/bench_vs_litellm.py`](https://github.com/naveenreddyalka/daari/blob/main/scripts/bench_vs_litellm.py)
(same Ollama on both sides; LiteLLM rows skip when that build has no route):

| ID | What it measures | How to run |
|----|------------------|------------|
| DEC-01 | One `/v1/decisions` choice question (cold call) | `python scripts/bench_vs_litellm.py --spawn` |
| SYS-01 | One `/v1/systemone` label question | same command |
| DEC-02 | Identical `/v1/decisions` body issued twice; reports daari **cold** vs **warm** latency (L0 cache hit on the repeat) | same command |

Results land in [benchmark vs LiteLLM](developer/resources/benchmark-vs-litellm.md).

## Notes

- L3 latency scales with output length; the bench uses short prompts. Longer generations
  favor caches even more.
- The L0 row in `bench.sh` may report `L1` when the semantic cache answers first for the
  repeated prompt — both are ~30 ms cache paths.
- Latency-aware routing (`routing.latency_budget_ms`) steps down to smaller models when a
  profiled model would blow the budget — see `daari profile`.

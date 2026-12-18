# Learning loop

**Outcome:** Understand the opt-in path from outcomes to better local routing (and optional fine-tunes).

## Flow

1. **Capture** — implicit outcomes + optional accept/reject feedback
2. **Tune** — per-category confidence thresholds (`daari learn recommend`)
3. **Examples** — opt-in capture for datasets
4. **Fine-tune** — MLX LoRA (`daari learn finetune`) → `daari learn deploy`
5. **Collective** — anonymized stats export only (`daari learn export-stats`); never prompts
6. **Propose defaults** — `daari learn propose-defaults` writes YAML proposals (never auto-promotes)

## What the feedback means

The optional learned router predicts a prompt category from local examples.
It does not compare two models' probabilities of solving the task. The
threshold tuner can change the configured decision threshold, but a binary
score passes or fails identically throughout its 0.5–0.9 range.
[Reproduce the distinction](../../research/evidence.md) or read the
[proposed learning requirements](../../prd/research/index.md).

## Principles

- On-device by default
- Review-gated promotion
- Metadata-only for any shared export

## Next

→ [Config overview](../guides/configuration/overview.md) · PRD deep-dive (internal): `docs/prd/learning.md`

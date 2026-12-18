# R1 — Should we accept this answer?

**Proposed · depends on [R0](index.md) · informed by [FrugalGPT](../../research/literature.md).**

## Problem and scope

A short correct answer can fail the length check while a long confident
mistake passes. The [current gate](../../research/evidence.md) cannot exploit
small threshold changes. A developer needs the router to distinguish a
verified result, a plausible result and insufficient evidence. Start with
completed, non-streaming local text answers. No judging incomplete streams,
executing generated text, changing a mandated refusal or sending answers
to a remote judge.

## Requirements

1. Run the task's authorized deterministic validator first. A decisive
   failure cannot be overruled by a score. A structural pass (valid JSON,
   successful compile) proves only structure unless that is the entire
   task. Record the exact evidence type.
2. For remaining cases fit a small local predictor of independently graded
   success from the task, candidate and available signals. Start with a
   simple classifier over length, refusal, format, category and missingness
   indicators. Compare a richer query/answer encoder only if justified.
   Do not treat non-escalation, user silence or cosine agreement as success.
3. Fit on development labels, calibrate on disjoint groups, and select a
   threshold on validation. Persist model, feature, calibration and task
   versions. Return probability, evidence source, support and reason, or
   `unknown`. Treat out-of-scope tasks, stale versions, missing required
   features and inference timeout as unknown, never as zero or one.
4. Observe recommendations first. In an enabled policy, qualify an answer
   at or above the frozen threshold only after required checks. Return control
   to [R3](cascade.md) with time and cost debited. Keep the existing
   threshold and feedback metrics separate from calibrated probabilities.

## Acceptance

- [ ] On a fixture with a real fractional prediction in `[0.65, 0.70)`,
  thresholds 0.65 and 0.70 produce different decisions without replacing the scorer
  with a test double. Preserve the binary gate as a negative control.
- [ ] A trusted arithmetic check accepts `4` and rejects the longer wrong
  answer in the [probe](../../research/evidence.md). Valid syntax with an
  incorrect result, missing log probabilities and evaluator errors are
  distinct outcomes. A refusal required by policy never triggers escalation.
- [ ] On held-out groups report calibration, coverage, false acceptance,
  latency and scoring cost versus the legacy rule, a constant-rate predictor
  and checks alone. Rank by score, breaking ties by seeded task ID without
  looking at labels. Compare top fractions at the legacy gate's coverage;
  insufficient scored candidates makes the comparison inconclusive.
  Require paired 95% upper bounds below zero for Brier difference versus
  the training prevalence predictor and at most zero for accepted-error
  difference versus the legacy rule. Use the protocol's grouped resampling.
- [ ] A model upgrade invalidates its calibration. Missing support or drift
  disables the learned decision for that stratum. Pilot defaults: require
  200 graded calibration examples per model and task family; suspend on a
  Brier increase above 0.05 versus calibration in the latest 200 independent
  audited development examples. Do not adapt during the sealed test.

## Tradeoff

A local encoder can recognize mistakes beyond formatting, but doubles work
on short answers and can share a generator's biases. Prefer a deterministic
check if it performs as well. Report losses on unseen projects rather than
averaging them into familiar ones.

# Prior work and design choices

Targeted review, 16 December 2026. We followed five starting papers and
looked for adjacent work on device constraints, partial trajectories and
feedback. This is not a systematic survey. Results from different tasks,
model pools, prices and grading methods are not interchangeable.

## Five starting points

1. **Chen, Zaharia & Zou. [FrugalGPT](https://arxiv.org/abs/2305.05176)**
   (2023 preprint; [TMLR version](https://lingjiaochen.com/papers/2024_FrugalGPT_TMLR.pdf)).
   Score a query and a generated answer, then stop or pay for another
   model. The trained scorer and the stopping threshold are distinct.
   [R1](../prd/research/scoring.md) evaluates both against cheap deterministic
   checks. Count training calls and score inference, not just the final answer.
2. **Ong et al. [RouteLLM](https://arxiv.org/abs/2406.18665)**
   (2024 preprint, ICLR 2025). Learn a strong-versus-weak preference from
   comparisons before generating. [R2](../prd/research/selection.md)
   separates pairwise preference from absolute correctness. Two bad models
   can still have a clear winner. Evaluate on a new model pair as well as a
   new task family.
3. **Dekoninck, Baader & Vechev. [A Unified Approach to Routing and Cascading for LLMs](https://proceedings.mlr.press/v267/dekoninck25a.html)**
   (ICML 2025). Quality and cost estimates allow a policy to choose another
   model or stop without a fixed ordering. [R3](../prd/research/cascade.md)
   adds checks and constrained execution to the candidate set. The paper's
   optimality results do not transfer automatically to our estimates or horizon.
4. **Chen et al. [Model Cascading for Code](https://arxiv.org/abs/2405.15842)**
   ([2024 version](https://arxiv.org/abs/2405.15842v1), revised 2025).
   Candidates and self-generated tests are evaluated together. Varying how
   many candidates and tests to generate changes cost. [R4](../prd/research/code.md)
   compares this with trusted repository checks. Neither may see the final
   held-out tests.
5. **Zhang et al. [Agentic Plan Caching](https://proceedings.neurips.cc/paper_files/paper/2025/hash/9549f7d06700f0966d5f938f1d11022a-Abstract-Conference.html)**
   (NeurIPS 2025; [method](https://arxiv.org/abs/2506.14852)). Extract a
   template from successful trajectories, retrieve by intent keyword and
   adapt to a new context. Query-level semantic reuse produced false hits
   on their tasks. [R5](../prd/research/plans.md) tests that distinction on
   changed repository state. This is not a universal false-hit percentage
   and does not establish that every semantic cache fails.

## Overlap that narrows the claim

- **Xue et al. [CR²](https://arxiv.org/abs/2605.12001)** (2026 preprint)
  studies cost-aware device/edge routing and calibrated risk control.
  Local execution, a deferral threshold and deployment cost are not new by
  themselves. Our empirical acceptance rates are not conformal guarantees.
- **Son et al. [SWE-Router](https://arxiv.org/abs/2607.00053)** (2026 preprint)
  routes after observing early coding turns. Compare with a fixed exploration
  period so additional information is not mistaken for a better selector.
- **Zhou et al. [Agent-as-a-Router](https://arxiv.org/abs/2606.22902)**
  (2026 preprint) uses a verifier and accumulated execution experience.
  Feedback-driven coding selection is already prior work. Freeze learning
  for the primary test, then measure online adaptation separately.

## Measurement choices

- Liu et al., [EvalPlus](https://arxiv.org/abs/2305.01210), show why
  passing a small set of code tests can overstate correctness. Jimenez
  et al., [SWE-bench](https://arxiv.org/abs/2310.06770), evaluate repairs
  in real repositories. Function tests and repository repairs are separate
  strata; passing one is not evidence of performance on the other.
- Guo et al., [On Calibration of Modern Neural Networks](https://proceedings.mlr.press/v70/guo17a.html),
  motivate fitting calibration separately from the predictive model.
  A confidence score is not a probability merely because it lies in `[0, 1]`.
- Cameron & Miller, [A Practitioner's Guide to Cluster-Robust Inference](https://doi.org/10.3368/jhr.50.2.317),
  discuss dependence and few-cluster limits. The planning floor in our
  [protocol](protocol.md) is a design choice, not a theorem from that paper.

## What would distinguish this study?

Give a fixed ladder and an adaptive router the **same** checks, tools,
model versions and permissions. Vary what evidence is available and what it
costs to obtain. Measure completed work per budget, including when no model
is called and when all permitted attempts fail. If the benefit disappears
with equal access to checks, report a tool effect, not a routing advance.

Before submission, repeat the search, record retrieved versions and compare
against available author implementations. Name any substitute a *baseline
inspired by* the paper and list every material deviation. A literature
review establishes relevant comparisons, not priority.

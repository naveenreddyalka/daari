# When is another model call worth it? Evidence and stopping decisions in daari

**daari project · Technical report, working draft · 18 December 2026**

System snapshot: [b88b2ee0](https://github.com/naveenreddyalka/daari/tree/b88b2ee0b7c309db51dba3915ea75c690d2843d6).
Sections 2–3 describe that snapshot. Section 4 describes the proposed method.
Section 5 separates development experiments from the proposed full study.

## Abstract

A developer request can often be answered by looking up a result, applying
a deterministic transformation or running a tool. Other requests require
generation, and deciding when to stop can be as consequential as choosing
the first model. We examine these decisions in daari, a local-first execution
router. We find a mismatch between the range of its confidence tuner and the
information in its answer score: no threshold in the tuner's range changes
the binary acceptance decision. A second audit shows why fast-path timings
and tier matches cannot establish task quality. We propose to compare the
cost of independently verified task completion under identical execution
permissions. We describe a bounded policy that can select a model, check an
answer or decline further work, and a separate experiment on reusing a
procedure when its previous answer is stale. In a small local pilot, a
two-model ladder with executable checks solved 11 of 24 task-seed cases
using 41 model calls in replay. The larger model alone solved the same
11 with 24 calls. Adding a binary gate to the checked ladder rejected
one correct expression. In a separate experiment on an external JSON
Schema suite, two first-model rules fitted on 389 examples selected the
larger model on all 141 validation examples. Neither experiment establishes
lower cost or better routing in deployment.

## 1. Motivation and prior work

Consider two requests: “format this JSON” and “fix the parser that produced
this JSON.” A formatter can finish the first task, but a well-formatted patch
is weak evidence for the second. A useful router must identify **what would
count as success** before deciding which computation to buy.

[FrugalGPT and RouteLLM](literature.md) make complementary decisions:
whether to accept a generation and which model to try before generating.
Cascade routing already combines both. Code self-testing, adaptive coding
routers and agentic plan caching already use feedback or reuse prior work.
Consequently, combining routing and caching, introducing a local model, or
adding a constraint is not in itself a novelty claim.

Our primary question is narrower: **with the same tools, checks and
permissions, can adaptive execution reduce cost per verified success
relative to a fixed ladder without materially reducing success or increasing
tail latency?** We separately explore how the answer changes when checks
are unavailable. A negative result would favor simple rules over maintaining
a learned policy.

## 2. System under study

The gateway translates a request into an internal representation. On eligible
requests the router can reuse exact responses (L0), check a semantic
candidate (L1), reuse command context (CCS), apply rules (L2), or dispatch a
policy-approved native tool (Lt). Local inference has three tiers (L3–L5);
an organization pool and frontier providers (L6) are optional. A tier label
is not proof that no data left the device: endpoints, shared stores and
background work also matter.

The ordinary non-streaming generation path chooses an initial tier using
request and runtime information. On low confidence it can try higher local
tiers in order before other eligible backends. This is not a description of
all streaming, failover or virtual-model behavior. The optional learned
router assigns a prompt category from embedding centroids. It does not
predict which of two models would give a better answer.

Tool-bearing requests bypass ordinary semantic answer lookup. In the
non-streaming router, a separate L1 lookup compares the stable prefix within
a namespace that includes a hash of trailing tool results. A changed result
can invalidate that hit. A file changing **without** a new observation is a
different problem: identity of the supplied history does not establish
freshness of external state. Neither cache is a reusable plan.

## 3. Diagnostic observations

### 3.1 A tunable threshold with an invariant decision

For the local confidence check let `s(y)` be one if the trimmed answer is
longer than ten characters and contains none of the hard-coded refusal
phrases, and zero otherwise. The gate is `accept = (s(y) >= t)`.
For **every** `0 < t <= 1`, zero fails and one passes. Thus the accepted set
is identical throughout the tuner's `[0.5, 0.9]` interval, including the
default 0.7. At exactly zero both scores pass. This statement concerns the
gate alone, not the entire routing pipeline.

For “What is two plus two?”, the literal `4` fails while `The sum of two and
two is five.` passes. These were deliberately constructed strings, not model
outputs sampled from a population. The counterexample demonstrates a failure
of the proxy, not the frequency of errors. A learned scorer should have to
beat a task-specific deterministic check as well as this weak baseline.

### 3.2 Three measurements with different denominators

The lexical verifier alone retained 12/12 paraphrases and 6/6 synonym pairs,
and rejected 18/18 near misses on its regression fixtures. In a separate
historical live run, the full cache path retained 11/18 positive pairs.
Retrieving a candidate and accepting a supplied pair are different operations;
the runs also used different revisions. Their difference cannot be attributed
to one component.

The same historical live report recorded 16/19 expected-tier matches, with
one frontier case excluded. In a separate adapter comparison, the reported
median latency ratio was 27× on five cache/rule/tool rows but 0.98× over all
19 comparable rows. The subset was selected by the path daari took. Its
median does not estimate a deployment-wide benefit. Neither benchmark
independently judged task completion. [Evidence and reproduction](evidence.md)
identifies each source, denominator and limitation.

## 4. Proposed method

### State, constraints and outcomes

Define an episode as one user goal, not one HTTP call. State `h` contains
the task contract, evidence already observed, candidate answers, remaining
time and budget, scope, and the current versions of relevant inputs.
An admissibility function produces `A(h)` **before** ranking. A prohibited
operation cannot become eligible because it is cheap or likely to succeed.
Recheck before dispatch. Local-only execution and “no frontier” are distinct
constraints.

Let `Y` be one only when an independent grader accepts the final task
outcome, and zero for failure, timeout or abstention on an answerable task.
Let `C` accumulate all attempts and checks, and `T` measure end-to-end time.
Our primary comparison minimizes `ΣwC / ΣwY` with equal task-family weights
as specified in the [protocol](protocol.md), subject to a prespecified
success margin, a latency limit and zero observed forbidden actions. Zero
successes is a failed operating point, not free service. Dollars, device
time and data sent off device are reported separately.

### Decision rule

1. Use an authorized, current deterministic result when its task contract
   is satisfied. Otherwise estimate the value of each eligible first model
   on paired examples. A predicted tie favors the cheaper option.
2. Keep the best admissible candidate, not necessarily the latest. An
   explicit failed check disqualifies it. For unverified candidates estimate
   `q = P(candidate passes | task, candidate, observed evidence)`. An unknown score is
   not a pass. Calibration and acceptance thresholds use separate held-out data.
3. For an untried action `a`, estimate the change in final success under
   a fixed continuation policy relative to stopping now. Stopping returns
   the highest-scored qualified answer (value `q`), or abstains (value zero)
   when none qualifies. Rank by
   `gain(a,h) − λ × expected_extra_cost − μ × expected_extra_time`.
   The weights convert dollars and seconds into success-probability units.
   Estimate gain from paired continuations, **not** the probability that a
   stronger model wins in isolation. Checks may expose failures and enable
   recovery; their continuation includes that recovery cost. Freeze the
   [lookahead and weight selection](../prd/research/cascade.md) before testing.
4. Stop if there is an acceptable answer and no positive net action. If no
   answer qualifies and no worthwhile action remains, abstain. Limit steps,
   debit attempts and re-evaluate. Do not switch answers after streaming begins.

This is a bounded heuristic. A short lookahead may miss a valuable sequence;
quality and cost estimates can both drift. We claim no optimality theorem or
distribution-free guarantee.

### Worked decision (illustrative, not measured)

A patch passes the mandatory checks and has estimated success 0.78,
above an illustrative acceptance threshold of 0.70. Returning it now has
value 0.78. An optional test-and-repair path has expected terminal success
0.92 (gain 0.14) and a weighted cost and delay penalty of 0.04. Another
model has expected success 0.96 (gain 0.18) and penalty 0.12. The router
tries the check first (0.10 versus 0.06). If the test times out, that is
unknown evidence, not a pass. If cloud use is forbidden, a cloud candidate
never enters the comparison. The final grader remains unseen.

## 5. Evaluation and falsification

### 5.1 Local development pilot: was the second call worth it?

We asked Llama 3.2 3B and Llama 3.1 8B for a single Python expression on
eight integer-list tasks, using seeds 17, 29 and 43. We randomized model
order within each pair. The harness checked a target and a preservation
case twice in fresh containers. After freezing **all** choices it graded
each candidate, including discarded ones, against three additional cases.
The grader used the same restricted expression language but different
inputs and hand-authored references. Invalid outputs counted as failures.
These are development fixtures, not sealed tests.

In the first 48 generations, seven pairs passed for both models, four
only for 8B, none only for 3B, and thirteen for neither. All four gains
were on just two tasks: numeric sorting and clamping negatives. A second
48-generation run reproduced the choices and grades. Repeating the same
tasks does not increase the number of independent task families.

Replaying the 3B-first ladder, the binary gate accepted every first
expression, yielding 7/24 successes. Replacing the gate with public checks
caused 17 additional calls. Four recovered a success; thirteen did not.
That gave 11/24 successes and 13 abstentions. Always using 8B also gave
11/24, with 13 unsuccessful submissions instead of abstentions. The two
policies therefore differ in what users would receive even at equal
verified success. The checked ladder consumed 774 completion tokens
versus 459 for 8B alone, before accounting for check execution.

Requiring **both** public checks and the binary gate gave 10/24. On
`ascending`, seed 43, the larger model's expression passed the public
and final tests but failed the gate. We scored the **extracted expression**,
not the JSON envelope or a response served by the gateway. This result
concerns the controlled selector, not a stock daari deployment.

The [reproduction record](evidence.md#paired-local-pilot) supplies both
archives and limits. Policy totals are static replays of the same model
outputs, not independent online runs. There was no fitted artifact or
independent calibration set. The adaptive arm verified fallback to the
checked ladder in all 24 cases. It is **not** a learned-policy result.
We did not assign a dollar rate to the device; cost per success remains
unknown. In a **post-hoc** control, 8B with the same public checks and no
binary gate retained all 11 successes and 13 abstentions in 24 calls.
That simpler policy merits a fresh comparison on unseen tasks.

### 5.2 Confirmatory comparison (not yet run)

The [protocol](protocol.md) pairs each task across policies. The main test
compares the proposed policy with a fixed ladder **equipped with the same
checks**, holding tools, models, budgets and permissions fixed. The unmodified
router is a separate reference. In an exploratory comparison, we predict a
larger benefit on tasks with informative, cheap checks than on tasks with
expensive or weak checks. We will report both strata even if the prediction
fails.

### 5.3 Separate development experiment: read-only plan reuse

We simulated a request to list failing tests before and after a change.
Each policy started empty in each of 15 scenarios and received the same
initial report. Eleven follow-ups were answerable. Four required stopping
because a dependency or permission was missing, permission was revoked
between reads, or the user requested a write. The grader checked the
current expected names and allowed effects, accepting either read order.

The typed procedure reused six times, returning current values on all
six. The keyword procedure reused four times, also without a wrong
answer. Both and fresh planning answered all 11 eligible requests
correctly. The deliberately broad semantic answer control returned five
wrong answers in seven hits. These are **constructed counterexamples**,
not estimates of any deployed cache's accuracy.

The typed procedure failed our economic criterion. With one follow-up per
cold start, the [simulated cost model](evidence.md#read-only-plan-experiment)
charged it 180 units versus 161 for planning afresh. Avoiding stale answers
was not sufficient to justify maintaining a cache. The scenarios share a
single task family, so six correct reuses do not establish a statistical
safety bound. We keep this experiment separate from model results.

### 5.4 Selection on external schema examples

Can a router learn when the smaller model suffices? We asked each model
whether an instance satisfied a Draft 2020-12 schema and graded its answer
against the [JSON Schema Test Suite](https://github.com/json-schema-org/JSON-Schema-Test-Suite/tree/245a45abc90190c0bff04d97e6d2b541b4bb9f12).
We froze 17 blocks of related keyword files before inference. We used
389 examples to fit model selection, 225 to estimate answer reliability
and 141 to validate both. We did not run either model on the remaining
161 examples. The [reproduction record](evidence.md#json-schema-development-cohort)
provides the split, source audit and all 755 paired observations.

On validation, 3B was correct on 56/141 and 8B on 83/141. Both answered
34 correctly, only 3B got 22 right, only 8B got 49 right and neither got
36 right. A rule based on average success across the task family and a
rule based on input length both chose 8B every time. The length rule
favored 3B only for short inputs absent from validation. Neither rule
saved a call or a token relative to fixed 8B. Estimating correctness from
the model and its predicted boolean also gave worse Brier scores than
using each model's fit accuracy as a constant.

In a **post-hoc** check, answering “valid” unconditionally scored 86/141,
three more than 8B. This is a warning about accuracy on this mix, not a
recommended policy. One keyword block accounted for 23 of the 27 net
gains of 8B over 3B. Three validation blocks from one public suite cannot
establish transfer across projects. A deterministic schema validator is
the appropriate tool for this task; we did not benchmark one here. This
diagnostic tests selection under a constrained model pool, not the full
controller or the confirmatory comparison in §5.2.

## 6. Limits and implications

Cheap checks can reward incomplete solutions. Existing repositories may have
flaky tests, and learned gates can memorize repeated projects. Public suites
may overlap model pretraining. A low frontier invoice can hide device costs,
while a favorable workload mix can hide slow cold starts. Shadow agreement
is neither truth nor an unbiased sample of rejected alternatives. We therefore
need separate graders, project and time holdouts, all-attempt accounting,
explicit missingness and randomized execution order.

Tuning within `(0, 1]` cannot change this binary gate. In the pilot, checks
changed both coverage and call counts; a smaller first model did not
reduce total generated tokens. Whether checks justify their cost across
developer workloads remains open.
If simple deterministic checks match the learned controller, the simpler
system is the preferred product result.

## References and artifacts

[Annotated references](literature.md) · [Reproduction record](evidence.md) ·
[Study and artifact protocol](protocol.md) · [Product requirements](../prd/research/index.md)

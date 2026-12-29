# Caching and trust

**Outcome:** Know how L0/L1 work and how daari measures whether cache answers are trustworthy.

## L0 — exact

Identical normalized request → stored response. Fastest path. Backend: disk (default) or Redis (`cache.backend: redis`).

## L1 — semantic

Embedding similarity above `cache.l1.similarity_threshold` finds a candidate, but
similarity alone does not decide the hit — the candidate must also pass
verification (below). Optional draft injection and shadow sampling add further
trust signals. When `cache.backend: redis`, replica writes use `WATCH`/`MULTI`
so concurrent puts do not clobber each other's entries. Embed text folds
`ContentAudio.cache_token()` / `ContentImage.cache_token()` when a turn carries
`input_audio` or images, so identical captions with different clips or pictures
cannot near-miss collide. Agent-prefix L1 (`agent_prefix_text`) uses the same
`_message_embed_chunk` path, so tool-loop prefixes with different screenshots or
clips also stay distinct. The agent-prefix key includes a hash of trailing
tool results. This does not detect an external change that the conversation
has not observed. [Revalidating a reusable plan](../../prd/research/plans.md)
is a separate proposal.

## Only complete turns are written

Every L0 / L1 / agent-prefix / org-cache put — non-stream, chat stream, and
`/v1/messages` stream — runs the same gate on the turn's `finish_reason`. A turn
that ended with `length` (`max_tokens`), `pause_turn`, `server_timeout`,
`model_context_window_exceeded`, `refusal`, or
`content_filter` is served to the client with that honest finish reason but is
never cached, so an identical or merely similar follow-up re-executes instead of
replaying a truncated answer. `tool_calls` turns keep their existing rule (exact
L0 only, never L1). Because only complete turns are stored, a cached replay's
`finish_reason: stop` / `stop_reason: end_turn` is always truthful.

## Verifying a hit before serving it

A cosine threshold cannot separate "how do I list Docker containers?" from "how do
I list Docker *images*?" — those score nearly identically, yet the answers differ.
Raising the threshold to exclude the near-miss also excludes genuine paraphrases,
so a threshold alone trades false hits against hit rate with no good setting.

daari therefore runs a second, cheap check on the nearest candidate and serves it
only if that check agrees. `cache.l1.verify` selects the mode:

| Mode | Behavior |
|------|----------|
| `none` | Serve any candidate above the threshold (pre-verification behavior) |
| `lexical` *(default)* | Reject when numbers, units, negation, or a key content word differ |
| `model` | Reserved; currently uses the lexical verifier, without a model call |

`lexical` costs microseconds and needs no model call, which is why it is the
default. A rejection is a potential false hit, not proof of a wrong answer. It
falls through to normal routing and increments
`daari_cache_false_hits_avoided_total`, also visible as
`cache_false_hits_avoided` in `daari report`.

The rules are pinned by a labeled corpus at `evals/cache/verification.jsonl`,
covering paraphrases that must still hit and near-misses that must not, so tuning
the verifier cannot silently regress either direction.

## Cache trust

daari tracks:

- **False hits avoided** — candidate matches rejected by verification
- **False-hit rate** — sampled embedding disagreement with a fresh answer, not independently graded error
- **Diversity** — whether a category collapses to one answer
- **Input normalization** — whitespace/punctuation so equivalent prompts share keys

Inspect via `daari report`, web UI cache-trust panel, or `/v1/daari/cache/diversity`.

See [what the verifier fixtures and live benchmarks measure](../../research/evidence.md).

The same shadow-sampling idea audits **tier decisions** too: see
[Shadow evals for tier decisions](routing-tiers.md#shadow-evals-for-tier-decisions).

## Org caches

Optional org service (`daari org-cache serve`) adds L0-org / L1-org after local miss. See [Org cache guide](../guides/features/org-cache.md).

## Knobs

| Key | Meaning |
|-----|---------|
| `cache.l0.enabled` / `cache.l1.enabled` | Toggle tiers |
| `cache.l1.similarity_threshold` | Semantic match bar |
| `cache.l1.verify` | Second-stage check: `none` \| `lexical` \| `model` |
| `cache.backend` | `disk` \| `redis` |
| Header `X-Daari-No-Cache` | Skip cache for one request |

## Next

→ [Measure cache trust tutorial](../tutorials/measure-cache-trust.md) · [Observability](../guides/observability/traces-stats.md)

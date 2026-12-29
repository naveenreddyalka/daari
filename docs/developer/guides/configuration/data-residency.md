# Data residency

**Outcome:** Keep L0–L5 on your hardware and pin L6 fallback to a declared
region so residency review has evidence, not hope.

Most daari traffic never leaves the box: L0/L1 cache, rules, and local L3–L5
tiers run on the operator's GPUs. Only L6 frontier escalation crosses a
boundary. Region pins restrict which L6 slots are eligible — the same fail-closed
pattern as [`provider.zdr`](budgets-frontier.md#providers--fallback).

## Slot declaration

Each frontier provider may declare a free-form `region` label (`us`, `eu`,
`au`, `in`, `jp`, `ca`, `sg`, `kr`, `gb`, `ae`, …):

```yaml
frontier:
  enabled: true
  providers:
    - id: openrouter-us
      base_url: https://us.openrouter.ai/api/v1
      model: openrouter/auto
      api_key_env: OPENROUTER_API_KEY
      region: us
      zdr: true
    - id: openrouter-eu
      base_url: https://eu.openrouter.ai/api/v1
      model: openrouter/auto
      api_key_env: OPENROUTER_API_KEY
      region: eu
    - id: openai-au
      base_url: https://au.api.openai.com/v1
      model: gpt-6-luna
      api_key_env: OPENAI_API_KEY
      region: au
    - id: openai-in
      base_url: https://in.api.openai.com/v1
      model: gpt-6-luna
      api_key_env: OPENAI_API_KEY
      region: in
    - id: openai-jp
      base_url: https://jp.api.openai.com/v1
      model: gpt-6-luna
      api_key_env: OPENAI_API_KEY
      region: jp
    - id: openai-ca
      base_url: https://ca.api.openai.com/v1
      model: gpt-6-luna
      api_key_env: OPENAI_API_KEY
      region: ca
    - id: openai-sg
      base_url: https://sg.api.openai.com/v1
      model: gpt-6-luna
      api_key_env: OPENAI_API_KEY
      region: sg
    - id: openai-ae
      base_url: https://ae.api.openai.com/v1
      model: gpt-6-luna
      api_key_env: OPENAI_API_KEY
      region: ae
```

OpenRouter's [US / EU in-region routing](https://openrouter.ai/blog/announcements/us-in-region-routing/)
endpoints decrypt and serve entirely in-region on Business/Enterprise plans.
OpenAI's AU / IN / JP / CA / SG / KR / GB data-residency hosts
(`au.api.openai.com`, `in.api.openai.com`, `jp.api.openai.com`,
`ca.api.openai.com`, `sg.api.openai.com`, `kr.api.openai.com`,
`gb.api.openai.com`) store in-region; processing for those regions may still
leave the region — pin them only when that honesty matches your review. The
UAE host (`ae.api.openai.com`) offers regional *processing* for a listed
chat / Responses / embeddings model subset; other product surfaces may still
leave the region. daari never silently routes a pinned request to an unlabeled
or mismatched slot.

## Key / team pin

```bash
daari keys create compliance --region-pin eu
daari keys team-create eu-team --region-pin eu
```

Pinned keys (or keys on a pinned team) only consider L6 slots whose `region`
matches (case-insensitive). Local tiers are unaffected. When escalation needs
L6 and no matching slot exists, daari keeps the best local answer
(`warning: region_pin_unavailable`) rather than leaving the region; paths that
cannot soft-fail return HTTP 400 naming the pin.

## Anthropic `inference_geo`

`POST /v1/messages` accepts Anthropic's `inference_geo` field with the values
`us` and `global`. Any other value returns HTTP 400 with an Anthropic-shaped
`invalid_request_error`.

Operators can set a default for requests and batch items that omit the field
with `anthropic.inference_geo` (`null` by default):

```yaml
anthropic:
  inference_geo: us
```

`inference_geo: us` is a per-request residency constraint on L6:

- A Claude API-compatible Anthropic slot serving Claude 4.6 or later satisfies
  it by forwarding `inference_geo` unchanged.
- Every other L6 slot, including OpenAI, Bedrock, and older Claude models, must
  satisfy `us` through the slot rules above. daari does not send
  `inference_geo` on those legs.
- When no slot qualifies, the request follows the same `RegionUnavailable`
  path as a key pin and never escalates unpinned.
- A key or team pinned to a region other than `us` rejects a client
  `inference_geo: us` with HTTP 400. An `anthropic.inference_geo: us` default
  yields to that pin.

`inference_geo: global` never weakens a key or team pin. daari forwards
`global` to supported Claude slots only when no pin is set.

Local tiers answer normally with `inference_geo` set. The requested value is
recorded on `daari_meta.inference_geo`, and an upstream `usage.inference_geo`
is returned to the client on stream and non-stream responses.

Claude 4.6+ turns bill input, output, cache writes, and cache reads at
**1.1×** when upstream reports `usage.inference_geo: us`, or when daari
forwarded `us` and upstream reports nothing. Batch items get the same uplift on
top of the batch discount. The surcharge is counted in the
`daari_regional_processing_*` metrics under `region="us"`.

## Evidence

L6 responses that used a regional slot set `daari_meta.region` and the
`x-daari-region` response header so logs and SIEM pipelines can prove residency
per request.

Pinned `us`/`eu`/`au`/`in`/`jp`/`ca`/`sg`/`kr`/`gb`/`ae` traffic on OpenAI
models released on or after 2026-03-05 also bills at **1.10×** the standard (or
Fast/Ultrafast) rate so `cost_usd` matches the regional invoice (see
[budgets and frontier](budgets-frontier.md#service-tier-pricing)).

## Next

→ [Budgets and frontier](budgets-frontier.md) · [Auth and keys](auth-and-keys.md)

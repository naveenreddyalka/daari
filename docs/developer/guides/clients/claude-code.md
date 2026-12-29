# Claude Code

**Outcome:** Claude Code chats and tools route through daari's Anthropic gateway.

**Fast path:** `daari configure claude-code` (writes settings + prints a verify curl; see also `daari setup claude-code`).

## Prerequisites

- `daari serve` on `http://127.0.0.1:11435`
- Claude Code installed

## Steps

```bash
daari setup claude-code --dry-run
daari setup claude-code
daari serve   # if not already running
claude
```

Merges into `~/.claude/settings.json` (backup first):

```json
{
  "env": {
    "ANTHROPIC_BASE_URL": "http://127.0.0.1:11435",
    "ANTHROPIC_AUTH_TOKEN": "daari-local",
    "ANTHROPIC_MODEL": "daari"
  }
}
```

No tunnel required (localhost is fine).

## Verify

Chat once, then `daari report`. Agent turns use `/v1/messages` with tool passthrough.

## API version `2026-10-21` (sampling removed)

Anthropic API version [`2026-10-21`](https://platform.claude.com/docs/en/release-notes/overview)
removes `temperature`, `top_p`, and `top_k` — requests that set them return
HTTP 400. New SDKs and the `ant` CLI send `anthropic-version: 2026-10-21` by
default. daari does **not** inject a default temperature on `/v1/messages`;
when the effective version is `2026-10-21`, the L6 Anthropic hop strips any
sampling knobs the client still sent and lists them in
`daari_meta.dropped_params` / `x-daari-dropped-params`.

## Text watermark (sampling)

Anthropic's [text watermark](https://platform.claude.com/docs/en/build-with-claude/text-watermark)
may be absent on **Opus 4.6, Opus 4.5, Opus 3, Sonnet 4.6, Sonnet 4.5, and Haiku 4.5**
when `temperature`, `top_p`, or `top_k` is not the provider default. That
guidance widened on 2026-11-17 (it previously named Sonnet 4.6 alone).
Detection remains an Anthropic private preview.

Omit `temperature`, `top_p`, and `top_k` when a detectable mark is required.
daari does not inject those knobs on client legs. Client-supplied values are
passed through on the Anthropic hop and may drop the mark. When the request's
effective `anthropic-version` is `2026-10-21`, that hop still strips the trio
before egress (see the section above) so the provider accepts the call.

daari does not ship watermark detection. Compliance API / detector access is
Anthropic-side.

## Thinking budgets

Claude Code's request-level `thinking: {type, budget_tokens}` is forwarded
verbatim on L6 Anthropic escalations. Locally it maps onto Ollama `think` via
`reasoning_effort`:

| `budget_tokens` | local `think` |
|-----------------|---------------|
| ≤ 2048 | `low` |
| ≤ 8192 | `medium` |
| > 8192 | `high` |
| `type: disabled` | omitted |
| `type: between_tools` | omitted (signaled via `dropped_params`) |

`GET /v1/models` (Anthropic-shaped) advertises
`capabilities.thinking.types.between_tools.supported` — `true` only for Claude
Sonnet 5.5 (Anthropic's published set). On a local-only path, `between_tools`
degrades to no up-front think and is listed in `daari_meta.dropped_params` as
`thinking.between_tools` rather than silently vanishing mid tool-loop.

## Effort (`output_config`)

Claude Code's `output_config: {effort: low|medium|high|xhigh|max}` is kept on
`/v1/messages` and forwarded unchanged on L6 Anthropic. Locally, when effort is
set without `budget_tokens` (or with `thinking.type: adaptive`), it maps to
`reasoning_effort` / Ollama `think` the same way as OpenAI effort (`xhigh` /
`max` → `high`). Opus 4.5 L6 hops get `anthropic-beta: effort-2025-11-24` when
the client did not already send it; 4.6+ needs no beta.

## Structured outputs (`output_config.format`)

Anthropic structured outputs use `output_config.format` with
`type: json_schema` (not the legacy top-level `output_format`). daari extracts
that schema for local L3–L5 JSON enforcement and still accepts legacy
`output_format` alone; when both are present, `output_config.format` wins. A
client-sent `output_config.format` reaches an Anthropic L6 slot unchanged.
Legacy `output_format` and Chat Completions `response_format` JSON schemas are
sent to L6 as `output_config.format`; daari never sends the top-level
`output_format` field upstream. Model compatibility rewrites of
`output_config.effort` keep the format in place.

## Message threads

Anthropic [message threads](https://platform.claude.com/docs/en/build-with-claude/message-threads)
(`thread: {type: create|continue}` plus `anthropic-beta: message-threads-2026-08-12`)
pass through on L6 Anthropic hops. daari does not invent the beta header — it
forwards whatever the client sent. Local / non-Anthropic tiers ignore `create`
(with `daari_meta.warning`) and reject `continue` with HTTP 400 unless
`anthropic.thread_continue_soft` is enabled.

## Troubleshoot

| Problem | Fix |
|---------|-----|
| Still hits Anthropic cloud | Confirm settings.json env block; restart `claude` |
| Tools fail on small models | Expected limitation of L3 size — try L4 or frontier for hard agent tasks |

## Undo

```bash
daari setup --undo claude-code
```

## Next

→ [Project profiles](../configuration/project-profiles.md)

# Release notes — v1.5.0 (current main for customers)

> Date: 2026-12-11  
> Scope: everything merged since v1.4.0 — about 1,150 commits. v1.4.0 stayed on PyPI from 2026-09-08 while main kept shipping.

## Publish

Maintainer directed this tag and GitHub release on 2026-12-11. That tag push publishes the signed image (`docker.yml`). The GitHub Release publishes PyPI (`publish.yml`).

```bash
git tag v1.5.0 && git push origin v1.5.0
gh release create v1.5.0 \
  --title "v1.5.0 — current main" \
  --notes-file docs/RELEASE-v1.5.0.md
```

Then:

```bash
python scripts/release_pypi.py verify --version 1.5.0
```

`publish.yml` opens the Homebrew formula PR after the GitHub tarball exists. See [RELEASING.md](RELEASING.md).

## Summary

daari **1.5.0** is the tree customers get from `pip install daari`. v1.4.0 (Apache 2.0, signed images, MCP governance) stays the previous tag. This release is the gateway, tenancy, pricing, and observability work that landed on main after 8 Sep 2026.

License is unchanged: Apache 2.0. Images stay cosign-signed with SBOM and provenance.

## Highlights

### Gateway

| Area | What customers get |
|------|--------------------|
| Speech | `input_references` for voice cloning, `output_delivery`, duration-based TTS billing |
| Batches | `GET /v1/batches/{id}/results`, linked-billing refuses on batch drain |
| Extractions | Frontier legs sign with the team or key BYOK credential |
| Ollama facade | `/api/chat` tool calls, including streaming |
| Responses | `previous_response_id` stays on `/v1/responses`; chat and Messages refuse it. `context_management`, `configuration_update`, `reasoning.exclude` |
| Cache | `Cache-Control: no-cache` / `no-store` honored on gateway routes |
| Deadlines | `X-Daari-Deadline-Ms` on the remaining frontier doors |

### Tenancy and auth

| Area | What customers get |
|------|--------------------|
| BYOK | Tenant credentials on modality doors; `frontier_is_exclusive` fails closed; tenant 401/403 does not open the shared breaker |
| App groups | Shared budgets and usage |
| Headers | Per-key and per-team required customer headers |
| Retention | Per-key and per-team `zero_retention`; OpenAI Safety Retention dial under ZDR |
| Keys | USD-exhausted keys can still call `/v1/models` and count_tokens |

### Pricing and models

Catalog rates and capabilities for the models added on main since v1.4.0, including GPT-6.2 family tiers, Gemini 4 Hydrogen and Neon, GPT-Live, and healthcare model configs. `service_tier: flex` on a model that is not flex-capable degrades to standard instead of being forwarded. Priority and cached image tokens bill on image legs.

### Observability and security

Performance alerts for spend, traffic, latency, and error spikes. Grafana panels for server-side tool fees. `TRUSTED_CUSTOM_HOSTS` for frontier custom base URLs. OAuth `extra_token_params` on `secret://oauth` mint. Operator dial to omit `X-Daari-*` response headers.

## Upgrade notes

```bash
pip install -U 'daari==1.5.0'
```

Helm: set `image.tag` to `1.5.0` (chart `appVersion` matches). See [developer/guides/operations/upgrade.md](developer/guides/operations/upgrade.md).

No license change. v1.3.0 as tagged remains PolyForm Noncommercial. v1.4.0 remains Apache 2.0.

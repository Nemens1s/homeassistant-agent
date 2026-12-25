# homeassistant-agent ADRs

Decision records extracted from code comments on 2026-12-09. The repo now bans `#` comments; the *why* lives here.

| ADR | Topic |
|---|---|
| [0001-prompt-cache-and-middleware-order](0001-prompt-cache-and-middleware-order.md) | Prompt cache, middleware order |
| [0002-tool-routing-lives-in-one-place](0002-tool-routing-lives-in-one-place.md) | Routing block, tool subsetting, pre-fetch triggers |
| [0003-no-llm-tiers-err-toward-the-llm](0003-no-llm-tiers-err-toward-the-llm.md) | Deferral guard, matcher, pre-fetch, time grammar |
| [0004-health-and-outage-semantics](0004-health-and-outage-semantics.md) | /api/health 200, timeouts, outage classification |
| [0005-structural-read-only-and-menu-only-writes](0005-structural-read-only-and-menu-only-writes.md) | WS/REST allowlists, ai_* prefixes |
| [0006-event-notes](0006-event-notes.md) | Fire-once, switch gate, due time |
| [0007-language-layer](0007-language-layer.md) | Detection thresholds, masking, streaming |
| [0008-hassil-tier](0008-hassil-tier.md) | Rule validity, STT correction |
| [0009-persistence-and-telemetry](0009-persistence-and-telemetry.md) | SQLite, spans, retention |
| [0010-ha-connectivity](0010-ha-connectivity.md) | Reconnects, boot, ingress |
| [0011-tool-output-shaping-for-small-models](0011-tool-output-shaping-for-small-models.md) | Enums, output shape |
| [0012-deterministic-guards-over-prompt-rules](0012-deterministic-guards-over-prompt-rules.md) | Code enforces what the prompt asks for |
| [0013-one-ttl-cache](0013-one-ttl-cache.md) | Shared async TTL cache: coalescing, no cached failures |
| [0014-tool-registry-is-an-instance-built-once](0014-tool-registry-is-an-instance-built-once.md) | No import side effects, no reload, passed explicitly |
| [0015-server-can-own-sampling](0015-server-can-own-sampling.md) | `llm_sampling`, thinking default, field spellings |

# MiniMax Prefix Cache Reference

## Documentation Freshness

Last reviewed: 2026-09-12. The contract was rechecked 2026-12-13. The marker exclusion is undated.

Before exact claims, verify the serving model, endpoint, prices, and usage fields. The caching page states no minimum length or TTL.

Official sources:
- Prompt caching (old explicit-cache URL redirects here): https://platform.minimax.io/docs/api-reference/text-prompt-caching
- Anthropic-compatible Create Message schema: https://platform.minimax.io/docs/api-reference/text-chat-anthropic.md
- Models and retirements: https://platform.minimax.io/docs/faq/models
- Pricing: https://platform.minimax.io/docs/guides/pricing-paygo

## Stable Mechanics

- **Automatic prefix caching** matches the system prompt, then tools, then user messages. Pricing has no write term.
- **Usage.** Anthropic-compatible `cache_read_input_tokens` adds to new `input_tokens`. OpenAI-compatible `prompt_tokens_details.cached_tokens` sits inside `prompt_tokens`. Anthropic responses also carry `cache_creation_input_tokens`.
- **Markers unsupported.** The Create Message schema says `cache_control` is not supported by MiniMax-M3, MiniMax-M3.1-Flash, or MiniMax-M4. It does not say whether markers are ignored or rejected. A 2xx shows only that the call succeeded. A marker-free retry tests automatic reuse. Neither shows how a marker was handled.
- **Historical.** Retired M2.7/M2.5/M2.1/M2 supported the most recent 4 markers and a 5-minute lifetime refreshed on hit. Earlier automatic caching guidance used a 512 input tokens minimum, including for M3.

## Provider Checks

- Label usage records `provider: minimax` so `analyze_usage_logs.py` treats OpenAI usage as inclusive and Anthropic usage as additive. Do not gate parsing on `"claude" in model`.
- Resolve the effective model. Since 2026-10-19, M Plan and Token Plan requests naming M2.5/M2.7 route to M3.1 Flash under the old names. M2.5/M2.7 pay-as-you-go access ended 2026-11-18. Do not extend this to other aliases, plans, or routers.
- At the last review, M3 cost $0.30 input and $0.06 cache read per MTok to 512k context, double above it. Priority cost 1.5x. Read the model row before estimating.
- On OpenRouter, `minimax/*` endpoints publish `input_cache_read`, but OpenRouter's caching table omits MiniMax. Treat router behavior as unverified per host.

## Diagnostics

Resolve the model and endpoint. Send stable unmarked prefixes and diff the system prompt first, then tools, then user messages. Early changes can shorten reuse. Read `cache_read_input_tokens` or `cached_tokens`, plus any writes. Positive reads show reuse despite zero writes, as in MiniMax's examples. Zero writes alone prove neither a broken cache nor ignored markers. On M3, M3.1-Flash, and M4, skip the retired marker, TTL, and length rules. A cadence change alone does not diagnose a miss.

## Monitoring

Track read tokens by model, endpoint, context tier, and system, tool, and prefix hash. Alert on read drops after a model, plan-routing, or endpoint switch.

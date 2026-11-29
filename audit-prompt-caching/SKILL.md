---
name: audit-prompt-caching
description: "Use whenever the user mentions cached_tokens=0,total_cached_tokens,cache_read_input_tokens,cache_creation_input_tokens,cache_write_tokens,prompt_cache_key,prompt_cache_options,prompt_cache_breakpoint,previous_interaction_id,cache_control/cachePoint,TTFT,KV reuse; prefix_cache_retention_interval,prefix_caching_hash_algo,Mamba/SWA/hybrid,cross-process block hash; LLM cost or speed regressed,repeated long prompts,speeding up agents; LLM request shape changes: tools,schemas,response_format,model/router,agent loops,compaction; Not for generic prompt writing,RAG,token counts,non-LLM perf"
---

# Prompt Cache Audit

Audit the path from a rendered LLM request to measured reuse, latency or cost. Check applicability, telemetry and isolation before changing cache controls or routing.

## When to use

- Use when a reported hit rate is not trusted, writes lack reads, or TTFT, prefill or cost regressed on repeated calls.
- For LLM request shape changes affecting repeated long prompts, TTFT, cached-token telemetry, or LLM cost, inspect prompt text, message order, request builders, tools, schemas, provider API surface, model/router settings and context compaction.
- Include reasoning changes mid-conversation, shared documents or tools, KV pressure, tokenizer/chat-template drift, cache salts and APC benchmarks.

## When not to use

Skip ordinary short prompt edits, generic RAG design, token counting, context sizing, response caching alone and non-LLM performance unless the question concerns reusable LLM prefixes. Require measurements or explicit assumptions for savings.

## Cache Plane Gate

State which cache planes are in scope before diagnosing;
several planes at once is normal, and each needs its own evidence:

- `gateway_response`: response reuse at a gateway or proxy.
- `provider_prompt`: provider-managed prompt/prefix caching in usage telemetry.
- `engine_kv`: attention KV reuse inside a self-hosted engine.
- `external_kv`: KV blocks persisted or moved outside the serving process.
- `semantic_response`: similarity-based reuse of a prior response.

Do not infer a plane from provider or model names, routes, or usage fields, and
do not merge planes: a gateway response-cache hit is not provider prefix reuse.
Pass every in-scope plane to `render_audit_report.py --cache-plane` and name the
affected plane in findings.

## Usage Evidence Contract

Inspect `schema_version`, `source_fields`, `cache_read_observed`, `accounting_semantics`, `denominator_status` and `warnings` in `analyze_usage_logs.py --jsonl-normalized`.

- `valid` establishes denominator arithmetic only. Use `measured_cache_hit_ratio` after checking `cache_read_observed_records` against the record count and verifying that the counter measures reuse on the plane in scope.
- An explicit numeric zero is observed. An absent, null, blank or malformed read counter leaves that request unknown. Report coverage and request the raw provider usage before diagnosing misses or changing routing.
- `ambiguous` means unresolved semantics or missing input. `invalid` means an adapter invariant failed. Both are non-decision-grade. Aggregates take the worst status.

Do not build a second normalizer. Use the adapter and accounting examples in `references/observability.md`.

Usage/cost coverage starts at I/O, not the parser. Where a reader gets data
via a call defined elsewhere (import, injected parameter, IPC/native
bridge), open that body, down to the OS/network call; report what there
rejects, truncates, or skips input and what the user then sees, or write
`unopened: <callee>`. A stated limit or labeled gap is measurement loss, not
a cache miss or by itself a defect.

## Cache Clinic Summary

Report `applicability`, `evidence_quality`, `prefix_stability`,
`usage_accounting`, `routing_locality`, `economics`, and `isolation`, each with
exactly one status of `pass/warning/fail/unknown/not_applicable`.
Leave every unproven dimension `unknown` instead of dropping it, and
never aggregate them into a score, rank, or grade. `usage_accounting: pass`
needs a valid denominator, measured reads and no `unopened` reader call. `routing_locality: pass` means locality only. Evaluate rollout approval separately. See `references/report-template.md`.

## Evidence Boundaries

A stable-prefix plan needs an observed rendered payload or an identified
request-construction boundary. Separate stable instructions and tools, bounded
semi-stable context, and request-specific history and user input. Describe
ordering as an observed application payload property, never as a
universal provider-internal serialization order without cited provider evidence.

Isolation review is passive and evidence-based: cache-key scope, tenant and
credential boundaries, and redaction risks visible in config or traces. Active
cross-tenant probes need separate authorization and are out of scope.

## Project Context Gate

Before assigning severity or recommending project changes, review hot paths, repeat cadence, prompt families, and cache applicability.

For code audits, map reachable paths as producer/override → final request or accounting consumer, with `traced/untraced/not applicable` and evidence or gap. Keep native/wrapper/fallback paths distinct until equivalence is proven; a file read or shared-consumer test does not cover every producer. Prioritize hot repeated paths; revisit untraced paths before polishing findings.

If a route is rare, short, mostly unique, output/tool-latency dominated, privacy-isolated, or has no stable long prefix, say prompt caching is not the right lever there and drop generic cache warnings from actionable findings.

## Applicability Gate

Establish the reusable length against the model threshold, exact stability of the rendered prefix, and reuse cadence before expiry or eviction. Check read/write telemetry, input/output tokens, TTFT, route and prompt version. Identify the dominant cost or delay and verify tenant, residency, ZDR and side-channel constraints.

If the route cannot benefit, name the limiting factor and what evidence would reopen the decision. Record a proven upstream mechanism even when the renderer is unavailable, and identify the missing downstream link.

## Language Match Rule

Answer in the user's language and retain exact provider/API field names.

## Agent-First Output Contracts

Pick the smallest contract that answers the request:

- **Quick triage**: provider/engine guess, planes in scope, likeliest blocker, evidence needed next, one safe next command.
- **Code audit findings**: decision summary first, then file-line findings, clean checks, and verification commands.
- **Provider migration risk**: compare cache semantics, usage fields, prefix layout, routing, and cost assumptions before recommending edits.
- **Agent loop audit**: stable tools, early messages, per-step prefix hashes, cache fields, output tokens, compaction events.
- **Deployment audit**: routing locality and KV budget as first-class causes for vLLM, SGLang, Kubernetes, gateways, autoscaling, or multi-replica inference.
- **Not worth caching**: when the Applicability Gate fails or output decode, external tools, rate limits, or privacy isolation dominate. State what should change instead and what evidence would reopen prompt-cache work.

For project-change questions, answer first with `Change needed: yes`, `Change needed: no`, or `Change needed: unknown until <specific evidence>` when a single answer is accurate. If change types differ, split the answer into `Measurement change`, `Prompt behavior change`, `Provider/routing change`, `Confidence`, `Do first`, and `Do not do yet`.

Evidence requirements gate proposed changes. For performance, capacity, and cost outcomes only, when the current configuration meets its stated SLOs, targets, and budgets, answer `Change needed: no`; this is not a finding, warning, or precondition for those dimensions. Healthy outcomes do not waive isolation, privacy/ZDR, data residency, provider correctness, or explicit compliance review. When a no-change answer rests on claimed outcome health and its outcome targets or evidence are absent, answer `Change needed: unknown until <specific evidence>`, not no; this does not override the Applicability Gate or the `Not worth caching` decisive-no contract. Separate reachable contract violations, proven locally, from performance or savings claims requiring measured outcomes. A cited policy, checklist, standard, or ticket is an intent claim, not measurement; for a non-outcome or safety rule, do not discard it: escalate or verify its authority and rationale, and restate an implementation-name rule as an outcome condition only when technically appropriate. Do not manufacture a canary, pilot, shadow, or measurement campaign solely to satisfy an implementation-name rule. For a proposed routing or replica/KV-topology change, load `references/mechanics.md` and apply the Routing Outcome Gate.

## Evidence-Bearing Findings

Every actionable finding should expose uncertainty and a falsifiable validation path:

```text
source | severity | provider/engine | issue | evidence | evidence_type | confidence | impact_condition | cache impact | safe_first_action | fix | validation | do_not_do_yet
```

Evidence: code/telemetry, provider-doc hypothesis, needs validation. Keep `provider_dashboard_aggregate` and `provider_usage_api_aggregate` separate; no causal claim sans request/route correlation. Impact only for hot, repeated, long-stable-prefix paths; no guaranteed savings.

Group output as **Confirmed findings** (code/config/telemetry evidence applicable to this path), **Hypotheses** (need usage logs, rendered payloads, route metrics, or provider docs), and **Not applicable** (generic advice ruled out by project context).

## Explicit Review Default

If this skill is explicitly invoked and the user asks only "review", "сделай ревью", or equivalent, default to a cache-focused review of the available diff or repository, reporting cache-impact findings first. Do not perform a general code review unless the user explicitly asks for one.

## Use-Case Map

Choose references by the decision at hand. `references/use-cases.md` maps scenarios to artifacts.

| Task | Start with |
|---|---|
| Quick triage | `references/operational-playbook.md` and one rendered request pair |
| Cost or migration | `references/economics.md`, usage and billing |
| Agent or MCP loop | `references/agent-tools.md`, per-step tools and prefix hashes |
| Latency or routing | `references/mechanics.md`, TTFT and end-to-end timings |
| Release or incident | `references/predeploy-checklist.md`, effective config and traces |
| Observability or CI | `references/observability.md`, raw usage and snapshots |

## Bundled Scripts

Use scripts where deterministic evidence beats prose:

- `scripts/prefix_stability_check.py`: whole-input comparison by default. For CI, supply `--prefix-bytes N` from a known rendered boundary. A changing suffix then passes and a shorter input is an error. The opt-in `--canonical-json` sorts keys and does not prove explicit breakpoint reuse.
- `scripts/layout_linter.py`: GPT-5.6/GPT-6 Astra layout and cache-control checks plus AP-15 effort continuity (`configuration_update`, Claude per-message `output_config`); wrappers remain unvalidated and headers are invisible, so the Claude beta header is reported, not verified.
- `scripts/analyze_usage_logs.py`: normalize JSON/JSONL/CSV usage and `cache_write_tokens`; use `--accounting-mode` only with known wrapper semantics.
- `scripts/analyze_routing_logs.py`: join normalized decision/outcome JSONL using `references/routing-evidence.md`; preserve missing evidence and separate prediction targets. Not a native-log parser or rollout decision.
- `scripts/estimate_cache_roi.py`: estimate read/write cost; paid writes require `--cache-write-rate` and `--cache-write-input-price-per-mtok`.
- `scripts/extract_llm_calls.py`: start with `--summary` on the relevant directory for counts and first lines per file/provider. Omit it for every matched line and signal. This is a lexical locator only: snippets are always elided. Matches include comments, dead code, or overridden configuration. It never resolves active/effective values or source precedence. Open each relevant `path:line` and verify the resolved runtime configuration. Paths are visible; `.env` is excluded.
- `scripts/render_audit_report.py`: combine usage/findings with repeatable `--cache-plane`, clinic status flags, and optional `--roi-json`.
- `scripts/validate_skill_package.py`: validate frontmatter, references, eval JSON, and Python syntax; `scripts/run_trigger_eval.py` summarizes trigger coverage.

Token and cost estimates are approximations; provider usage and billing exports remain authoritative.

### Script Transparency Rule

Before running any bundled script, explain what each bundled script reads, writes, and whether it uses network. State why it is needed, whether it scans the whole repository or a targeted path, and the expected runtime class: seconds, tens of seconds, or minutes. Default to targeted scans for large repos or narrow questions. If a script may read secrets, environment files, generated artifacts, large logs, or production exports, say so and ask for approval unless the user already requested that exact scan. Bundled scripts do not send files to a network service.

## Freshness Gate

Provider facts are volatile. Before exact claims about pricing, cache discounts, storage or write premiums, current models, regional availability, thresholds, granularity, TTL, retention, usage fields, API parameters, tool-search, allowed-tools, defer-loading, or cache-control semantics, open the relevant provider reference and verify official sources when browsing is available.

If official docs cannot be checked, say provider facts are unverified and avoid exact numbers; bundled references are heuristics, not current truth.

## Provider Detection

Search SDK imports, API base URLs, model names, deployment manifests, and engine flags. Load wrapper/router references before generic provider advice when signals overlap.

- OpenRouter: `openrouter`, `openrouter.ai/api/v1`, `openrouter/auto` -> `references/openrouter.md`.
- Wrappers first: `references/azure-openai.md`, `references/bedrock.md`, `references/qwen.md`, `references/vercel-ai-sdk.md`, `references/mastra.md`.
- Direct: OpenAI -> `references/openai.md`; Anthropic -> `references/anthropic.md`; DeepSeek -> `references/deepseek.md`; Gemini -> `references/gemini.md`; YandexGPT -> `references/yandexgpt.md`; z.ai -> `references/zai.md`.
- OpenAI-compatible vendors (label usage records with the vendor so inclusive/additive semantics resolve): Moonshot/Kimi -> `references/moonshot.md`; MiniMax -> `references/minimax.md`; xAI Grok -> `references/xai.md`; Mistral -> `references/mistral.md`; Tencent Hunyuan -> `references/tencent.md`; Xiaomi MiMo -> `references/xiaomi.md`.
- Self-hosted: `vllm`, `vllm bench serve`, `prefix_repetition`, `benchmark_prefix_caching.py`, KV-cache events, or KV transfer connectors -> `references/vllm.md`; SGLang/RadixAttention/HiCache/PD disaggregation -> `references/sglang.md`.

If detection is ambiguous, ask which provider/engine.

## Audit Flow

1. Detect mode, provider/engine, cache planes, and scenario; load matching references and apply the Freshness Gate.
2. Run the Project Context and Applicability Gates, then scan code/config with `scripts/extract_llm_calls.py` when deterministic evidence helps.
3. Trace controls, state, usage and rates through defaults, overrides and persistence. Compare initial, single and repeated transitions with fixed content and a healthy/isolation control. Close coverage entries with source-linked observable evidence or the first unverified boundary. For collections, retain producer → inclusion/update → serialization checks in `references/agent-tools.md`.
4. Map prompt structure in order: tools, schemas, system/developer instructions, examples, static documents, retrieved context, history, user data, volatile values; mark each segment static, semi-static, dynamic, or volatile. Ask for usage logs, rendered payload pairs, traces, or billing only where they confirm a finding, compare prefixes, calculate ROI, or correlate an incident.
5. Apply the Usage Evidence Contract and measure reads/writes, TTFT/prefill, decode, route/replica, deploy, and agent-step effects; for agents include `prefix_hash`, `tools_count`, hashes, output, streaming, compaction, and routed provider/model.
6. Apply `references/rules.json`; report evidence type, confidence, impact condition, safe action, fix, validation, and `do_not_do_yet` plus the Clinic Summary.
7. Use the scoped verification below for the proposed change.

## Audit Playbooks

Start here after provider detection and Freshness Gate:

- **OpenAI cached_tokens=0**: check length, prefix drift, API usage fields, breakpoints, output share, and wrappers. Check `prompt_cache_key` routing before GPT-5.6; on newer models it is optional for accounting.
- **GPT-5.6 paid writes**: validate `prompt_cache_options` and marked blocks, separate inclusive `cached_tokens`/`cache_write_tokens` from input totals, and require current pricing before claiming savings. Prefer explicit mode when implicit writes churn on a volatile suffix.
- **Effort change mid-conversation**: request-level effort or thinking changes can rewrite the prefix (AP-15). Use `configuration_update` on GPT-6 standard single-agent routes, or per-message `output_config.effort` on supported Claude models including Opus 5.5. Check model, beta, and surface support in provider references; confirm reads on the next turn.
- **Claude/Bedrock/OpenRouter writes without reads**: distinguish write/create from read/hit fields, then inspect breakpoint placement, dynamic content before it, TTL/retention, model/region/API support, fallback routing, and the routed provider/model.
- **Gemini Interactions or managed session cache**: distinguish an explicit cache object from an opaque continuation handle (`previous_interaction_id`, `previous_response_id`), keep it inside the intended conversation, and normalize `total_cached_tokens` as inclusive before comparing routes.
- **KV events, HiCache, or PD disaggregation**: separate prefix mismatch from eviction, tier transfer/offload, event delivery, and decode-side KV reuse. Compare TTFT/prefill and worker/tier metrics first.
- **Dynamic tools in long agent loops**: inspect `tools_count`, sorted tool-name/prefix hashes, mode, usage, economics; direct OpenAI Responses/Vercel use a version/model-verified allow-list; Chat Completions/unsupported wrappers/endpoints need wire proof; self-hosted may mask.
- **High hit rate but no savings**: separate input savings from total cost and final latency. Check output-token share, decode time, external tool time, TPM/rate limits, and read/write pricing assumptions.
- **OpenAI-compatible wrapper ambiguity**: if `base_url`, Azure, OpenRouter, Bedrock, DashScope/Qwen, or another gateway wraps an OpenAI SDK, load the wrapper reference first.
- **Self-hosted multi-replica miss**: inspect tokenizer/chat-template drift, `max_model_len`, KV pressure/eviction, gateway/service routing, route/replica hit metrics; routing gate: `references/mechanics.md`.
- **vLLM retention and cross-process hash**: collect image digest, feature presence, effective retention source, KV-group topology and geometry, scheduler block size, tier type, hash algorithm and seed compatibility status. Separate retention/geometry mismatch from cross-process hash mismatch and tenant isolation. For source builds use feature detection and the matrices in `references/vllm.md`.
- **New provider docs**: compare the documented change with reachable project behavior.

## Rule Categories

`references/rules.json` defines AP-1 through AP-15. AP-9b covers trust boundaries, AP-14 hash compatibility within an authorized group, and AP-15 effort changes. Prioritize provider correctness, prefix stability, measurement, architecture and reporting in that order.

## Severity

### Applicability Before Severity

Rate confirmed high-impact production regressions critical. Use high for a likely blocker on a hot path, medium for traffic-dependent fragmentation, and low for defensive improvements. If prefix length, cadence or impact is unknown, state what measurement would change severity.

## Report Format

Default to terse findings first, preferring the evidence-bearing format:
`file:line | severity | provider/engine | issue | cache impact | fix | validation`.
For full handoff reports, load `references/report-template.md`.

## Agent-First Quality Bar

Before finalizing:
- Answer the decision asked for: change needed, no change, or evidence missing.
- Make no exact provider claim without the matching reference and Freshness Gate.
- Distinguish plane, cache miss, write-without-read, uneconomic hit, decode-bound latency, rate-limit pressure, and privacy-driven isolation.
- Include falsifiable validation: prefix fingerprints, usage fields, route/replica metrics, or cost/latency split.
- Do not propose cache controls, cache keys, or routing hints when the Not worth caching contract applies.

## Verification

Do not claim a fix works until the matching scoped check holds:
- Prefix fixes: the rendered cacheable prefix fingerprint is unchanged across users, timestamps, and queries.
- Provider fixes: repeated calls show cache-read/cached-token fields increasing per the provider reference.
- Routing changes: apply the full `Routing Outcome Gate` in `references/mechanics.md`; self-hosted non-routing fixes: prefix-hit/KV-pressure improves under a representative workload.

Recommend a CI/smoke check that fails when the rendered cacheable prefix changes unexpectedly.

## Advisory Questions

Ask only for evidence that could change the decision. Start with the provider or engine, the affected path and what changed. Request the smallest relevant artifact: a redacted rendered pair for drift, raw usage for coverage, or per-replica traces for locality.

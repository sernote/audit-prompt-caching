#!/usr/bin/env python3
"""Summarize prompt-cache usage fields from JSONL, JSON, or CSV logs."""

import argparse
import csv
import json
import math
import sys
from pathlib import Path


FIELD_ALIASES = {
    "input_tokens": (
        "input_tokens",
        "prompt_tokens",
        "InputTokens",
        "inputTokens",
        "inputTokenCount",
        "prompt_token_count",
    ),
    "cached_tokens": (
        "cached_tokens",
        "prompt_cache_hit_tokens",
        "total_cached_tokens",
        "cached_token",
        "cached_prompt_text_tokens",
    ),
    "cache_read_input_tokens": (
        "cache_read_input_tokens",
        "cache_read_tokens",
        "CacheReadInputTokens",
        "cacheReadInputTokens",
    ),
    "cache_creation_input_tokens": (
        "cache_creation_input_tokens",
        "cache_write_input_tokens",
        "CacheWriteInputTokens",
        "cacheWriteInputTokens",
    ),
    "cache_write_tokens": ("cache_write_tokens",),
    "output_tokens": (
        "output_tokens",
        "completion_tokens",
        "OutputTokens",
        "outputTokens",
        "outputTokenCount",
        "candidates_token_count",
    ),
}

CANONICAL_USAGE_FIELDS = tuple(FIELD_ALIASES)

SCHEMA_VERSION = 1

INCLUSIVE_CACHE_COMPONENTS = (
    "cached_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "cache_write_tokens",
)

DENOMINATOR_PRECEDENCE = ("invalid", "ambiguous", "valid")

BEDROCK_USAGE_FIELDS = (
    "InputTokens",
    "CacheReadInputTokens",
    "CacheWriteInputTokens",
    "inputTokens",
    "cacheReadInputTokens",
    "cacheWriteInputTokens",
)

BEDROCK_WRITE_FIELDS = ("CacheWriteInputTokens", "cacheWriteInputTokens")
# Anthropic SDK properties: java/php camelCase, csharp/go PascalCase.
ANTHROPIC_SDK_CREATION_FIELDS = ("cacheCreationInputTokens", "CacheCreationInputTokens")


def numeric_value(value):
    if value in (None, "") or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def walk(value, prefix=()):
    """Yield every nested mapping together with its dot-path segments."""
    if isinstance(value, dict):
        yield value, prefix
        for key, child in value.items():
            yield from walk(child, (*prefix, str(key)))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from walk(child, (*prefix, str(index)))


def dot_path(prefix, name):
    return ".".join((*prefix, name))


def extracted_value(value, names, prefix):
    """Return the first present canonical value and its exact raw dot path."""
    if isinstance(value, dict):
        for name in names:
            if name in value:
                return numeric_value(value[name]), dot_path(prefix, name)
    return None, None


def first_number(record, names):
    """Return the first nonzero alias, keeping the first present alias as evidence."""
    first_present = (None, None)
    for obj, prefix in walk(record):
        for name in names:
            if name in obj:
                found = numeric_value(obj[name])
                if found:
                    return found, dot_path(prefix, name)
                if first_present[1] is None or (first_present[0] is None and found == 0):
                    first_present = found, dot_path(prefix, name)
    return first_present


def blank_source_fields():
    return {field: None for field in CANONICAL_USAGE_FIELDS}


def extraction(**extracted):
    """Split per-field (value, path) pairs into canonical values and provenance."""
    unknown = [field for field in extracted if field not in FIELD_ALIASES]
    if unknown:
        raise ValueError(f"non-canonical usage fields: {', '.join(sorted(unknown))}")
    row = {field: 0 for field in CANONICAL_USAGE_FIELDS}
    source_fields = blank_source_fields()
    row["input_tokens_observed"] = False
    observed_reads = []
    for field, (value, path) in extracted.items():
        row[field] = int(value) if value is not None else 0
        source_fields[field] = path
        measured = value is not None and value >= 0 and value == row[field]
        if field == "input_tokens":
            row["input_tokens_observed"] = measured
        elif field in ("cached_tokens", "cache_read_input_tokens") and path is not None:
            observed_reads.append(measured)
    row["cache_read_observed"] = bool(observed_reads) and all(observed_reads)
    return row, source_fields


def usage_envelope(record):
    if not isinstance(record, dict):
        return {}, ()
    usage = record.get("usage")
    return (usage, ("usage",)) if isinstance(usage, dict) else (record, ())


def usage_object(record):
    return usage_envelope(record)[0]


GEMINI_INTERACTIONS_REQUEST_TOTAL_FIELDS = (
    "total_input_tokens", "totalInputTokens",
    "total_output_tokens", "totalOutputTokens",
)

GEMINI_INTERACTIONS_USAGE_FIELDS = (
    "total_cached_tokens", "totalCachedTokens",
    *GEMINI_INTERACTIONS_REQUEST_TOTAL_FIELDS,
)

GEMINI_GENERATE_CONTENT_USAGE_FIELDS = (
    "prompt_token_count", "promptTokenCount",
    "cached_content_token_count", "cachedContentTokenCount",
    "candidates_token_count", "candidatesTokenCount",
)


def provider_name(record):
    provider = record.get("provider") if isinstance(record, dict) else None
    return provider.lower() if isinstance(provider, str) else ""


def has_any_field(value, names):
    return isinstance(value, dict) and any(name in value for name in names)


def has_reported_field(value, names):
    """Like has_any_field, but a null placeholder is not a reported counter."""
    return isinstance(value, dict) and any(value.get(name) is not None for name in names)


def mapping_at(record, path):
    value = record
    for key in path:
        if not isinstance(value, dict):
            return {}
        value = value.get(key)
    return value if isinstance(value, dict) else {}


def first_usage_envelope(record, paths, fields):
    """Return the first envelope carrying any of ``fields`` and its raw path."""
    for path in paths:
        value = mapping_at(record, path)
        if has_any_field(value, fields):
            return value, path
    return {}, ()


def has_bedrock_usage_fields(value):
    return has_any_field(value, BEDROCK_USAGE_FIELDS)


def bedrock_usage_envelope(record):
    metrics = mapping_at(record, ("metrics",))
    if has_bedrock_usage_fields(metrics):
        return metrics, ("metrics",)
    return usage_envelope(record)


def gemini_interactions_usage_envelope(record):
    return first_usage_envelope(
        record,
        (
            ("usage",),
            ("metadata", "total_usage"),
            ("metadata", "totalUsage"),
            (),
        ),
        GEMINI_INTERACTIONS_USAGE_FIELDS,
    )


def gemini_generate_content_usage_envelope(record):
    return first_usage_envelope(
        record,
        (("usage_metadata",), ("usageMetadata",), ("usage",), ()),
        GEMINI_GENERATE_CONTENT_USAGE_FIELDS,
    )


# OpenAI-shaped cached-token spellings: OpenAI/most vendors, DeepSeek Chat,
# TokenHub's singular key, and xAI gRPC usage.
OPENAI_COMPATIBLE_CACHED_NAMES = (
    "cached_tokens",
    "prompt_cache_hit_tokens",
    "cached_token",
    "cached_prompt_text_tokens",
)


def openai_breakdown_value(usage, usage_prefix, details, details_prefix, names):
    value, path = extracted_value(details, names, details_prefix)
    if path:
        return value, path
    return extracted_value(usage, names, usage_prefix)


def extract_openai(record):
    usage, prefix = usage_envelope(record)
    # Totals and details are chosen independently.
    details_key = "prompt_tokens_details"
    names = "input_tokens", "output_tokens"
    if "prompt_tokens" in usage or (
        "input_tokens" not in usage and details_key in usage
    ):
        names = "prompt_tokens", "completion_tokens"
    if details_key not in usage:
        details_key = "input_tokens_details"
    details = mapping_at(usage, (details_key,))
    details_prefix = (*prefix, details_key)
    return extraction(
        input_tokens=extracted_value(usage, names[:1], prefix),
        cached_tokens=openai_breakdown_value(
            usage, prefix, details, details_prefix, OPENAI_COMPATIBLE_CACHED_NAMES
        ),
        cache_write_tokens=openai_breakdown_value(
            usage, prefix, details, details_prefix, ("cache_write_tokens",)
        ),
        # DashScope/Qwen OpenAI-compatible responses report explicit-cache
        # writes inside the details object; the total stays inclusive.
        cache_creation_input_tokens=extracted_value(
            details, ("cache_creation_input_tokens",), details_prefix
        ),
        output_tokens=extracted_value(usage, names[1:], prefix),
    )


ANTHROPIC_FIELDS = (
    "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"
)


def anthropic_aliases(field):
    pascal = field.title().replace("_", "")
    return field, pascal[0].lower() + pascal[1:], pascal


def anthropic_counters(record):
    """Return (value, path) per field and whether aliases or Bedrock writes conflict."""
    usage, prefix = usage_envelope(record)
    provider = provider_name(record)
    sdk = provider in ("", "anthropic")
    extracted, conflict = {}, sdk and has_reported_field(usage, BEDROCK_WRITE_FIELDS)
    sdk_alias, sdk_input, inputs = False, False, []
    for field in ANTHROPIC_FIELDS:
        names = anthropic_aliases(field) if sdk else (field,)
        present = [name for name in names if name in usage]
        # A null alias is not reported: it neither votes nor wins over a value.
        reported = [name for name in present if usage[name] is not None] or present[:1]
        found = [extracted_value(usage, (name,), prefix) for name in reported]
        # Equal aliases agree; differing values must not pick one silently.
        conflict = conflict or len({value for value, _ in found}) > 1
        sdk_alias = sdk_alias or has_reported_field(usage, names[1:])
        if field != "output_tokens":
            sdk_input = sdk_input or has_reported_field(usage, names[1:])
            inputs += [usage[name] for name in reported if usage[name] is not None]
        extracted[field] = found[0] if found else (None, None)
    # In an SDK payload, input-side counters are non-negative integers; null
    # means not reported.
    numbers = [numeric_value(value) for value in inputs] if sdk_input else []
    conflict = conflict or any(n is None or n < 0 or n != int(n) for n in numbers)
    # SDK usage must not silently drop a Bedrock write logged in metrics.
    metrics = mapping_at(record, ("metrics",))
    if sdk_alias:
        conflict = conflict or has_reported_field(metrics, BEDROCK_WRITE_FIELDS)
    return extracted, conflict


def extract_anthropic(record):
    return extraction(**anthropic_counters(record)[0])


def extract_bedrock(record):
    metrics, prefix = bedrock_usage_envelope(record)
    return extraction(
        input_tokens=extracted_value(
            metrics, ("InputTokens", "inputTokens"), prefix
        ),
        cache_read_input_tokens=extracted_value(
            metrics, ("CacheReadInputTokens", "cacheReadInputTokens"), prefix
        ),
        cache_creation_input_tokens=extracted_value(
            metrics, ("CacheWriteInputTokens", "cacheWriteInputTokens"), prefix
        ),
        output_tokens=extracted_value(
            metrics, ("OutputTokens", "outputTokens"), prefix
        ),
    )


def gemini_pairs(usage, names, prefix):
    return [extracted_value(usage, p, prefix) for p in zip(names[::2], names[1::2])]


def extract_gemini_interactions(record):
    usage, prefix = gemini_interactions_usage_envelope(record)
    cached, total, out = gemini_pairs(usage, GEMINI_INTERACTIONS_USAGE_FIELDS, prefix)
    return extraction(input_tokens=total, cached_tokens=cached, output_tokens=out)


def extract_gemini_generate_content(record):
    usage, prefix = gemini_generate_content_usage_envelope(record)
    thought_names = "thoughts_token_count", "thoughtsTokenCount"
    names = GEMINI_GENERATE_CONTENT_USAGE_FIELDS + thought_names
    prompt, cached, (out, path), (thoughts, _) = gemini_pairs(usage, names, prefix)
    # Candidates and thoughts are disjoint output; a sum has no raw path.
    whole = [v is not None and v >= 0 and v % 1 == 0 for v in (out, thoughts)]
    if all(whole):
        out, path = int(out) + int(thoughts), None
    elif not whole[0]:
        out = None
    return extraction(input_tokens=prompt, cached_tokens=cached, output_tokens=(out, path))


def extract_unknown(record):
    return extraction(
        **{
            metric: first_number(record, aliases)
            for metric, aliases in FIELD_ALIASES.items()
        }
    )


class UsageSurfaceAdapter:
    shape = "unknown"
    provider = "unknown"
    semantics = "ambiguous"

    def matches(self, record):
        return False

    def extract(self, record):
        return extract_unknown(record)

    def conflict(self, record):
        return False


OPENAI_DETAILS_FIELDS = ("input_tokens_details", "prompt_tokens_details")


class OpenAIUsageAdapter(UsageSurfaceAdapter):
    shape = "openai"
    provider = "openai"
    semantics = "inclusive"

    def matches(self, record):
        provider = provider_name(record)
        if provider:
            return provider == self.provider
        usage = usage_object(record)
        details = [usage[key] for key in OPENAI_DETAILS_FIELDS if key in usage]
        # A null details placeholder does not outweigh a reported SDK creation.
        return any(item is not None for item in details) or (
            bool(details) and not has_reported_field(usage, ANTHROPIC_SDK_CREATION_FIELDS)
        )

    def extract(self, record):
        return extract_openai(record)

    def conflict(self, record):
        # Unlabelled SDK creation beside a real OpenAI breakdown is not inferable.
        usage = usage_object(record)
        return not provider_name(record) and has_reported_field(
            usage, ANTHROPIC_SDK_CREATION_FIELDS
        ) and has_reported_field(usage, OPENAI_DETAILS_FIELDS)


# OpenAI-compatible vendors whose official docs describe ``cached_tokens`` as a
# subset of the prompt total (inclusive) and, where offered, an
# Anthropic-compatible Messages route with additive cache_read/cache_creation
# fields. A record must carry one of these labels in ``provider`` to opt in;
# unlabeled wrapper usage stays ambiguous. Kept in sync with references/.
OPENAI_COMPATIBLE_INCLUSIVE_PROVIDERS = frozenset(
    {
        "moonshot",
        "moonshotai",
        "kimi",
        "deepseek",
        "qwen",
        "dashscope",
        "alibaba",
        "minimax",
        "xai",
        "x-ai",
        "grok",
        "mistral",
        "mistralai",
        "tencent",
        "hunyuan",
        "xiaomi",
        "mimo",
        "upstage",
        "zai",
        "z-ai",
        "zhipu",
        "yandex",
        "yandexgpt",
    }
)

ANTHROPIC_SHAPE_FIELDS = ("cache_read_input_tokens", "cache_creation_input_tokens")


def has_anthropic_shape(usage):
    return has_any_field(usage, ANTHROPIC_SHAPE_FIELDS)


class AnthropicUsageAdapter(UsageSurfaceAdapter):
    shape = "anthropic"
    provider = "anthropic-compatible"
    semantics = "additive"

    def matches(self, record):
        provider = provider_name(record)
        usage = usage_object(record)
        if provider:
            return provider == "anthropic" or (
                provider in OPENAI_COMPATIBLE_INCLUSIVE_PROVIDERS
                and has_anthropic_shape(usage)
                and "prompt_tokens" not in usage
            )
        return has_anthropic_shape(usage) or (
            has_any_field(usage, ANTHROPIC_SDK_CREATION_FIELDS)
            and not has_reported_field(mapping_at(record, ("metrics",)), BEDROCK_USAGE_FIELDS)
            # A null SDK creation placeholder does not claim a Bedrock write row.
            and (
                has_reported_field(usage, ANTHROPIC_SDK_CREATION_FIELDS)
                or not has_reported_field(usage, BEDROCK_WRITE_FIELDS)
            )
        )

    def extract(self, record):
        return extract_anthropic(record)

    def conflict(self, record):
        return anthropic_counters(record)[1]


class OpenAICompatibleUsageAdapter(UsageSurfaceAdapter):
    """Labeled OpenAI-compatible vendor usage with documented inclusive cache fields."""

    shape = "openai-compatible"
    provider = "openai-compatible"
    semantics = "inclusive"

    def matches(self, record):
        provider = provider_name(record)
        if provider not in OPENAI_COMPATIBLE_INCLUSIVE_PROVIDERS:
            return False
        usage = usage_object(record)
        if has_anthropic_shape(usage) and "prompt_tokens" not in usage:
            return False
        if not ("prompt_tokens" in usage or "input_tokens" in usage):
            return False
        # A labeled vendor record without any cached-token field is "not
        # observed", not a measured zero; leave it ambiguous.
        details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details")
        return has_any_field(usage, OPENAI_COMPATIBLE_CACHED_NAMES) or has_any_field(
            details, OPENAI_COMPATIBLE_CACHED_NAMES
        )

    def extract(self, record):
        return extract_openai(record)


class BedrockUsageAdapter(UsageSurfaceAdapter):
    shape = "bedrock"
    provider = "bedrock"
    semantics = "additive"

    def matches(self, record):
        provider = provider_name(record)
        if provider:
            return provider == self.provider
        # Shared read/input names alone do not prove Bedrock; a write does.
        return has_bedrock_usage_fields(mapping_at(record, ("metrics",))) or (
            has_any_field(usage_object(record), BEDROCK_WRITE_FIELDS)
        )

    def extract(self, record):
        return extract_bedrock(record)

    def conflict(self, record):
        # Metrics keep precedence but must not silently drop SDK creation in usage.
        envelopes = (bedrock_usage_envelope(record)[0], usage_object(record))
        return any(
            has_reported_field(item, ANTHROPIC_SDK_CREATION_FIELDS) for item in envelopes
        )


class GeminiInteractionsUsageAdapter(UsageSurfaceAdapter):
    shape = "gemini-interactions"
    provider = "gemini"
    semantics = "inclusive"

    def matches(self, record):
        usage, _ = gemini_interactions_usage_envelope(record)
        if not usage:
            return False
        provider = provider_name(record)
        if provider:
            return provider == self.provider
        if mapping_at(record, ("metadata", "total_usage")) or mapping_at(
            record, ("metadata", "totalUsage")
        ):
            return True
        if has_any_field(usage, GEMINI_INTERACTIONS_REQUEST_TOTAL_FIELDS):
            return True
        return (
            record.get("object") == "interaction"
            if isinstance(record, dict)
            else False
        )

    def extract(self, record):
        return extract_gemini_interactions(record)


class GeminiGenerateContentUsageAdapter(UsageSurfaceAdapter):
    shape = "gemini-generate-content"
    provider = "gemini"
    semantics = "inclusive"

    def matches(self, record):
        provider = provider_name(record)
        if provider and provider != self.provider:
            return False
        return bool(gemini_generate_content_usage_envelope(record)[0])

    def extract(self, record):
        return extract_gemini_generate_content(record)


class UnknownUsageAdapter(UsageSurfaceAdapter):
    def matches(self, record):
        return True


USAGE_SURFACE_ADAPTERS = (
    OpenAIUsageAdapter(),
    AnthropicUsageAdapter(),
    OpenAICompatibleUsageAdapter(),
    BedrockUsageAdapter(),
    GeminiInteractionsUsageAdapter(),
    GeminiGenerateContentUsageAdapter(),
    UnknownUsageAdapter(),
)


def usage_adapter_for(record):
    return next(adapter for adapter in USAGE_SURFACE_ADAPTERS if adapter.matches(record))


def infer_shape(record):
    return usage_adapter_for(record).shape


def infer_provider(record):
    provider = record.get("provider") if isinstance(record, dict) else None
    if isinstance(provider, str) and provider:
        return provider
    return usage_adapter_for(record).provider


def qwen_chat_write_alias(adapter, record, source_fields):
    """Qwen4 Chat documents both nested write spellings as equal aliases."""
    return (
        isinstance(adapter, OpenAICompatibleUsageAdapter)
        and provider_name(record) in ("qwen", "dashscope", "alibaba")
        and source_fields["input_tokens"] == "usage.prompt_tokens"
        and all(
            source_fields[field] == "usage.prompt_tokens_details." + field
            for field in ("cache_write_tokens", "cache_creation_input_tokens")
        )
    )


def inclusive_aggregates(row):
    """Return the derived inclusive totals that must fit inside the input total."""
    benefit, write_total = row["cache_benefit_tokens"], row["cache_write_total_tokens"]
    return (
        ("cache_benefit_tokens", benefit),
        ("cache_write_total_tokens", write_total),
        ("cache_accounted_input_tokens", benefit + write_total),
    )


def inclusive_violations(row):
    """Return inclusive cache fields that cannot fit inside the input total.

    A single raw component that alone exceeds the input total is the clearer
    evidence, so aggregates are only reported when every component fits and the
    sum still contradicts the reported input.
    """
    individual = [
        field
        for field in INCLUSIVE_CACHE_COMPONENTS
        if row[field] > row["input_tokens"]
    ]
    if individual:
        return individual
    for field, value in inclusive_aggregates(row):
        if value > row["input_tokens"]:
            return [field]
    return []


def denominator_status(row, semantics, total_input_tokens):
    if semantics == "inclusive" and inclusive_violations(row):
        return "invalid"
    if semantics == "ambiguous" or not row["input_tokens_observed"]:
        return "ambiguous"
    if total_input_tokens <= 0:
        return "ambiguous"
    return "valid"


def aggregate_denominator_status(statuses):
    for status in DENOMINATOR_PRECEDENCE:
        if status in statuses:
            return status
    return "ambiguous"


def normalization_warnings(adapter, row, semantics, index):
    warnings = []
    if semantics == "ambiguous":
        warnings.append(
            {
                "code": "AMBIGUOUS_ACCOUNTING_SEMANTICS",
                "index": index,
                "message": (
                    "wrapper usage fields do not prove whether cache tokens are "
                    "inclusive or additive; reported input total was preserved"
                ),
            }
        )
    openai_violations = (
        [
            field
            for field in ("cached_tokens", "cache_write_tokens")
            if row[field] > row["input_tokens"]
        ]
        if adapter.shape == "openai"
        else []
    )
    for field in openai_violations:
        warnings.append(
            {
                "code": "OPENAI_CACHE_BREAKDOWN_EXCEEDS_INPUT",
                "index": index,
                "field": field,
                "message": (
                    f"OpenAI {field} exceeds the endpoint input token total"
                ),
            }
        )
    if semantics == "inclusive" and not openai_violations:
        for field in inclusive_violations(row):
            warnings.append(
                {
                    "code": "INCLUSIVE_CACHE_BREAKDOWN_EXCEEDS_INPUT",
                    "index": index,
                    "field": field,
                    "message": (
                        f"{field} exceeds the inclusive input token total"
                    ),
                }
            )
    return warnings


def normalize_record(record, accounting_mode=None, index=None):
    adapter = usage_adapter_for(record)
    row, source_fields = adapter.extract(record)
    semantics = (
        accounting_mode
        if adapter.semantics == "ambiguous" and accounting_mode
        else adapter.semantics
    )
    writes = row["cache_write_tokens"], row["cache_creation_input_tokens"]
    alias = qwen_chat_write_alias(adapter, record, source_fields)
    mismatch = alias and writes[0] != writes[1]
    conflict = adapter.conflict(record)
    row["cache_benefit_tokens"] = row["cached_tokens"] + row["cache_read_input_tokens"]
    row["cache_write_total_tokens"] = writes[0] if alias and not mismatch else sum(writes)
    total_input_tokens = row["input_tokens"]
    if semantics == "additive":
        total_input_tokens += row["cache_benefit_tokens"] + row["cache_write_total_tokens"]
    warnings = normalization_warnings(adapter, row, semantics, index)
    if mismatch:
        message = "Qwen Chat cache write aliases differ"
        warnings.append(
            {"code": "QWEN_CACHE_WRITE_ALIAS_MISMATCH", "index": index, "message": message}
        )
    if conflict:
        message = (
            "Anthropic SDK usage counters are malformed, disagree, "
            "or mix with Bedrock or OpenAI cache envelopes"
        )
        warnings.append(
            {"code": "ANTHROPIC_SDK_USAGE_CONFLICT", "index": index, "message": message}
        )
    row.update(
        {
            "total_input_tokens": total_input_tokens,
            "accounting_semantics": semantics,
            "source_fields": source_fields,
            "denominator_status": "invalid"
            if mismatch or conflict
            else denominator_status(row, semantics, total_input_tokens),
            "warnings": warnings,
        }
    )
    return row


def metadata_value(record, name):
    if not isinstance(record, dict):
        return None
    value = record.get(name)
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return value
    return None


def normalize_event(record, index, accounting_mode=None):
    row = normalize_record(record, accounting_mode=accounting_mode, index=index)
    return {
        "schema_version": SCHEMA_VERSION,
        "index": index,
        "provider": infer_provider(record),
        "model": metadata_value(record, "model"),
        "route": metadata_value(record, "route"),
        "request_id": metadata_value(record, "request_id"),
        "prefix_hash": metadata_value(record, "prefix_hash"),
        **row,
    }


def normalized_events(records, accounting_mode=None):
    return [
        normalize_event(record, index, accounting_mode=accounting_mode)
        for index, record in enumerate(records)
    ]


def read_json_records(path):
    text = Path(path).read_text().strip()
    if not text:
        return []
    if path.suffix.lower() == ".jsonl":
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    data = json.loads(text)
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        return data["data"]
    return [data]


def read_csv_records(path):
    with Path(path).open(newline="") as handle:
        reader = csv.DictReader(handle)
        records = list(reader)
    if not records:
        return records
    # A fixed header with SDK creation columns, or snake cache columns beside
    # SDK/Bedrock counters, may carry every provider's optional counters;
    # there a blank or whitespace-only cell is an absent counter.
    columns = set(reader.fieldnames)
    other = {name for field in ANTHROPIC_FIELDS for name in anthropic_aliases(field)[1:]}
    other.update(BEDROCK_WRITE_FIELDS)
    mixed = columns & set(ANTHROPIC_SHAPE_FIELDS) and columns & other
    wide = mixed or columns & set(ANTHROPIC_SDK_CREATION_FIELDS)
    if not (wide or columns & other):
        return records
    counters = {name for field in ANTHROPIC_FIELDS for name in anthropic_aliases(field)}
    counters.update(BEDROCK_USAGE_FIELDS)
    # Shared-casing columns: explicit Anthropic rows treat blank cells as absent.
    return [
        {key: value for key, value in record.items()
         if key not in counters or (value or "").strip()}
        if wide or provider_name(record) == "anthropic" else record
        for record in records
    ]


def read_records(path):
    suffix = Path(path).suffix.lower()
    if suffix == ".csv":
        return read_csv_records(Path(path))
    return read_json_records(Path(path))


def ratio(numerator, denominator, empty=None):
    return round(numerator / denominator, 4) if denominator else empty


def summarize(records, accounting_mode=None):
    normalized = normalized_events(records, accounting_mode)
    totals = {"records": len(normalized)}
    for field in (
        "input_tokens",
        "cached_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
        "cache_write_tokens",
        "cache_write_total_tokens",
        "cache_benefit_tokens",
        "total_input_tokens",
        "output_tokens",
    ):
        totals[field] = sum(row[field] for row in normalized)
    totals["warnings"] = [warning for row in normalized for warning in row["warnings"]]
    totals["denominator_status"] = aggregate_denominator_status(
        {row["denominator_status"] for row in normalized}
    )
    semantics = {row["accounting_semantics"] for row in normalized}
    totals["accounting_semantics"] = (
        next(iter(semantics)) if len(semantics) == 1 else "mixed" if semantics else "unknown"
    )
    benefit, total_input = totals["cache_benefit_tokens"], totals["total_input_tokens"]
    totals["cache_hit_ratio"] = ratio(benefit, total_input, 0)
    observed = sum(row["cache_read_observed"] for row in normalized)
    totals["cache_read_observed_records"] = observed
    totals["measured_cache_hit_ratio"] = (
        totals["cache_hit_ratio"]
        if observed == len(normalized) and totals["denominator_status"] == "valid"
        else None
    )
    totals["cache_write_read_ratio"] = ratio(totals["cache_write_total_tokens"], benefit)
    totals["output_share"] = ratio(
        totals["output_tokens"], total_input + totals["output_tokens"], 0
    )
    return totals


def main(argv=None):
    parser = argparse.ArgumentParser(description="Analyze LLM prompt-cache usage logs.")
    parser.add_argument(
        "--jsonl-normalized",
        action="store_true",
        help="Emit one canonical usage event per input record as JSONL.",
    )
    parser.add_argument(
        "--accounting-mode",
        choices=("inclusive", "additive"),
        help="Resolve otherwise ambiguous wrapper cache-token accounting.",
    )
    parser.add_argument("path", help="JSON, JSONL, or CSV usage log")
    args = parser.parse_args(argv)
    try:
        records = read_records(Path(args.path))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, csv.Error) as exc:
        print(f"could not read usage log: {exc}", file=sys.stderr)
        return 2
    if args.jsonl_normalized:
        for event in normalized_events(records, accounting_mode=args.accounting_mode):
            print(json.dumps(event, ensure_ascii=False, sort_keys=True))
        return 0
    print(
        json.dumps(
            summarize(records, accounting_mode=args.accounting_mode),
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

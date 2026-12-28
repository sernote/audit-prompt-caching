import csv
import importlib.util
import json
import math
import re
import subprocess
import sys
import tempfile
import time
import unittest
from fractions import Fraction
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "audit-prompt-caching" / "scripts"
FIXTURES = ROOT / "fixtures"

# plugin-eval 0.1.2 reports static token estimates as len(text) / 4. Mirroring
# that arithmetic keeps the budget guardrails in-suite without shelling out to
# plugin-eval, which is not a repository test dependency.
# plugin-eval measures the parsed description value, not its YAML source slice.
# The former 0.85 character heuristic was retired: the required complete
# provider/vLLM trigger surface plus lexical separators cannot fit that ratio.
PLUGIN_EVAL_TRIGGER_TOKEN_BUDGET = 147
# The optional normalized-routing helper hook added 53 estimated tokens to the
# 6341 baseline; the AP-15 effort-continuity trigger, playbook, and linter
# description add 282 more. Provider guidance and the Routing Outcome Gate are
# preserved.
# Collection lifecycle tracing and the source-mechanism evidence boundary add
# 490 chars on current main: 26799 -> 27289, or 6700 -> 6823 estimated tokens.
# The Fable/Plugin Eval review consolidates repeated applicability, reference
# selection and vLLM checks: 6823 -> 5526 invoked tokens.
PLUGIN_EVAL_SKILL_TOKEN_BASELINE = 5526
# Remeasured corpus after the Claude 5 family / GPT-6 Astra effort-continuity
# references, AP-15 rule, linter branch, and evals 34-36.
# Includes executable/eval source, not just references loaded by an agent.
# The symlink-containment fix adds descriptor-anchored file reads; remeasured
# at 78,471 tokens, including vendor references and the labeled
# OpenAI-compatible usage adapter.
# Direct gpt-6.1-sol cache contract (OpenAI snapshot, economics row and rounding
# caveat, AP-15 fix and playbook list, linter allowlist, prewarm ROI and
# Responses-only configuration_update phrasing, Chat messages linter blind
# spot) remeasured on top of that: 78471 -> 78941 (+470; 313883 -> 315763 chars).
# The Bedrock GPT-6.1 Sol exact-model exception remeasured on top of that:
# 78941 -> 79460 (+519; 315763 -> 317838 chars).
# The claude-sonnet-5-5 contract (Anthropic snapshot, AP-15 rule and playbook,
# linter between_tools fixed-effort check) remeasured on top of that:
# 79460 -> 80787 (+1327; 317838 -> 323146 chars).
# The Mastra core 1.72.0 retry-feedback, tool-search activation, and OM
# resource-scope contracts plus evals 38-40 (+8065 chars against the common
# 79460 baseline) remeasured as the full merged corpus on top of that:
# 80787 -> 82803 (+2016; 323146 -> 331211 chars). The per-file rounded sum
# for the same corpus is 82816; this ceiling uses the aggregate estimate.
# PR36's verified-rate economics/Azure guidance and generic evals 41-44 (its
# earlier branch-only Azure GPT-6.1 Sol price exception and evals 38-39 were
# dropped, not merged) remeasured as the full merged corpus on top of main:
# 82803 -> 84304 (+1501; 331211 -> 337216 chars). The per-file rounded sum
# for the same corpus is 84318; this ceiling uses the aggregate estimate.
# The Chinese-platform Moonshot paid-write/TTL contract (moonshot.md +7727
# chars, corrected eval 37 plus evals 45-46 +3090 chars) remeasured as the
# full corpus on top of that: 84304 -> 87009 (+2705; 337216 -> 348033 chars).
# The per-file rounded sum for the same corpus is 87022; this ceiling uses the
# aggregate estimate.
# The vLLM v0.30.0/v0.31.0 cache_salt/LoRA extra-key namespace contract
# (vllm.md +5519 chars, observability.md +1372, evals 47-48 +2437) remeasured
# as the full corpus on top of that: 87009 -> 89341 (+2332; 348033 -> 357361
# chars). The per-file rounded sum for the same corpus is 89355; this ceiling
# uses the aggregate estimate.
# The Bedrock GPT-6.1 Sol correction (implicit/explicit surfaces, Converse
# cachePoint exclusion, input_text/text placement, global. profile, pricebook
# removal, 30m minimum-retention gap wording; bedrock.md +1204 chars, evals
# 49-50 +3348 chars), merged onto that main, remeasured as the full merged
# corpus: 89341 -> 90479 (+1138; 357361 -> 361913 chars).
# The per-file rounded sum for the same corpus is 90493; this ceiling uses the
# aggregate estimate.
# The Agent Platform project-number cache isolation boundary and passive
# within-project application-scope checks, with findings gated on a concrete
# boundary violation, an unknown-recipient-scope control-gap case, and an
# authorized-sharing control (gemini.md +3516 chars, evals 51-52 +5503 chars),
# remeasured as the full corpus on top of that: 90479 -> 92733 (+2254;
# 361913 -> 370932 chars). The per-file rounded sum for the same corpus is
# 92747; this ceiling uses the aggregate estimate.
# The vLLM v0.30.0/v0.31.0 P/D cached-token accounting contract (vllm.md +5837
# chars, observability.md +447, evals 53-54 +4042), merged onto that main,
# remeasured as the full merged corpus: 92733 -> 95315 (+2582; 370932 ->
# 381258 chars). The per-file rounded sum for the same corpus is 95329; this
# ceiling uses the aggregate estimate.
# Current main's Bedrock wording adjustment reduced the corpus to 381183
# chars (95296 estimated tokens). Collection lifecycle guidance adds 1179
# chars: 381183 -> 382362, or 95296 -> 95591 (+295), aggregate estimate.
# The AP-15 configuration_update text.format repair (layout_linter.py +272,
# openai.md +127 chars), remeasured as the full corpus on current main:
# 382361 -> 382760 chars, or 95591 -> 95690 (+99), aggregate estimate.
# Measured across the portable files after adding read coverage, a bounded
# prefix comparison, grouped locator output and the missing-telemetry eval.
# Anthropic SDK usage-field placeholder/malformed-counter guards remeasured on
# top of that: 97805 -> 98320 (+515; 391220 -> 393278 chars).
PLUGIN_EVAL_DEFERRED_TOKEN_CEILING = 98320
# Future wording changes must remeasure and update this ceiling; include the
# before/after measurements in the PR description without compressing guidance.
BASELINE_DESCRIPTION_CHARS = 679


def estimated_plugin_eval_tokens(text):
    return math.ceil(len(text) / 4)


def run_script(script_name, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script_name), *map(str, args)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )


def load_jsonl(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def lint_payload(payload):
    """Run layout_linter.py on a temporary JSON payload; return (status, output)."""
    with tempfile.TemporaryDirectory() as tmp:
        request_path = Path(tmp) / "request.json"
        request_path.write_text(json.dumps(payload))
        result = run_script("layout_linter.py", request_path)
    return result.returncode, json.loads(result.stdout)


def gpt61_sol_payload(surface="responses", **overrides):
    """Direct gpt-6.1-sol request with one explicit marker on a stable block."""
    block_type = "input_text" if surface == "responses" else "text"
    stable = {
        "role": "developer",
        "content": [
            {
                "type": block_type,
                "text": "Stable shared policy",
                "prompt_cache_breakpoint": {"mode": "explicit"},
            }
        ],
    }
    payload = {
        "model": "gpt-6.1-sol",
        "prompt_cache_options": {"mode": "explicit", "ttl": "30m"},
    }
    if surface == "responses":
        payload["reasoning"] = {"effort": "medium"}
        payload["input"] = [stable, {"role": "user", "content": "Question"}]
    else:
        payload["reasoning_effort"] = "medium"
        payload["messages"] = [stable, {"role": "user", "content": "Question"}]
    payload.update(overrides)
    return payload


def configuration_update_payload(item, model="gpt-6.1-sol", **reasoning):
    """Responses follow-up turn whose first input item is ``item``."""
    return {
        "model": model,
        "reasoning": {"effort": "medium", **reasoning},
        "previous_response_id": "resp_123",
        "input": [item, {"role": "user", "content": "Include the evidence."}],
    }


# openai-python v3.42.0 (commit bd61e84) README/helpers example: a strict
# JSON-schema output format sent as configuration_update.text.format.
ANSWER_WITH_EVIDENCE_FORMAT = {
    "type": "json_schema",
    "name": "AnswerWithEvidence",
    "schema": {
        "type": "object",
        "properties": {
            "answer": {"type": "string"},
            "evidence": {"type": "string"},
        },
        "required": ["answer", "evidence"],
        "additionalProperties": False,
    },
    "strict": True,
}


def claude_effort_payload(levels, thinking=None, effort=None, model="claude-sonnet-5-5"):
    """Claude request with effort-only system messages; None omits a field."""
    payload = {
        "model": model,
        "messages": [
            {"role": "user", "content": "Plan the migration."},
            {"role": "assistant", "content": "Three steps."},
            *(
                {"role": "system", "content": [], "output_config": {"effort": level}}
                for level in levels
            ),
            {"role": "user", "content": "Summarize it."},
        ],
    }
    if thinking is not None:
        payload["thinking"] = {"type": thinking}
    if effort is not None:
        payload["output_config"] = {"effort": effort}
    return payload


def load_script_module(script_name):
    """Import a script for module-level assertions without writing bytecode."""
    path = SCRIPTS / script_name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def parse_markdown_table(text, header):
    """Parse one pipe table by its exact header using only the stdlib."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line.strip() != header:
            continue
        headers = [cell.strip() for cell in line.strip().strip("|").split("|")]
        rows = []
        for row_line in lines[index + 2 :]:
            if not row_line.strip().startswith("|"):
                break
            values = [cell.strip() for cell in row_line.strip().strip("|").split("|")]
            if len(values) != len(headers):
                break
            rows.append(dict(zip(headers, values)))
        return rows
    raise AssertionError(f"missing Markdown table header: {header}")


def extract_markdown_section(text, heading):
    """Return one level-two Markdown section without unrelated sections."""
    pattern = rf"^## {re.escape(heading)}\s*$"
    match = re.search(pattern, text, re.MULTILINE)
    if match is None:
        raise AssertionError(f"missing Markdown section: {heading}")
    body_start = match.end()
    next_heading = re.search(r"^## (?!#)", text[body_start:], re.MULTILINE)
    body_end = body_start + next_heading.start() if next_heading else len(text)
    return text[body_start:body_end]


class PromptCacheScriptsTest(unittest.TestCase):
    def test_fixture_pack_is_valid(self):
        expected_paths = [
            FIXTURES / "openai" / "repeated_prefix_usage.jsonl",
            FIXTURES / "anthropic" / "cache_control_usage.jsonl",
            FIXTURES / "bedrock" / "checkpoint_usage.jsonl",
            FIXTURES / "openrouter" / "routing_usage.jsonl",
            FIXTURES / "vllm" / "apc_deployment.json",
            FIXTURES / "expected" / "usage_summary_openai.json",
            FIXTURES / "expected" / "report_openai.md",
        ]
        for path in expected_paths:
            self.assertTrue(path.exists(), f"missing fixture: {path}")

        openai_records = load_jsonl(FIXTURES / "openai" / "repeated_prefix_usage.jsonl")
        self.assertEqual(len(openai_records), 3)
        self.assertEqual(openai_records[0]["provider"], "openai")
        self.assertIn(
            "cached_tokens",
            openai_records[1]["usage"]["input_tokens_details"],
        )

        anthropic_records = load_jsonl(
            FIXTURES / "anthropic" / "cache_control_usage.jsonl"
        )
        self.assertEqual(anthropic_records[0]["provider"], "anthropic")
        self.assertIn("cache_creation_input_tokens", anthropic_records[0]["usage"])
        self.assertIn("cache_read_input_tokens", anthropic_records[1]["usage"])

        bedrock_records = load_jsonl(FIXTURES / "bedrock" / "checkpoint_usage.jsonl")
        self.assertEqual(bedrock_records[0]["provider"], "bedrock")
        self.assertIn("CacheWriteInputTokens", bedrock_records[0]["metrics"])
        self.assertIn("CacheReadInputTokens", bedrock_records[1]["metrics"])

        openrouter_records = load_jsonl(FIXTURES / "openrouter" / "routing_usage.jsonl")
        self.assertEqual(openrouter_records[0]["provider"], "openrouter")
        self.assertIn("cache_write_tokens", openrouter_records[0]["usage"])
        self.assertIn("route", openrouter_records[0])

        vllm_fixture = json.loads((FIXTURES / "vllm" / "apc_deployment.json").read_text())
        self.assertEqual(vllm_fixture["engine"], "vllm")
        self.assertTrue(vllm_fixture["prefix_caching_enabled"])

        expected_summary = json.loads(
            (FIXTURES / "expected" / "usage_summary_openai.json").read_text()
        )
        actual_summary = json.loads(
            run_script(
                "analyze_usage_logs.py",
                FIXTURES / "openai" / "repeated_prefix_usage.jsonl",
            ).stdout
        )
        self.assertEqual(actual_summary, expected_summary)
        self.assertIn(
            "# Prompt Cache Audit",
            (FIXTURES / "expected" / "report_openai.md").read_text(),
        )

    def test_prefix_stability_check_reports_first_json_difference(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            first = tmp_path / "first.json"
            second = tmp_path / "second.json"
            first.write_text(
                json.dumps(
                    {
                        "system": "Stable instructions",
                        "tools": [{"name": "lookup"}, {"name": "write"}],
                        "input": "Question A",
                    }
                )
            )
            second.write_text(
                json.dumps(
                    {
                        "system": "Stable instructions",
                        "tools": [{"name": "write"}, {"name": "lookup"}],
                        "input": "Question B",
                    }
                )
            )

            result = run_script("prefix_stability_check.py", first, second)

            self.assertEqual(result.returncode, 1)
            self.assertIn("stable_prefix_bytes", result.stdout)
            self.assertIn("first_difference", result.stdout)
            self.assertIn("tools", result.stdout)

    def test_prefix_stability_check_preserves_raw_json_key_order_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            first = tmp_path / "first.json"
            second = tmp_path / "second.json"
            first.write_text('{"schema":{"type":"object","properties":{"a":{"type":"string"}}}}')
            second.write_text('{"schema":{"properties":{"a":{"type":"string"}},"type":"object"}}')

            result = run_script("prefix_stability_check.py", first, second)

            self.assertEqual(result.returncode, 1)
            output = json.loads(result.stdout.split("\n\n", 1)[0])
            self.assertFalse(output["stable"])
            self.assertIn("byte_offset", output["first_difference"])

    def test_prefix_check_reports_wire_byte_offset_and_raw_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            first, second = (Path(tmp) / name for name in ("one", "two"))
            prefix = '{"z":"é","request_id":"'
            first.write_text(prefix + 'ñ","a":0}')
            second.write_text(prefix + 'ò","a":0}')
            result = run_script("prefix_stability_check.py", "--json", first, second)
            report = json.loads(result.stdout)
            self.assertEqual(result.returncode, 1)
            # ñ and ò share the first byte of their UTF-8 encoding.
            offset = len(prefix.encode()) + 1
            self.assertEqual(report["stable_prefix_bytes"], offset)
            self.assertEqual(report["first_difference"]["byte_offset"], offset)
            self.assertEqual(report["first_difference"]["near"], "request_id")
            self.assertTrue(report["first_difference"]["first_char"].startswith("ñ"))
            self.assertTrue(report["first_difference"]["second_char"].startswith("ò"))

    def test_prefix_check_accepts_only_a_complete_declared_region(self):
        with tempfile.TemporaryDirectory() as tmp:
            first, second = (Path(tmp) / name for name in ("one", "two"))
            first.write_bytes(b"policy\r\nquestion A")
            second.write_bytes(b"policy\r\nquestion B")

            def compare(size):
                return run_script("prefix_stability_check.py", "--json", "--prefix-bytes", size, first, second)

            matched = compare(8)
            self.assertEqual(matched.returncode, 0, matched.stderr)
            self.assertEqual(json.loads(matched.stdout)["stable_prefix_bytes"], 8)
            second.write_bytes(b"policy\nquestion B")
            self.assertEqual(compare(8).returncode, 1)
            second.write_bytes(b"policy")
            self.assertEqual(compare(8).returncode, 2)
            self.assertEqual(compare(0).returncode, 2)

    def test_locator_summary_keeps_counts_and_first_locations(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "calls.py").write_text("import openai\n" * 40)
            full = json.loads(run_script("extract_llm_calls.py", tmp).stdout)
            run = run_script("extract_llm_calls.py", "--summary", tmp)
            self.assertEqual(run.returncode, 0, run.stderr)
            compact = json.loads(run.stdout)
            for field in ("matches", "providers", "files_scanned", "source_snippet_policy"):
                self.assertEqual(compact[field], full[field])
            self.assertEqual(compact["locations"], [
                {"path": "calls.py", "provider": "openai", "first_line": 1, "matches": 40}
            ])
            self.assertNotIn("findings", compact)
            self.assertLess(len(run.stdout), 1024)

    def test_prefix_stability_check_can_canonicalize_json_when_requested(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            first = tmp_path / "first.json"
            second = tmp_path / "second.json"
            first.write_text('{"schema":{"type":"object","properties":{"a":{"type":"string"}}}}')
            second.write_text('{"schema":{"properties":{"a":{"type":"string"}},"type":"object"}}')

            result = run_script(
                "prefix_stability_check.py",
                "--canonical-json",
                first,
                second,
            )

            self.assertEqual(result.returncode, 0)
            output = json.loads(result.stdout)
            self.assertTrue(output["stable"])

    def test_analyze_usage_logs_summarizes_openai_and_anthropic_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            log_path = tmp_path / "usage.jsonl"
            records = [
                {
                    "usage": {
                        "input_tokens": 2000,
                        "input_tokens_details": {"cached_tokens": 1500},
                        "output_tokens": 250,
                    }
                },
                {
                    "usage": {
                        "input_tokens": 500,
                        "cache_read_input_tokens": 300,
                        "cache_creation_input_tokens": 100,
                        "output_tokens": 50,
                    }
                },
            ]
            log_path.write_text("\n".join(json.dumps(record) for record in records))

            result = run_script("analyze_usage_logs.py", log_path)

            self.assertEqual(result.returncode, 0)
            output = json.loads(result.stdout)
            self.assertEqual(output["records"], 2)
            self.assertEqual(output["input_tokens"], 2500)
            self.assertEqual(output["total_input_tokens"], 2900)
            self.assertEqual(output["cached_tokens"], 1500)
            self.assertEqual(output["cache_read_input_tokens"], 300)
            self.assertEqual(output["cache_creation_input_tokens"], 100)
            self.assertEqual(output["cache_hit_ratio"], 0.6207)

    def test_analyze_usage_logs_can_emit_normalized_jsonl_events(self):
        result = run_script(
            "analyze_usage_logs.py",
            "--jsonl-normalized",
            FIXTURES / "openai" / "repeated_prefix_usage.jsonl",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        events = [
            json.loads(line)
            for line in result.stdout.splitlines()
            if line.strip()
        ]
        self.assertEqual(len(events), 3)
        self.assertEqual(events[0]["provider"], "openai")
        self.assertEqual(events[0]["model"], "gpt-5.4")
        self.assertEqual(events[0]["route"], "responses-api")
        self.assertEqual(events[0]["input_tokens"], 5200)
        self.assertEqual(events[0]["cache_read_input_tokens"], 0)
        self.assertEqual(events[0]["cache_creation_input_tokens"], 0)
        self.assertEqual(events[1]["cache_benefit_tokens"], 4600)
        self.assertEqual(events[1]["total_input_tokens"], 5200)
        self.assertEqual(events[2]["output_tokens"], 405)
        self.assertEqual(events[0]["schema_version"], 1)
        self.assertEqual(
            events[0]["source_fields"],
            {
                "input_tokens": "usage.input_tokens",
                "cached_tokens": "usage.input_tokens_details.cached_tokens",
                "cache_read_input_tokens": None,
                "cache_creation_input_tokens": None,
                "cache_write_tokens": None,
                "output_tokens": "usage.output_tokens",
            },
        )
        self.assertEqual(events[0]["denominator_status"], "valid")

    def test_analyze_usage_logs_uses_full_anthropic_denominator(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            log_path = tmp_path / "anthropic.jsonl"
            record = {
                "usage": {
                    "input_tokens": 500,
                    "cache_read_input_tokens": 300,
                    "cache_creation_input_tokens": 200,
                    "output_tokens": 50,
                }
            }
            log_path.write_text(json.dumps(record))

            result = run_script("analyze_usage_logs.py", log_path)

            self.assertEqual(result.returncode, 0)
            output = json.loads(result.stdout)
            self.assertEqual(output["input_tokens"], 500)
            self.assertEqual(output["total_input_tokens"], 1000)
            self.assertEqual(output["cache_hit_ratio"], 0.3)

    def test_analyze_usage_logs_reads_csv_usage_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            log_path = tmp_path / "usage.csv"
            with log_path.open("w", newline="") as handle:
                writer = csv.DictWriter(
                    handle,
                    fieldnames=["input_tokens", "cached_tokens", "output_tokens"],
                )
                writer.writeheader()
                writer.writerow(
                    {
                        "input_tokens": "1000",
                        "cached_tokens": "600",
                        "output_tokens": "100",
                    }
                )
                writer.writerow(
                    {
                        "input_tokens": "1000",
                        "cached_tokens": "800",
                        "output_tokens": "100",
                    }
                )

            result = run_script("analyze_usage_logs.py", log_path)

            self.assertEqual(result.returncode, 0)
            output = json.loads(result.stdout)
            self.assertEqual(output["records"], 2)
            self.assertEqual(output["input_tokens"], 2000)
            self.assertEqual(output["cached_tokens"], 1400)
            self.assertEqual(output["cache_hit_ratio"], 0.7)

    def test_analyze_usage_logs_does_not_double_count_bedrock_cache_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            log_path = tmp_path / "bedrock.jsonl"
            record = {
                "metrics": {
                    "InputTokens": 1000,
                    "CacheReadInputTokens": 400,
                    "CacheWriteInputTokens": 200,
                    "OutputTokens": 100,
                }
            }
            log_path.write_text(json.dumps(record))

            result = run_script("analyze_usage_logs.py", log_path)

            self.assertEqual(result.returncode, 0)
            output = json.loads(result.stdout)
            self.assertEqual(output["cached_tokens"], 0)
            self.assertEqual(output["cache_read_input_tokens"], 400)
            self.assertEqual(output["total_input_tokens"], 1600)
            self.assertEqual(output["cache_hit_ratio"], 0.25)

    def test_analyze_usage_logs_reads_bedrock_converse_lower_camel_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "bedrock-converse.json"
            log_path.write_text(
                json.dumps(
                    {
                        "provider": "bedrock",
                        "metrics": {"latencyMs": 42},
                        "usage": {
                            "inputTokens": 1000,
                            "cacheReadInputTokens": 400,
                            "cacheWriteInputTokens": 200,
                            "outputTokens": 100,
                        },
                    }
                )
            )

            result = run_script("analyze_usage_logs.py", log_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["input_tokens"], 1000)
        self.assertEqual(output["cache_read_input_tokens"], 400)
        self.assertEqual(output["cache_creation_input_tokens"], 200)
        self.assertEqual(output["total_input_tokens"], 1600)
        self.assertEqual(output["accounting_semantics"], "additive")

    def test_analyze_usage_logs_inferrs_unlabeled_bedrock_converse_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "bedrock-converse-raw.json"
            log_path.write_text(
                json.dumps(
                    {
                        "usage": {
                            "inputTokens": 1000,
                            "cacheReadInputTokens": 400,
                            "cacheWriteInputTokens": 200,
                            "outputTokens": 100,
                        }
                    }
                )
            )

            result = run_script("analyze_usage_logs.py", log_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["input_tokens"], 1000)
        self.assertEqual(output["cache_read_input_tokens"], 400)
        self.assertEqual(output["cache_creation_input_tokens"], 200)
        self.assertEqual(output["total_input_tokens"], 1600)
        self.assertEqual(output["accounting_semantics"], "additive")
        self.assertEqual(output["warnings"], [])

    def test_analyze_usage_logs_reads_gemini_interactions_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "gemini-interactions.json"
            log_path.write_text(
                json.dumps(
                    {
                        "usage": {
                            "total_cached_tokens": 600,
                            "total_input_tokens": 1000,
                            "total_output_tokens": 100,
                        },
                    }
                )
            )

            result = run_script("analyze_usage_logs.py", log_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["input_tokens"], 1000)
        self.assertEqual(output["cached_tokens"], 600)
        self.assertEqual(output["output_tokens"], 100)
        self.assertEqual(output["total_input_tokens"], 1000)
        self.assertEqual(output["accounting_semantics"], "inclusive")
        self.assertEqual(output["warnings"], [])

    def test_analyze_usage_logs_accepts_gemini_interactions_cache_miss(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "gemini-interactions-miss.json"
            log_path.write_text(
                json.dumps(
                    {
                        "object": "interaction",
                        "usage": {
                            "total_cached_tokens": 0,
                            "total_input_tokens": 1000,
                            "total_output_tokens": 100,
                        },
                    }
                )
            )

            result = run_script("analyze_usage_logs.py", log_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["input_tokens"], 1000)
        self.assertEqual(output["cached_tokens"], 0)
        self.assertEqual(output["output_tokens"], 100)
        self.assertEqual(output["accounting_semantics"], "inclusive")
        self.assertEqual(output["warnings"], [])

    def test_analyze_usage_logs_reads_gemini_interactions_stream_total_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "gemini-interactions-stream.jsonl"
            log_path.write_text(
                json.dumps(
                    {
                        "event_type": "step.stop",
                        "metadata": {
                            "total_usage": {
                                "total_cached_tokens": 600,
                                "total_input_tokens": 1000,
                                "total_output_tokens": 100,
                            }
                        },
                    }
                )
            )

            result = run_script(
                "analyze_usage_logs.py", "--jsonl-normalized", log_path
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        event = json.loads(result.stdout)
        self.assertEqual(event["provider"], "gemini")
        self.assertEqual(event["input_tokens"], 1000)
        self.assertEqual(event["cached_tokens"], 600)
        self.assertEqual(event["output_tokens"], 100)
        self.assertEqual(event["total_input_tokens"], 1000)
        self.assertEqual(event["accounting_semantics"], "inclusive")
        self.assertEqual(event["warnings"], [])

    def test_analyze_usage_logs_preserves_gemini_generate_content_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "gemini-generate-content.json"
            log_path.write_text(
                json.dumps(
                    {
                        "provider": "gemini",
                        "usageMetadata": {
                            "promptTokenCount": 1000,
                            "cachedContentTokenCount": 600,
                            "candidatesTokenCount": 100,
                        },
                    }
                )
            )

            result = run_script("analyze_usage_logs.py", log_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["input_tokens"], 1000)
        self.assertEqual(output["cached_tokens"], 600)
        self.assertEqual(output["output_tokens"], 100)
        self.assertEqual(output["total_input_tokens"], 1000)
        self.assertEqual(output["accounting_semantics"], "inclusive")
        self.assertEqual(output["warnings"], [])

    def test_analyze_usage_logs_reads_flat_gemini_generate_content_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "gemini-generate-content-flat.json"
            log_path.write_text(
                json.dumps(
                    {
                        "provider": "gemini",
                        "prompt_token_count": 1000,
                        "cached_content_token_count": 600,
                        "candidates_token_count": 100,
                    }
                )
            )

            result = run_script("analyze_usage_logs.py", log_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["input_tokens"], 1000)
        self.assertEqual(output["cached_tokens"], 600)
        self.assertEqual(output["output_tokens"], 100)
        self.assertEqual(output["total_input_tokens"], 1000)
        self.assertEqual(output["accounting_semantics"], "inclusive")
        self.assertEqual(output["warnings"], [])

    def test_analyze_usage_logs_counts_openai_cache_writes_as_inclusive(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "usage.json"
            log_path.write_text(
                json.dumps(
                    {
                        "provider": "openai",
                        "usage": {
                            "input_tokens": 1000,
                            "input_tokens_details": {
                                "cached_tokens": 600,
                                "cache_write_tokens": 200,
                            },
                            "output_tokens": 50,
                        },
                    }
                )
            )

            result = run_script("analyze_usage_logs.py", log_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["total_input_tokens"], 1000)
        self.assertEqual(output["cache_benefit_tokens"], 600)
        self.assertEqual(output["cache_write_tokens"], 200)
        self.assertEqual(output["cache_write_total_tokens"], 200)
        self.assertEqual(output["accounting_semantics"], "inclusive")
        self.assertEqual(output["warnings"], [])

    def test_analyze_usage_logs_reads_openai_chat_usage_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "usage.json"
            log_path.write_text(
                json.dumps(
                    {
                        "provider": "openai",
                        "usage": {
                            "prompt_tokens": 1200,
                            "prompt_tokens_details": {
                                "cached_tokens": 700,
                                "cache_write_tokens": 300,
                            },
                            "completion_tokens": 80,
                        },
                    }
                )
            )

            result = run_script("analyze_usage_logs.py", log_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["input_tokens"], 1200)
        self.assertEqual(output["cached_tokens"], 700)
        self.assertEqual(output["cache_write_tokens"], 300)
        self.assertEqual(output["output_tokens"], 80)
        self.assertEqual(output["total_input_tokens"], 1200)

    def test_analyze_usage_logs_reads_flat_openai_cache_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "usage.json"
            log_path.write_text(
                json.dumps(
                    {
                        "provider": "openai",
                        "input_tokens": 1000,
                        "cached_tokens": 600,
                        "cache_write_tokens": 200,
                        "output_tokens": 50,
                    }
                )
            )

            result = run_script("analyze_usage_logs.py", log_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["cached_tokens"], 600)
        self.assertEqual(output["cache_write_tokens"], 200)
        self.assertEqual(output["total_input_tokens"], 1000)
        self.assertEqual(output["accounting_semantics"], "inclusive")

    def test_analyze_usage_logs_marks_wrapper_accounting_ambiguous(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "usage.json"
            log_path.write_text(
                json.dumps(
                    {
                        "provider": "openrouter",
                        "usage": {
                            "input_tokens": 1000,
                            "cached_tokens": 600,
                            "cache_write_tokens": 200,
                            "output_tokens": 50,
                        },
                    }
                )
            )

            default = run_script("analyze_usage_logs.py", log_path)
            additive = run_script(
                "analyze_usage_logs.py",
                "--accounting-mode",
                "additive",
                log_path,
            )

        self.assertEqual(default.returncode, 0, default.stderr)
        default_output = json.loads(default.stdout)
        self.assertEqual(default_output["total_input_tokens"], 1000)
        self.assertEqual(default_output["accounting_semantics"], "ambiguous")
        self.assertEqual(
            default_output["warnings"][0]["code"],
            "AMBIGUOUS_ACCOUNTING_SEMANTICS",
        )
        self.assertEqual(additive.returncode, 0, additive.stderr)
        additive_output = json.loads(additive.stdout)
        self.assertEqual(additive_output["total_input_tokens"], 1800)
        self.assertEqual(additive_output["accounting_semantics"], "additive")

    def test_analyze_usage_logs_warns_when_openai_breakdown_exceeds_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "usage.json"
            log_path.write_text(
                json.dumps(
                    {
                        "provider": "openai",
                        "usage": {
                            "input_tokens": 100,
                            "input_tokens_details": {"cache_write_tokens": 120},
                        },
                    }
                )
            )

            result = run_script("analyze_usage_logs.py", log_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["total_input_tokens"], 100)
        self.assertEqual(
            output["warnings"][0]["code"],
            "OPENAI_CACHE_BREAKDOWN_EXCEEDS_INPUT",
        )
        self.assertEqual(output["denominator_status"], "invalid")
        self.assertNotIn("schema_version", output)

    def normalized_event(self, record, *args, name="usage.json"):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / name
            log_path.write_text(json.dumps(record))
            result = run_script(
                "analyze_usage_logs.py", "--jsonl-normalized", *args, log_path
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_analyze_usage_logs_reports_openai_chat_usage_provenance(self):
        event = self.normalized_event(
            {
                "provider": "openai",
                "usage": {
                    "prompt_tokens": 1200,
                    "prompt_tokens_details": {
                        "cached_tokens": 700,
                        "cache_write_tokens": 300,
                    },
                    "completion_tokens": 80,
                },
            }
        )

        self.assertEqual(
            event["source_fields"],
            {
                "input_tokens": "usage.prompt_tokens",
                "cached_tokens": "usage.prompt_tokens_details.cached_tokens",
                "cache_read_input_tokens": None,
                "cache_creation_input_tokens": None,
                "cache_write_tokens": "usage.prompt_tokens_details.cache_write_tokens",
                "output_tokens": "usage.completion_tokens",
            },
        )
        self.assertEqual(event["denominator_status"], "valid")

    def test_analyze_usage_logs_reads_dashscope_openai_compatible_cache_creation(self):
        # DashScope/Qwen reports explicit-cache writes inside the OpenAI-shaped
        # prompt_tokens_details object; the total stays inclusive. The record is
        # deliberately unlabeled, so the generic OpenAI-shape adapter (reported
        # as provider "openai") handles it; labeled records are covered below.
        event = self.normalized_event(
            {
                "usage": {
                    "prompt_tokens": 2200,
                    "prompt_tokens_details": {
                        "cached_tokens": 0,
                        "cache_creation_input_tokens": 2156,
                    },
                    "completion_tokens": 40,
                },
            }
        )

        self.assertEqual(event["provider"], "openai")
        self.assertEqual(event["accounting_semantics"], "inclusive")
        self.assertEqual(
            event["source_fields"]["cache_creation_input_tokens"],
            "usage.prompt_tokens_details.cache_creation_input_tokens",
        )
        self.assertEqual(event["cache_creation_input_tokens"], 2156)
        self.assertEqual(event["denominator_status"], "valid")

    def test_analyze_usage_logs_treats_labeled_moonshot_chat_usage_as_inclusive(self):
        # Moonshot/Kimi Chat Completions report cached_tokens at the usage top
        # level and document it as a subset of prompt_tokens.
        event = self.normalized_event(
            {
                "provider": "moonshot",
                "model": "kimi-k2.6",
                "usage": {
                    "prompt_tokens": 3000,
                    "cached_tokens": 2560,
                    "completion_tokens": 50,
                },
            }
        )

        self.assertEqual(event["provider"], "moonshot")
        self.assertEqual(event["accounting_semantics"], "inclusive")
        self.assertEqual(event["source_fields"]["cached_tokens"], "usage.cached_tokens")
        self.assertEqual(event["total_input_tokens"], 3000)
        self.assertEqual(event["denominator_status"], "valid")
        self.assertEqual(event["warnings"], [])

    def test_analyze_usage_logs_keeps_unlabeled_top_level_cached_tokens_ambiguous(self):
        event = self.normalized_event(
            {
                "usage": {
                    "prompt_tokens": 3000,
                    "cached_tokens": 2560,
                    "completion_tokens": 50,
                },
            }
        )

        self.assertEqual(event["accounting_semantics"], "ambiguous")
        self.assertEqual(event["denominator_status"], "ambiguous")

    def test_analyze_usage_logs_routes_labeled_vendor_messages_usage_to_additive_adapter(self):
        # The same vendor's Anthropic-compatible Messages route reports
        # additive cache_read/cache_creation fields.
        event = self.normalized_event(
            {
                "provider": "moonshot",
                "usage": {
                    "input_tokens": 400,
                    "cache_read_input_tokens": 2560,
                    "cache_creation_input_tokens": 0,
                    "output_tokens": 50,
                },
            }
        )

        self.assertEqual(event["accounting_semantics"], "additive")
        self.assertEqual(event["total_input_tokens"], 2960)
        self.assertEqual(event["denominator_status"], "valid")

    def test_analyze_usage_logs_labeled_vendor_mixed_shape_keeps_openai_counts(self):
        # Some proxies emit top-level Anthropic fields next to prompt_tokens;
        # the OpenAI-shaped counts must win for a labeled vendor.
        event = self.normalized_event(
            {
                "provider": "minimax",
                "usage": {
                    "prompt_tokens": 1000,
                    "prompt_tokens_details": {"cached_tokens": 800},
                    "cache_creation_input_tokens": 0,
                    "completion_tokens": 10,
                },
            }
        )

        self.assertEqual(event["accounting_semantics"], "inclusive")
        self.assertEqual(event["input_tokens"], 1000)
        self.assertEqual(event["cached_tokens"], 800)
        self.assertEqual(event["denominator_status"], "valid")

    def test_analyze_usage_logs_reads_vendor_cached_token_spellings(self):
        for provider, usage, path in (
            ("tencent", {"prompt_tokens": 900, "cached_token": 512}, "usage.cached_token"),
            (
                "xai",
                {"prompt_tokens": 900, "cached_prompt_text_tokens": 512},
                "usage.cached_prompt_text_tokens",
            ),
            (
                "deepseek",
                {"prompt_tokens": 900, "prompt_cache_hit_tokens": 512},
                "usage.prompt_cache_hit_tokens",
            ),
            (
                "qwen",
                {
                    "prompt_tokens": 900,
                    "prompt_tokens_details": {"cached_tokens": 512},
                },
                "usage.prompt_tokens_details.cached_tokens",
            ),
        ):
            with self.subTest(provider=provider):
                event = self.normalized_event({"provider": provider, "usage": usage})
                self.assertEqual(event["accounting_semantics"], "inclusive")
                self.assertEqual(event["cached_tokens"], 512)
                self.assertEqual(event["source_fields"]["cached_tokens"], path)
                self.assertEqual(event["denominator_status"], "valid")

    def usage_summary(self, record):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "usage.json"
            log_path.write_text(json.dumps(record))
            result = run_script("analyze_usage_logs.py", log_path)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    # DashScope/Model Studio context-cache TEXT example (CN/EN and international
    # docs): native input_tokens/output_tokens totals with OpenAI-style
    # prompt_tokens_details; cached_tokens "is part of usage.input_tokens".
    DASHSCOPE_NATIVE_TEXT_USAGE = {
        "input_tokens": 3019,
        "output_tokens": 101,
        "prompt_tokens_details": {"cached_tokens": 2048},
        "total_tokens": 3120,
    }
    DASHSCOPE_NATIVE_SOURCE_FIELDS = {
        "input_tokens": "usage.input_tokens",
        "cached_tokens": "usage.prompt_tokens_details.cached_tokens",
        "cache_read_input_tokens": None,
        "cache_creation_input_tokens": None,
        "cache_write_tokens": None,
        "output_tokens": "usage.output_tokens",
    }

    def test_analyze_usage_logs_reads_labeled_dashscope_native_inclusive_totals(self):
        for provider in ("dashscope", "qwen"):
            record = {"provider": provider, "usage": self.DASHSCOPE_NATIVE_TEXT_USAGE}
            with self.subTest(provider=provider):
                event = self.normalized_event(record)
                self.assertEqual(event["provider"], provider)
                self.assertEqual(event["accounting_semantics"], "inclusive")
                self.assertEqual(event["input_tokens"], 3019)
                self.assertEqual(event["total_input_tokens"], 3019)
                self.assertEqual(event["output_tokens"], 101)
                self.assertEqual(event["cached_tokens"], 2048)
                self.assertEqual(
                    event["source_fields"], self.DASHSCOPE_NATIVE_SOURCE_FIELDS
                )
                self.assertEqual(event["denominator_status"], "valid")
                self.assertEqual(event["warnings"], [])

                summary = self.usage_summary(record)
                self.assertEqual(summary["total_input_tokens"], 3019)
                self.assertEqual(summary["denominator_status"], "valid")
                self.assertEqual(summary["warnings"], [])
                self.assertEqual(summary["cache_hit_ratio"], round(2048 / 3019, 4))

    def test_analyze_usage_logs_keeps_dashscope_native_miss_measured(self):
        usage = {
            **self.DASHSCOPE_NATIVE_TEXT_USAGE,
            "prompt_tokens_details": {"cached_tokens": 0},
        }
        record = {"provider": "dashscope", "usage": usage}
        event = self.normalized_event(record)

        self.assertEqual(event["input_tokens"], 3019)
        self.assertEqual(event["total_input_tokens"], 3019)
        self.assertEqual(event["cached_tokens"], 0)
        self.assertEqual(event["source_fields"], self.DASHSCOPE_NATIVE_SOURCE_FIELDS)
        self.assertEqual(event["accounting_semantics"], "inclusive")
        self.assertEqual(event["denominator_status"], "valid")
        self.assertEqual(event["warnings"], [])
        summary = self.usage_summary(record)
        self.assertEqual(summary["denominator_status"], "valid")
        self.assertEqual(summary["cache_hit_ratio"], 0)

    def test_cache_read_coverage_distinguishes_measured_zero_from_unknown(self):
        analyzer = load_script_module("analyze_usage_logs.py")
        for details, observed in [
            ({}, False), ({"cached_tokens": None}, False),
            ({"cached_tokens": ""}, False), ({"cached_tokens": "unknown"}, False),
            ({"cached_tokens": False}, False), ({"cached_tokens": 0}, True),
            ({"cached_tokens": "0"}, True), ({"cached_tokens": 64}, True),
        ]:
            with self.subTest(details=details):
                record = {"provider": "openai", "usage": {
                    "prompt_tokens": 128, "prompt_tokens_details": details,
                }}
                event = analyzer.normalize_event(record, 0)
                self.assertEqual(event["denominator_status"], "valid")
                self.assertIs(event["cache_read_observed"], observed)

    def test_report_qualifies_partial_read_coverage_and_rejects_pass(self):
        counters = [(4096, {"cached_tokens": 2048}), (4096, {"cached_tokens": 0}), (8192, {})]
        records = [
            {"provider": "openai", "usage": {"prompt_tokens": total, "prompt_tokens_details": details}}
            for total, details in counters
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write_usage_log(tmp, records)

            def render(*flags):
                return run_script("render_audit_report.py", "--usage-log", path, *flags)

            report = json.loads(render("--json").stdout)
            self.assertEqual(report["usage"]["cache_read_observed_records"], 2)
            self.assertIsNone(report["usage"]["measured_cache_hit_ratio"])
            self.assertEqual(report["usage"]["cache_hit_ratio"], 0.125)
            self.assertEqual(report["usage"]["denominator_status"], "valid")
            self.assertEqual(report["clinic_summary"]["usage_accounting"], "warning")
            self.assertNotIn("Observed cache benefit on", report["expected_impact"])
            self.assertIn("2/3", report["expected_impact"])
            self.assertIn("Cache hit ratio: unknown", render().stdout)
            self.assertEqual(render("--usage-accounting", "pass").returncode, 2)
            self.write_usage_log(tmp, records[:2])
            observed = json.loads(render("--json", "--usage-accounting", "pass").stdout)
            self.assertEqual(observed["usage"]["measured_cache_hit_ratio"], 0.25)

    def test_report_on_blank_csv_read_counter_preserves_unknowns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "usage.csv"
            path.write_text("provider,prompt_tokens,cached_tokens,cache_write_tokens\nopenai,5000,,200\n")
            result = run_script("render_audit_report.py", "--usage-log", path)
            summary = json.loads(run_script("analyze_usage_logs.py", path).stdout)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(summary["cache_read_observed_records"], 0)
        self.assertIsNone(summary["measured_cache_hit_ratio"])
        self.assertIn("Cache read tokens: unknown", result.stdout)
        self.assertIn("Cache write/read ratio: unknown", result.stdout)
        self.assertIn("0/1", result.stdout)

    def test_additive_reads_alone_do_not_establish_a_measured_denominator(self):
        analyzer = load_script_module("analyze_usage_logs.py")
        for base, expected in [({}, None), ({"input_tokens": None}, None),
                               ({"input_tokens": 0}, 1.0), ({"input_tokens": 100}, 0.5)]:
            with self.subTest(base=base):
                record = {"provider": "anthropic", "usage": {"cache_read_input_tokens": 100, **base}}
                summary = analyzer.summarize([record])
                self.assertEqual(summary["cache_read_observed_records"], 1)
                self.assertEqual(summary["measured_cache_hit_ratio"], expected)

    def test_analyze_usage_logs_reads_qwen_responses_mixed_details_once(self):
        # qwen.md: DashScope Responses usage may expose both details objects.
        # prompt_tokens_details wins for every cache field; never sum both.
        event = self.normalized_event(
            {
                "provider": "qwen",
                "usage": {
                    "input_tokens": 2000,
                    "output_tokens": 50,
                    "input_tokens_details": {
                        "cached_tokens": 1000,
                        "cache_creation_input_tokens": 3,
                        "cache_write_tokens": 5,
                    },
                    "prompt_tokens_details": {
                        "cached_tokens": 1000,
                        "cache_creation_input_tokens": 500,
                        "cache_write_tokens": 100,
                    },
                },
            }
        )

        self.assertEqual(event["input_tokens"], 2000)
        self.assertEqual(event["cached_tokens"], 1000)
        self.assertEqual(event["cache_creation_input_tokens"], 500)
        self.assertEqual(event["cache_write_tokens"], 100)
        self.assertEqual(
            event["source_fields"],
            {
                "input_tokens": "usage.input_tokens",
                "cached_tokens": "usage.prompt_tokens_details.cached_tokens",
                "cache_read_input_tokens": None,
                "cache_creation_input_tokens": (
                    "usage.prompt_tokens_details.cache_creation_input_tokens"
                ),
                "cache_write_tokens": "usage.prompt_tokens_details.cache_write_tokens",
                "output_tokens": "usage.output_tokens",
            },
        )
        self.assertEqual(event["denominator_status"], "valid")
        self.assertEqual(event["warnings"], [])

    @staticmethod
    def qwen_chat_usage(write, creation, cached=0, prompt=2304):
        # Qwen4 explicit-cache Chat example: both nested write spellings.
        return {
            "prompt_tokens": prompt,
            "completion_tokens": 128,
            "prompt_tokens_details": {
                "cached_tokens": cached,
                "cache_write_tokens": write,
                "cache_creation_input_tokens": creation,
            },
        }

    def test_analyze_usage_logs_counts_qwen_chat_write_aliases_once(self):
        # explicit-cache-qwen4: the two Chat write fields are equal; never add.
        for provider in ("qwen", "dashscope", "alibaba"):
            cold = {"provider": provider, "usage": self.qwen_chat_usage(2048, 2048)}
            warm = {"provider": provider, "usage": self.qwen_chat_usage(0, 0, 2048)}
            long_cold = {
                "provider": provider,
                "usage": self.qwen_chat_usage(2048, 2048, prompt=10000),
            }
            with self.subTest(provider=provider):
                event = self.normalized_event(cold)
                self.assertEqual(event["accounting_semantics"], "inclusive")
                self.assertEqual(event["cache_write_tokens"], 2048)
                self.assertEqual(event["cache_creation_input_tokens"], 2048)
                self.assertEqual(event["cache_write_total_tokens"], 2048)
                self.assertEqual(
                    event["source_fields"]["cache_creation_input_tokens"],
                    "usage.prompt_tokens_details.cache_creation_input_tokens",
                )
                self.assertEqual(
                    event["source_fields"]["cache_write_tokens"],
                    "usage.prompt_tokens_details.cache_write_tokens",
                )
                self.assertEqual(event["denominator_status"], "valid")
                self.assertEqual(event["warnings"], [])
                self.assertEqual(
                    self.normalized_event(long_cold)["cache_write_total_tokens"], 2048
                )

                summary = self.usage_summary([cold, warm])
                self.assertEqual(summary["cache_write_tokens"], 2048)
                self.assertEqual(summary["cache_creation_input_tokens"], 2048)
                self.assertEqual(summary["cache_write_total_tokens"], 2048)
                self.assertEqual(summary["cache_benefit_tokens"], 2048)
                self.assertEqual(summary["total_input_tokens"], 4608)
                self.assertEqual(summary["cache_hit_ratio"], 0.4444)
                self.assertEqual(summary["cache_write_read_ratio"], 1.0)
                self.assertEqual(summary["denominator_status"], "valid")
                self.assertEqual(summary["warnings"], [])

        with tempfile.TemporaryDirectory() as tmp:
            usage_path = self.write_usage_log(tmp, [cold])
            result = run_script("render_audit_report.py", "--usage-log", usage_path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Cache write tokens: 2048", result.stdout)

    def test_analyze_usage_logs_rejects_qwen_chat_write_alias_mismatch(self):
        for write, creation in ((2048, 1024), (2048, 0), (0, 2048)):
            record = {
                "provider": "qwen",
                "usage": self.qwen_chat_usage(write, creation, prompt=10000),
            }
            with self.subTest(write=write, creation=creation):
                event = self.normalized_event(record)
                self.assertEqual(event["cache_write_tokens"], write)
                self.assertEqual(event["cache_creation_input_tokens"], creation)
                # Neither alias is authoritative; keep the non-decision-grade sum.
                self.assertEqual(event["cache_write_total_tokens"], write + creation)
                self.assertEqual(event["denominator_status"], "invalid")
                self.assertEqual(
                    [warning["code"] for warning in event["warnings"]],
                    ["QWEN_CACHE_WRITE_ALIAS_MISMATCH"],
                )
                self.assertEqual(self.usage_summary(record)["denominator_status"], "invalid")
        with tempfile.TemporaryDirectory() as tmp:
            usage_path = self.write_usage_log(tmp, [record])
            result = run_script("render_audit_report.py", "--usage-log", usage_path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Usage accounting: fail", result.stdout)
        self.assertIn("QWEN_CACHE_WRITE_ALIAS_MISMATCH", result.stdout)

    def test_analyze_usage_logs_keeps_other_write_shapes_summed(self):
        # Alias counting needs a Qwen label, the labeled Chat adapter,
        # usage.prompt_tokens and both keys inside usage.prompt_tokens_details.
        chat = self.qwen_chat_usage(2048, 2048, prompt=10000)
        details = chat["prompt_tokens_details"]
        split = {
            **chat,
            "cache_write_tokens": 2048,
            "prompt_tokens_details": {
                "cached_tokens": 0,
                "cache_creation_input_tokens": 2048,
            },
        }
        records = {
            "unlabeled": {"usage": chat},
            "other-provider": {"provider": "deepseek", "usage": chat},
            "responses": {
                "provider": "qwen",
                "usage": {"input_tokens": 10000, "prompt_tokens_details": details},
            },
            "split": {"provider": "qwen", "usage": split},
            "top-level": {"provider": "qwen", **chat},
            "no-cached-field": {
                "provider": "qwen",
                "usage": {
                    "prompt_tokens": 10000,
                    "prompt_tokens_details": {
                        "cache_write_tokens": 2048,
                        "cache_creation_input_tokens": 2048,
                    },
                },
            },
        }
        for name, record in records.items():
            with self.subTest(shape=name):
                event = self.normalized_event(record)
                self.assertEqual(event["cache_write_total_tokens"], 4096)
                self.assertNotIn(
                    "QWEN_CACHE_WRITE_ALIAS_MISMATCH",
                    [warning["code"] for warning in event["warnings"]],
                )
        for field in ("cache_write_tokens", "cache_creation_input_tokens"):
            usage = self.qwen_chat_usage(2048, 2048)
            del usage["prompt_tokens_details"][field]
            with self.subTest(single=field):
                event = self.normalized_event({"provider": "qwen", "usage": usage})
                self.assertEqual(event["cache_write_total_tokens"], 2048)
                self.assertIsNone(event["source_fields"][field])
                self.assertEqual(event["denominator_status"], "valid")

    def test_analyze_usage_logs_does_not_zero_cache_from_input_details_breakdown(self):
        event = self.normalized_event(
            {
                "provider": "dashscope",
                "usage": {
                    "input_tokens": 3019,
                    "output_tokens": 101,
                    "input_tokens_details": {"text_tokens": 3019},
                    "prompt_tokens_details": {"cached_tokens": 2048},
                },
            }
        )

        self.assertEqual(event["cached_tokens"], 2048)
        self.assertEqual(event["source_fields"], self.DASHSCOPE_NATIVE_SOURCE_FIELDS)
        self.assertEqual(event["total_input_tokens"], 3019)
        self.assertEqual(event["denominator_status"], "valid")

    def test_analyze_usage_logs_reads_unlabeled_native_shape_as_generic_openai(self):
        # Without a provider label the generic OpenAI-shape adapter claims any
        # record carrying a details object, so native DashScope-shaped usage is
        # reported as provider "openai" with inclusive semantics; its measured
        # input_tokens total is the inclusive denominator.
        event = self.normalized_event({"usage": self.DASHSCOPE_NATIVE_TEXT_USAGE})

        self.assertEqual(event["provider"], "openai")
        self.assertEqual(event["accounting_semantics"], "inclusive")
        self.assertEqual(event["total_input_tokens"], 3019)
        self.assertEqual(event["cached_tokens"], 2048)
        self.assertEqual(event["source_fields"], self.DASHSCOPE_NATIVE_SOURCE_FIELDS)
        self.assertEqual(event["denominator_status"], "valid")
        self.assertEqual(event["warnings"], [])

    def test_analyze_usage_logs_openai_total_selection_controls(self):
        for name, record, expected in (
            (
                "prompt_tokens wins over native totals and input details",
                {
                    "provider": "qwen",
                    "usage": {
                        "prompt_tokens": 3019,
                        "completion_tokens": 101,
                        "input_tokens": 99999,
                        "output_tokens": 9999,
                        "prompt_tokens_details": {"cached_tokens": 2048},
                        "input_tokens_details": {"cached_tokens": 10},
                    },
                },
                {
                    "input_tokens": (3019, "usage.prompt_tokens"),
                    "output_tokens": (101, "usage.completion_tokens"),
                    "cached_tokens": (2048, "usage.prompt_tokens_details.cached_tokens"),
                },
            ),
            (
                "present zero prompt_tokens still wins",
                {
                    "provider": "qwen",
                    "usage": {
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "input_tokens": 3019,
                        "output_tokens": 101,
                        "prompt_tokens_details": {"cached_tokens": 0},
                    },
                },
                {
                    "input_tokens": (0, "usage.prompt_tokens"),
                    "output_tokens": (0, "usage.completion_tokens"),
                },
            ),
            (
                "Singapore-style top-level cached_tokens on native totals",
                {
                    "provider": "dashscope",
                    "usage": {
                        "input_tokens": 3019,
                        "output_tokens": 101,
                        "cached_tokens": 2048,
                    },
                },
                {
                    "input_tokens": (3019, "usage.input_tokens"),
                    "cached_tokens": (2048, "usage.cached_tokens"),
                },
            ),
            (
                "neither total with prompt details keeps chat output name",
                {
                    "usage": {
                        "prompt_tokens_details": {"cached_tokens": 5},
                        "completion_tokens": 7,
                        "output_tokens": 9,
                    },
                },
                {
                    "input_tokens": (0, None),
                    "output_tokens": (7, "usage.completion_tokens"),
                    "cached_tokens": (5, "usage.prompt_tokens_details.cached_tokens"),
                },
            ),
            (
                "neither total with input details keeps responses output name",
                {
                    "usage": {
                        "input_tokens_details": {"cached_tokens": 5},
                        "completion_tokens": 7,
                        "output_tokens": 9,
                    },
                },
                {
                    "input_tokens": (0, None),
                    "output_tokens": (9, "usage.output_tokens"),
                    "cached_tokens": (5, "usage.input_tokens_details.cached_tokens"),
                },
            ),
        ):
            with self.subTest(name):
                event = self.normalized_event(record)
                for field, (value, path) in expected.items():
                    self.assertEqual(event[field], value, field)
                    self.assertEqual(event["source_fields"][field], path, field)

    def test_analyze_usage_logs_present_prompt_details_never_fall_through(self):
        # An empty or malformed prompt_tokens_details still owns every cache
        # field: input_tokens_details is not consulted, only the top-level
        # fallback, and absent cache fields stay unobserved.
        input_details = {
            "cached_tokens": 600,
            "cache_write_tokens": 50,
            "cache_creation_input_tokens": 40,
        }
        for prompt_details in ({}, None, "malformed", []):
            with self.subTest(prompt_details=prompt_details):
                event = self.normalized_event(
                    {
                        "provider": "openai",
                        "usage": {
                            "input_tokens": 1000,
                            "output_tokens": 10,
                            "prompt_tokens_details": prompt_details,
                            "input_tokens_details": input_details,
                        },
                    }
                )
                self.assertEqual(event["input_tokens"], 1000)
                for field in (
                    "cached_tokens",
                    "cache_write_tokens",
                    "cache_creation_input_tokens",
                ):
                    self.assertEqual(event[field], 0, field)
                    self.assertIsNone(event["source_fields"][field], field)

                event = self.normalized_event(
                    {
                        "provider": "openai",
                        "usage": {
                            "input_tokens": 1000,
                            "cached_tokens": 300,
                            "prompt_tokens_details": prompt_details,
                            "input_tokens_details": input_details,
                        },
                    }
                )
                self.assertEqual(event["cached_tokens"], 300)
                self.assertEqual(
                    event["source_fields"]["cached_tokens"], "usage.cached_tokens"
                )

    def test_analyze_usage_logs_labeled_vendor_without_cache_field_stays_ambiguous(self):
        event = self.normalized_event(
            {
                "provider": "yandex",
                "usage": {"prompt_tokens": 900, "completion_tokens": 20},
            }
        )

        self.assertEqual(event["accounting_semantics"], "ambiguous")
        self.assertEqual(event["denominator_status"], "ambiguous")

    def test_analyze_usage_logs_labeled_qwen_messages_usage_is_additive(self):
        event = self.normalized_event(
            {
                "provider": "qwen",
                "usage": {
                    "input_tokens": 100,
                    "cache_read_input_tokens": 2000,
                    "cache_creation_input_tokens": 0,
                    "output_tokens": 20,
                },
            }
        )

        self.assertEqual(event["accounting_semantics"], "additive")
        self.assertEqual(event["total_input_tokens"], 2100)

        analyzer = load_script_module("analyze_usage_logs.py")
        mirrored = analyzer.normalize_event(
            {"provider": "qwen", "usage": self.mixed_cache_usage()}, 0
        )
        self.assertEqual(
            (mirrored["accounting_semantics"], mirrored["total_input_tokens"],
             mirrored["cache_benefit_tokens"], mirrored["denominator_status"], mirrored["warnings"]),
            ("additive", 2539, 2304, "valid", []),
        )

    @staticmethod
    def mixed_cache_usage(**overrides):
        return {
            "input_tokens": 235, "output_tokens": 2,
            "cache_creation_input_tokens": 0, "cache_read_input_tokens": 2304,
            "prompt_tokens_details": {"cached_tokens": 2304}, **overrides,
        }

    def test_analyze_usage_logs_rejects_unlabeled_mixed_cache_counters(self):
        analyzer = load_script_module("analyze_usage_logs.py")
        cases = {
            "documented": {"model": "qwen3.8-flash", "usage": self.mixed_cache_usage()},
            "synthetic": {"usage": self.mixed_cache_usage(input_tokens=3000)},
            "root-fallback": {"usage": {
                "input_tokens": 3000, "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 2304, "cached_tokens": 2304,
                "input_tokens_details": {"text_tokens": 36, "image_tokens": 2964},
            }},
        }
        for name, record in cases.items():
            for mode in (None, "additive", "inclusive"):
                with self.subTest(case=name, mode=mode):
                    event = analyzer.normalize_event(record, 0, accounting_mode=mode)
                    summary = analyzer.summarize([record], accounting_mode=mode)
                    self.assertEqual(event["denominator_status"], "invalid")
                    self.assertEqual([w["code"] for w in event["warnings"]], ["MIXED_USAGE_ACCOUNTING_CONFLICT"])
                    msg = event["warnings"][0]["message"].lower()
                    self.assertTrue("route" in msg and "label" in msg and "qwen" not in msg, msg)
                    self.assertEqual(summary["denominator_status"], "invalid")
                    self.assertIsNone(summary["measured_cache_hit_ratio"])
                    self.assertEqual([w["code"] for w in summary["warnings"]], ["MIXED_USAGE_ACCOUNTING_CONFLICT"])
        control = {"usage": self.mixed_cache_usage(
            input_tokens=3000, cache_creation_input_tokens=None, cache_read_input_tokens=None,
        )}
        summary = analyzer.summarize([control])
        self.assertEqual((summary["denominator_status"], summary["warnings"]), ("valid", []))
        self.assertEqual(summary["measured_cache_hit_ratio"], 0.768)

    def test_analyze_usage_logs_reports_anthropic_usage_provenance(self):
        event = self.normalized_event(
            {
                "usage": {
                    "input_tokens": 500,
                    "cache_read_input_tokens": 300,
                    "cache_creation_input_tokens": 200,
                    "output_tokens": 50,
                }
            }
        )

        self.assertEqual(
            event["source_fields"],
            {
                "input_tokens": "usage.input_tokens",
                "cached_tokens": None,
                "cache_read_input_tokens": "usage.cache_read_input_tokens",
                "cache_creation_input_tokens": "usage.cache_creation_input_tokens",
                "cache_write_tokens": None,
                "output_tokens": "usage.output_tokens",
            },
        )
        self.assertEqual(event["accounting_semantics"], "additive")
        self.assertEqual(event["denominator_status"], "valid")

    def test_analyze_usage_logs_reports_bedrock_metrics_provenance(self):
        event = self.normalized_event(
            {
                "metrics": {
                    "InputTokens": 1000,
                    "CacheReadInputTokens": 400,
                    "CacheWriteInputTokens": 200,
                    "OutputTokens": 100,
                }
            }
        )

        self.assertEqual(
            event["source_fields"],
            {
                "input_tokens": "metrics.InputTokens",
                "cached_tokens": None,
                "cache_read_input_tokens": "metrics.CacheReadInputTokens",
                "cache_creation_input_tokens": "metrics.CacheWriteInputTokens",
                "cache_write_tokens": None,
                "output_tokens": "metrics.OutputTokens",
            },
        )
        self.assertEqual(event["denominator_status"], "valid")

    def test_analyze_usage_logs_reports_bedrock_converse_provenance(self):
        event = self.normalized_event(
            {
                "provider": "bedrock",
                "metrics": {"latencyMs": 42},
                "usage": {
                    "inputTokens": 1000,
                    "cacheReadInputTokens": 400,
                    "cacheWriteInputTokens": 200,
                    "outputTokens": 100,
                },
            }
        )

        self.assertEqual(
            event["source_fields"],
            {
                "input_tokens": "usage.inputTokens",
                "cached_tokens": None,
                "cache_read_input_tokens": "usage.cacheReadInputTokens",
                "cache_creation_input_tokens": "usage.cacheWriteInputTokens",
                "cache_write_tokens": None,
                "output_tokens": "usage.outputTokens",
            },
        )
        self.assertEqual(event["denominator_status"], "valid")

    # Anthropic prompt-caching guide: SDK properties spell the snake_case usage
    # fields as cacheCreationInputTokens/cacheReadInputTokens (java, php) and
    # CacheCreationInputTokens/CacheReadInputTokens (csharp, go); totals stay
    # additive. Only the creation name is distinctive: Bedrock shares the rest.
    ANTHROPIC_SDK_USAGE = {
        "camel": ("inputTokens", "cacheReadInputTokens", "cacheCreationInputTokens", "outputTokens"),
        "pascal": ("InputTokens", "CacheReadInputTokens", "CacheCreationInputTokens", "OutputTokens"),
        "snake": ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"),
    }

    def anthropic_sdk_usage(self, style, values=(70, 8192, 4096, 16)):
        return {
            name: value
            for name, value in zip(self.ANTHROPIC_SDK_USAGE[style], values)
            if value is not None
        }

    def anthropic_sdk_source_fields(self, style, prefix="usage.", creation=True):
        names = self.ANTHROPIC_SDK_USAGE[style]
        return {
            "input_tokens": prefix + names[0],
            "cached_tokens": None,
            "cache_read_input_tokens": prefix + names[1],
            "cache_creation_input_tokens": prefix + names[2] if creation else None,
            "cache_write_tokens": None,
            "output_tokens": prefix + names[3],
        }

    def test_analyze_usage_logs_reads_anthropic_sdk_creation_properties(self):
        for style in ("camel", "pascal", "snake"):
            usage = self.anthropic_sdk_usage(style)
            records = {
                "unlabelled": ({"usage": usage}, "anthropic-compatible", "usage."),
                "flat": (dict(usage), "anthropic-compatible", ""),
                "explicit": ({"provider": "anthropic", "usage": usage}, "anthropic", "usage."),
            }
            for shape, (record, provider, prefix) in records.items():
                with self.subTest(style=style, shape=shape):
                    event = self.normalized_event(record)
                    self.assertEqual(event["provider"], provider)
                    self.assertEqual(event["input_tokens"], 70)
                    self.assertEqual(event["cache_read_input_tokens"], 8192)
                    self.assertEqual(event["cache_creation_input_tokens"], 4096)
                    self.assertEqual(event["output_tokens"], 16)
                    self.assertEqual(event["total_input_tokens"], 12358)
                    self.assertEqual(event["accounting_semantics"], "additive")
                    self.assertEqual(event["denominator_status"], "valid")
                    self.assertEqual(event["warnings"], [])
                    self.assertEqual(
                        event["source_fields"],
                        self.anthropic_sdk_source_fields(style, prefix),
                    )
                    summary = self.usage_summary(record)
                    self.assertEqual(summary["total_input_tokens"], 12358)
                    self.assertEqual(summary["measured_cache_hit_ratio"], 0.6629)

    def test_analyze_usage_logs_recognizes_zero_anthropic_sdk_creation(self):
        for style in ("camel", "pascal"):
            usage = self.anthropic_sdk_usage(style, (70, 8192, 0, 16))
            with self.subTest(style=style):
                event = self.normalized_event({"usage": usage})
                self.assertEqual(event["provider"], "anthropic-compatible")
                self.assertEqual(event["total_input_tokens"], 8262)
                self.assertEqual(event["denominator_status"], "valid")
                self.assertEqual(
                    event["source_fields"], self.anthropic_sdk_source_fields(style)
                )

    def test_analyze_usage_logs_reads_explicit_anthropic_sdk_read_only_usage(self):
        for style in ("camel", "pascal"):
            usage = self.anthropic_sdk_usage(style, (70, 8192, None, 16))
            with self.subTest(style=style):
                event = self.normalized_event({"provider": "anthropic", "usage": usage})
                self.assertEqual(event["provider"], "anthropic")
                self.assertEqual(event["total_input_tokens"], 8262)
                self.assertEqual(event["accounting_semantics"], "additive")
                self.assertEqual(event["denominator_status"], "valid")
                self.assertEqual(
                    event["source_fields"],
                    self.anthropic_sdk_source_fields(style, creation=False),
                )

    def test_analyze_usage_logs_leaves_unlabelled_shared_sdk_usage_ambiguous(self):
        # Without a creation or write counter, these names are shared by the
        # Anthropic SDKs and Bedrock and do not prove a provider.
        for style in ("camel", "pascal"):
            usage = self.anthropic_sdk_usage(style, (70, 8192, None, 16))
            for shape, record in {"usage": {"usage": usage}, "flat": dict(usage)}.items():
                with self.subTest(style=style, shape=shape):
                    event = self.normalized_event(record)
                    self.assertEqual(event["provider"], "unknown")
                    self.assertEqual(event["accounting_semantics"], "ambiguous")
                    self.assertEqual(event["denominator_status"], "ambiguous")
                    self.assertEqual(
                        [warning["code"] for warning in event["warnings"]],
                        ["AMBIGUOUS_ACCOUNTING_SEMANTICS"],
                    )

    def test_analyze_usage_logs_keeps_bedrock_without_anthropic_sdk_creation(self):
        pascal = self.anthropic_sdk_usage("pascal", (70, 8192, None, 16))
        camel = self.anthropic_sdk_usage("camel", (70, 8192, None, 16))
        records = {
            "metrics-read-only": ({"metrics": pascal}, "metrics.", 8262),
            "labelled-read-only": ({"provider": "bedrock", "usage": camel}, "usage.", 8262),
            "unlabelled-write": (
                {"usage": {**camel, "cacheWriteInputTokens": 4096}}, "usage.", 12358
            ),
            "unlabelled-zero-write": (
                {"usage": {**pascal, "CacheWriteInputTokens": 0}}, "usage.", 8262
            ),
        }
        for shape, (record, prefix, total) in records.items():
            with self.subTest(shape=shape):
                event = self.normalized_event(record)
                self.assertEqual(event["provider"], "bedrock")
                self.assertEqual(event["total_input_tokens"], total)
                self.assertEqual(event["denominator_status"], "valid")
                self.assertEqual(event["warnings"], [])
                self.assertTrue(event["source_fields"]["input_tokens"].startswith(prefix))

    def test_analyze_usage_logs_rejects_conflicting_anthropic_sdk_usage(self):
        camel = self.anthropic_sdk_usage("camel")
        pascal = self.anthropic_sdk_usage("pascal")
        snake = self.anthropic_sdk_usage("snake")
        shared_metrics = self.anthropic_sdk_usage("pascal", (70, 8192, None, 16))
        camel_metrics = self.anthropic_sdk_usage("camel", (70, 8192, None, 16))
        records = {
            "unlabelled-camel-write": {"usage": {**camel, "cacheWriteInputTokens": 1024}},
            "unlabelled-pascal-write": {"usage": {**pascal, "CacheWriteInputTokens": 4096}},
            "flat-camel-write": {**camel, "cacheWriteInputTokens": 0},
            "anthropic-camel-write": {
                "provider": "anthropic",
                "usage": {**camel, "cacheWriteInputTokens": 1024},
            },
            "anthropic-write-only": {
                "provider": "anthropic",
                "usage": {
                    **self.anthropic_sdk_usage("camel", (70, 8192, None, 16)),
                    "cacheWriteInputTokens": 4096,
                },
            },
            "bedrock-camel-creation": {
                "provider": "bedrock",
                "usage": {**camel, "cacheWriteInputTokens": 1024},
            },
            "bedrock-creation-only": {"provider": "bedrock", "usage": camel},
            "unlabelled-snake-camel": {
                "usage": {**snake, "cacheCreationInputTokens": 1024}
            },
            "anthropic-camel-pascal": {
                "provider": "anthropic",
                "usage": {**camel, "CacheCreationInputTokens": 1024},
            },
            # Bedrock metrics keep precedence, but cannot silently drop an SDK
            # creation counter carried by the other envelope.
            "unlabelled-creation-shared-metrics": {"usage": camel, "metrics": shared_metrics},
            "unlabelled-creation-camel-metrics": {"usage": pascal, "metrics": camel_metrics},
            "unlabelled-creation-zero-write-metrics": {
                "usage": camel,
                "metrics": {**shared_metrics, "CacheWriteInputTokens": 0},
            },
            "unlabelled-creation-and-write-metrics": {
                "usage": {**camel, "cacheWriteInputTokens": 1},
                "metrics": shared_metrics,
            },
            "flat-creation-shared-metrics": {**pascal, "metrics": shared_metrics},
            "bedrock-creation-metrics": {
                "provider": "bedrock",
                "usage": camel,
                "metrics": shared_metrics,
            },
            "anthropic-sdk-metrics-write": {
                "provider": "anthropic",
                "usage": camel,
                "metrics": {**shared_metrics, "CacheWriteInputTokens": 4096},
            },
            "anthropic-sdk-read-only-metrics-write": {
                "provider": "anthropic",
                "usage": camel_metrics,
                "metrics": {"cacheWriteInputTokens": 4096},
            },
            # review-2 observation 1: snake read/input selects the Anthropic
            # adapter, but an SDK creation alias must not hide a metrics write.
            "unlabelled-mixed-spellings-metrics-write": {
                "usage": {
                    "input_tokens": 70,
                    "cache_read_input_tokens": 8192,
                    "cacheCreationInputTokens": 4096,
                },
                "metrics": {
                    "InputTokens": 70,
                    "CacheReadInputTokens": 8192,
                    "CacheWriteInputTokens": 100,
                },
            },
        }
        for name, record in records.items():
            for mode in ((), ("--accounting-mode", "additive"), ("--accounting-mode", "inclusive")):
                with self.subTest(shape=name, mode=mode):
                    event = self.normalized_event(record, *mode)
                    self.assertEqual(event["denominator_status"], "invalid")
                    self.assertIn(
                        "ANTHROPIC_SDK_USAGE_CONFLICT",
                        [warning["code"] for warning in event["warnings"]],
                    )
            with self.subTest(shape=name, summary=True):
                self.assertEqual(self.usage_summary(record)["denominator_status"], "invalid")

    def test_analyze_usage_logs_rejects_malformed_anthropic_sdk_creation(self):
        # SDK creation counters are non-negative integers; a present non-null
        # value that is not one must not produce a valid denominator.
        for style in ("camel", "pascal"):
            for value in ("abc", "", True, -5, 1.5, "1.5", "nan"):
                usage = self.anthropic_sdk_usage(style, (70, 8192, value, 16))
                for shape, record in {
                    "unlabelled": {"usage": usage},
                    "flat": dict(usage),
                    "explicit": {"provider": "anthropic", "usage": usage},
                }.items():
                    for mode in ((), ("--accounting-mode", "additive")):
                        with self.subTest(style=style, value=value, shape=shape, mode=mode):
                            event = self.normalized_event(record, *mode)
                            self.assertEqual(event["denominator_status"], "invalid")
                            self.assertIn(
                                "ANTHROPIC_SDK_USAGE_CONFLICT",
                                [warning["code"] for warning in event["warnings"]],
                            )

    def test_analyze_usage_logs_rejects_malformed_anthropic_sdk_input_counters(self):
        # Base, read and creation SDK counters feed the additive denominator; a
        # present non-null value that is not a non-negative integer (JSON
        # whitespace included) must not leave a shortened valid total.
        malformed = (-1, 1.5, "bad", False, " ")
        for style in ("camel", "pascal"):
            for position, counter in enumerate(("base", "read", "creation")):
                for value in malformed:
                    values = [70, 8192, 4096, 16]
                    values[position] = value
                    usage = self.anthropic_sdk_usage(style, values)
                    for shape, record in {
                        "unlabelled": {"usage": usage},
                        "explicit": {"provider": "anthropic", "usage": usage},
                    }.items():
                        with self.subTest(style=style, counter=counter, value=value, shape=shape):
                            self.assert_anthropic_sdk_conflict(record)
        # Mixed wire/SDK spellings in one usage object.
        for value in malformed:
            for shape, usage in {
                "read": {"input_tokens": 70, "cacheReadInputTokens": value,
                         "cache_creation_input_tokens": 4096},
                "base": {"inputTokens": value, "cache_read_input_tokens": 8192,
                         "cacheCreationInputTokens": 4096},
                # SDK input properties identify the payload; its snake read
                # counter is validated too.
                "snake-read": {"inputTokens": 70, "cache_read_input_tokens": value,
                               "cacheCreationInputTokens": 4096},
            }.items():
                with self.subTest(mixed=shape, value=value):
                    self.assert_anthropic_sdk_conflict({"usage": usage})

    def assert_anthropic_sdk_conflict(self, record):
        for mode in ((), ("--accounting-mode", "additive"), ("--accounting-mode", "inclusive")):
            event = self.normalized_event(record, *mode)
            self.assertEqual(event["denominator_status"], "invalid", mode)
            self.assertIn(
                "ANTHROPIC_SDK_USAGE_CONFLICT",
                [warning["code"] for warning in event["warnings"]],
            )
        self.assertEqual(self.usage_summary(record)["denominator_status"], "invalid")

    def test_analyze_usage_logs_keeps_null_anthropic_sdk_counters_unreported(self):
        # Null is "not reported", not malformed; wire records keep their values.
        camel = self.anthropic_sdk_usage("camel")
        snake = self.anthropic_sdk_usage("snake")
        records = {
            "camel-null-read": ({"usage": {**camel, "cacheReadInputTokens": None}},
                                "valid", 4166, "usage.cacheReadInputTokens"),
            "pascal-null-base": (
                {"usage": {**self.anthropic_sdk_usage("pascal"), "InputTokens": None}},
                "ambiguous", 12288, "usage.CacheReadInputTokens",
            ),
            "sdk-null-snake-read": (
                {"usage": {"inputTokens": 70, "cache_read_input_tokens": None,
                           "cacheCreationInputTokens": 4096}},
                "valid", 4166, "usage.cache_read_input_tokens",
            ),
            "wire-malformed-read": ({"usage": {**snake, "cache_read_input_tokens": "bad"}},
                                    "valid", 4166, "usage.cache_read_input_tokens"),
            "minimax-wire": ({"provider": "minimax", "usage": snake},
                             "valid", 12358, "usage.cache_read_input_tokens"),
        }
        for name, (record, status, total, read_path) in records.items():
            with self.subTest(shape=name):
                event = self.normalized_event(record)
                self.assertEqual(event["denominator_status"], status)
                self.assertEqual(event["total_input_tokens"], total)
                self.assertEqual(event["source_fields"]["cache_read_input_tokens"], read_path)
                self.assertNotIn(
                    "ANTHROPIC_SDK_USAGE_CONFLICT",
                    [warning["code"] for warning in event["warnings"]],
                )

    def test_analyze_usage_logs_ignores_null_anthropic_sdk_placeholders(self):
        # A null alias or opposing-envelope placeholder is unreported: it must
        # not veto, override or hide an observed counter.
        camel = self.anthropic_sdk_usage("camel")
        pascal = self.anthropic_sdk_usage("pascal")
        snake = self.anthropic_sdk_usage("snake")
        bedrock = {**self.anthropic_sdk_usage("camel", (70, 8192, None, 16)),
                   "cacheWriteInputTokens": 4096}
        shared_metrics = self.anthropic_sdk_usage("pascal", (70, 8192, None, 16))
        records = {
            "null-snake-read-alias": (
                {"provider": "anthropic", "usage": {**camel, "cache_read_input_tokens": None}},
                "anthropic", "usage.cacheReadInputTokens", "usage.cacheCreationInputTokens",
            ),
            "null-camel-creation-alias": (
                {"provider": "anthropic", "usage": {**pascal, "cacheCreationInputTokens": None}},
                "anthropic", "usage.CacheReadInputTokens", "usage.CacheCreationInputTokens",
            ),
            "null-sdk-alias-on-wire": (
                {"usage": {**snake, "CacheCreationInputTokens": None}},
                "anthropic-compatible", "usage.cache_read_input_tokens",
                "usage.cache_creation_input_tokens",
            ),
            "null-usage-bedrock-write": (
                {"usage": {**camel, "cacheWriteInputTokens": None}},
                "anthropic-compatible", "usage.cacheReadInputTokens",
                "usage.cacheCreationInputTokens",
            ),
            "null-metrics-bedrock-write": (
                {"usage": camel, "metrics": {"CacheWriteInputTokens": None}},
                "anthropic-compatible", "usage.cacheReadInputTokens",
                "usage.cacheCreationInputTokens",
            ),
            "anthropic-null-metrics-bedrock-write": (
                {"provider": "anthropic", "usage": camel,
                 "metrics": {"cacheWriteInputTokens": None}},
                "anthropic", "usage.cacheReadInputTokens", "usage.cacheCreationInputTokens",
            ),
            "bedrock-null-sdk-creation": (
                {"provider": "bedrock", "usage": {**bedrock, "cacheCreationInputTokens": None}},
                "bedrock", "usage.cacheReadInputTokens", "usage.cacheWriteInputTokens",
            ),
            "inferred-bedrock-null-sdk-creation": (
                {"usage": {**bedrock, "CacheCreationInputTokens": None}},
                "bedrock", "usage.cacheReadInputTokens", "usage.cacheWriteInputTokens",
            ),
            "metrics-bedrock-null-sdk-creation": (
                {"usage": {**shared_metrics, "cacheCreationInputTokens": None},
                 "metrics": {**shared_metrics, "CacheWriteInputTokens": 4096}},
                "bedrock", "metrics.CacheReadInputTokens", "metrics.CacheWriteInputTokens",
            ),
        }
        for name, (record, provider, read_path, creation_path) in records.items():
            for mode in ((), ("--accounting-mode", "inclusive")):
                with self.subTest(shape=name, mode=mode):
                    event = self.normalized_event(record, *mode)
                    self.assertEqual(event["provider"], provider)
                    self.assertEqual(event["total_input_tokens"], 12358)
                    self.assertEqual(event["denominator_status"], "valid")
                    self.assertEqual(event["warnings"], [])
                    self.assertEqual(
                        event["source_fields"]["cache_read_input_tokens"], read_path
                    )
                    self.assertEqual(
                        event["source_fields"]["cache_creation_input_tokens"], creation_path
                    )
        # An all-null metrics envelope is not accounting evidence over usage.
        null_metrics = {"InputTokens": None, "CacheReadInputTokens": None,
                        "CacheWriteInputTokens": None}
        shadowed = {
            "sdk-under-null-metrics": (
                {"usage": camel, "metrics": null_metrics},
                "anthropic-compatible", "usage.cacheCreationInputTokens",
            ),
            "null-sdk-read-alias-on-wire": (
                {"usage": {**snake, "cacheReadInputTokens": None}},
                "anthropic-compatible", "usage.cache_creation_input_tokens",
            ),
            # Only a reported SDK alias competes with a metrics write.
            "null-sdk-read-alias-on-wire-metrics-write": (
                {"usage": {**snake, "cacheReadInputTokens": None},
                 "metrics": {"CacheWriteInputTokens": 100}},
                "anthropic-compatible", "usage.cache_creation_input_tokens",
            ),
        }
        for name, (record, provider, creation_path) in shadowed.items():
            with self.subTest(shadowed=name):
                event = self.normalized_event(record)
                self.assertEqual(event["provider"], provider)
                self.assertEqual(event["total_input_tokens"], 12358)
                self.assertEqual(event["denominator_status"], "valid")
                self.assertEqual(event["warnings"], [])
                self.assertEqual(
                    event["source_fields"]["cache_creation_input_tokens"], creation_path
                )
        # Null-only metrics keep their prior status and provenance.
        event = self.normalized_event({"provider": "bedrock", "metrics": null_metrics})
        self.assertEqual(event["denominator_status"], "ambiguous")
        self.assertEqual(event["source_fields"]["input_tokens"], "metrics.InputTokens")
        # Real values still conflict when a placeholder sits beside them.
        conflicts = {
            "metrics-write-with-null": {
                "usage": camel,
                "metrics": {"CacheWriteInputTokens": 100, "cacheWriteInputTokens": None},
            },
            "alias-values-with-null": {
                "provider": "anthropic",
                "usage": {**camel, "CacheCreationInputTokens": 1024,
                          "cache_creation_input_tokens": None},
            },
            "usage-write-with-null-metrics": {
                "usage": {**camel, "cacheWriteInputTokens": 1},
                "metrics": {"CacheWriteInputTokens": None},
            },
        }
        for name, record in conflicts.items():
            with self.subTest(conflict=name):
                self.assert_anthropic_sdk_conflict(record)

    def test_analyze_usage_logs_separates_anthropic_sdk_from_openai_details(self):
        # Unlabelled OpenAI inference keys on a details object; a null one is a
        # placeholder, but a real breakdown beside SDK creation is a conflict.
        sdk = {"input_tokens": 70, "cacheReadInputTokens": 8192,
               "cacheCreationInputTokens": 4096}
        for key in ("input_tokens_details", "prompt_tokens_details"):
            with self.subTest(placeholder=key):
                event = self.normalized_event({"usage": {**sdk, key: None}})
                self.assertEqual(event["provider"], "anthropic-compatible")
                self.assertEqual(event["total_input_tokens"], 12358)
                self.assertEqual(event["denominator_status"], "valid")
                self.assertEqual(event["warnings"], [])
            with self.subTest(breakdown=key):
                self.assert_anthropic_sdk_conflict(
                    {"usage": {**sdk, key: {"cached_tokens": 0}}}
                )
        # Ordinary and explicit OpenAI paths are unchanged.
        openai = {"input_tokens": 70, "input_tokens_details": {"cached_tokens": 0}}
        for name, record in {
            "unlabelled": {"usage": openai},
            "null-details": {"usage": {"input_tokens": 70, "input_tokens_details": None}},
            "explicit-with-sdk": {"provider": "openai", "usage": {**sdk, **openai}},
        }.items():
            with self.subTest(openai=name):
                event = self.normalized_event(record)
                self.assertEqual(event["provider"], "openai")
                self.assertEqual(event["total_input_tokens"], 70)
                self.assertEqual(event["denominator_status"], "valid")
                self.assertEqual(event["warnings"], [])

    def test_analyze_usage_logs_keeps_valid_anthropic_sdk_envelopes(self):
        camel = self.anthropic_sdk_usage("camel")
        shared_metrics = self.anthropic_sdk_usage("pascal", (70, 8192, None, 16))
        read_only = self.anthropic_sdk_usage("camel", (70, 8192, None, 16))
        records = {
            # Explicit Anthropic with ancillary shared metrics reads usage.
            "anthropic-shared-metrics": (
                {"provider": "anthropic", "usage": camel, "metrics": shared_metrics},
                "anthropic", 12358, "usage.cacheCreationInputTokens",
            ),
            # A null SDK creation counter is treated like an absent one.
            "unlabelled-null-creation": (
                {"usage": {**read_only, "cacheCreationInputTokens": None}},
                "anthropic-compatible", 8262, "usage.cacheCreationInputTokens",
            ),
            "unlabelled-string-creation": (
                {"usage": {**read_only, "CacheCreationInputTokens": "4096"}},
                "anthropic-compatible", 12358, "usage.CacheCreationInputTokens",
            ),
            # Ordinary Bedrock metrics beside SDK read-only usage keep precedence.
            "bedrock-metrics-write": (
                {"usage": read_only, "metrics": {**shared_metrics, "CacheWriteInputTokens": 4096}},
                "bedrock", 12358, "metrics.CacheWriteInputTokens",
            ),
        }
        for name, (record, provider, total, creation_path) in records.items():
            with self.subTest(shape=name):
                event = self.normalized_event(record)
                self.assertEqual(event["provider"], provider)
                self.assertEqual(event["total_input_tokens"], total)
                self.assertEqual(event["denominator_status"], "valid")
                self.assertEqual(event["warnings"], [])
                self.assertEqual(
                    event["source_fields"]["cache_creation_input_tokens"], creation_path
                )

    def test_analyze_usage_logs_accepts_agreeing_anthropic_usage_spellings(self):
        # One alias per canonical counter, or equal duplicate aliases, do not
        # contradict each other; provenance keeps each raw alias.
        usage = {**self.anthropic_sdk_usage("snake"), **self.anthropic_sdk_usage("camel")}
        event = self.normalized_event({"provider": "anthropic", "usage": usage})
        self.assertEqual(event["total_input_tokens"], 12358)
        self.assertEqual(event["denominator_status"], "valid")
        self.assertEqual(event["warnings"], [])
        self.assertEqual(event["source_fields"], self.anthropic_sdk_source_fields("snake"))
        split = {
            "input_tokens": 70,
            "cache_read_input_tokens": 8192,
            "cacheCreationInputTokens": 4096,
            "output_tokens": 16,
        }
        for shape, record in {
            "explicit": {"provider": "anthropic", "usage": split},
            "unlabelled": {"usage": split},
        }.items():
            with self.subTest(split=shape):
                event = self.normalized_event(record)
                self.assertEqual(event["total_input_tokens"], 12358)
                self.assertEqual(event["denominator_status"], "valid")
                self.assertEqual(event["warnings"], [])
                self.assertEqual(
                    event["source_fields"],
                    {
                        **self.anthropic_sdk_source_fields("snake"),
                        "cache_creation_input_tokens": "usage.cacheCreationInputTokens",
                    },
                )

    def csv_usage(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "usage.csv"
            path.write_text(text)
            normalized = run_script("analyze_usage_logs.py", "--jsonl-normalized", path)
            summary = run_script("analyze_usage_logs.py", path)
        self.assertEqual(normalized.returncode, 0, normalized.stderr)
        self.assertEqual(summary.returncode, 0, summary.stderr)
        events = [json.loads(line) for line in normalized.stdout.splitlines()]
        return events, json.loads(summary.stdout)

    def test_analyze_usage_logs_reads_mixed_provider_sdk_csv(self):
        # One fixed CSV header can carry both the Bedrock write and the SDK
        # creation column; each row fills one, and a blank cell is absent.
        events, summary = self.csv_usage(
            "provider,inputTokens,cacheReadInputTokens,cacheCreationInputTokens,"
            "cacheWriteInputTokens,outputTokens\n"
            "bedrock,70,8192,,4096,16\n"
            "anthropic,70,8192,4096,,16\n"
        )
        writes = {"bedrock": "cacheWriteInputTokens", "anthropic": "cacheCreationInputTokens"}
        self.assertEqual([event["provider"] for event in events], list(writes))
        for event in events:
            with self.subTest(provider=event["provider"]):
                self.assertEqual(event["total_input_tokens"], 12358)
                self.assertEqual(event["denominator_status"], "valid")
                self.assertEqual(event["warnings"], [])
                self.assertEqual(
                    event["source_fields"],
                    {
                        **self.anthropic_sdk_source_fields("camel", ""),
                        "cache_creation_input_tokens": writes[event["provider"]],
                    },
                )
        self.assertEqual(summary["total_input_tokens"], 24716)
        self.assertEqual(summary["denominator_status"], "valid")
        self.assertEqual(summary["warnings"], [])
        self.assertEqual(summary["measured_cache_hit_ratio"], 0.6629)

    def test_analyze_usage_logs_reads_mixed_casing_sdk_csv(self):
        # Rows under one header may use different casing conventions; only
        # blank cells are absent, so real values, zero and conflicts survive.
        styles = ("snake", "camel", "pascal")
        header = [
            "provider",
            *(name for style in styles for name in self.ANTHROPIC_SDK_USAGE[style]),
            "cacheWriteInputTokens",
            "CacheWriteInputTokens",
        ]
        pascal_bedrock = self.anthropic_sdk_usage("pascal", (70, 8192, None, 16))
        valid = {
            "snake-zero": ("anthropic", self.anthropic_sdk_usage("snake", (70, 8192, 0, 16)),
                           8262, self.anthropic_sdk_source_fields("snake", "")),
            "camel": ("anthropic", self.anthropic_sdk_usage("camel"),
                      12358, self.anthropic_sdk_source_fields("camel", "")),
            "unlabelled-pascal": ("", self.anthropic_sdk_usage("pascal"),
                                  12358, self.anthropic_sdk_source_fields("pascal", "")),
            "bedrock-pascal": (
                "bedrock", {**pascal_bedrock, "CacheWriteInputTokens": 4096}, 12358,
                {**self.anthropic_sdk_source_fields("pascal", ""),
                 "cache_creation_input_tokens": "CacheWriteInputTokens"},
            ),
        }
        invalid = {
            "disagreeing": ("anthropic", {**self.anthropic_sdk_usage("snake"),
                                          "cacheCreationInputTokens": 1024}),
            "malformed": ("anthropic", self.anthropic_sdk_usage("camel", (70, 8192, "abc", 16))),
            "bedrock-creation": ("bedrock", {**self.anthropic_sdk_usage("camel"),
                                             "cacheWriteInputTokens": 4096}),
        }
        cases = [*valid.items(), *invalid.items()]
        lines = [",".join(header)]
        for _, (provider, counters, *_) in cases:
            values = {"provider": provider, **counters}
            lines.append(",".join(str(values.get(name, "")) for name in header))
        events, summary = self.csv_usage("\n".join(lines) + "\n")
        self.assertEqual(len(events), len(cases))
        for (name, case), event in zip(cases, events):
            with self.subTest(row=name):
                if name in valid:
                    self.assertEqual(event["total_input_tokens"], case[2])
                    self.assertEqual(event["denominator_status"], "valid")
                    self.assertEqual(event["warnings"], [])
                    self.assertEqual(event["source_fields"], case[3])
                else:
                    self.assertEqual(event["denominator_status"], "invalid")
                    self.assertIn(
                        "ANTHROPIC_SDK_USAGE_CONFLICT",
                        [warning["code"] for warning in event["warnings"]],
                    )
        self.assertEqual(summary["denominator_status"], "invalid")
        # A regular CSV without SDK creation columns keeps a blank cell's path.
        events, _ = self.csv_usage(
            "provider,input_tokens,cache_read_input_tokens,cache_creation_input_tokens,"
            "output_tokens\nanthropic,70,8192,,16\n"
        )
        self.assertEqual(events[0]["total_input_tokens"], 8262)
        self.assertEqual(events[0]["denominator_status"], "valid")
        self.assertEqual(
            events[0]["source_fields"], self.anthropic_sdk_source_fields("snake", "")
        )

    def test_analyze_usage_logs_treats_whitespace_sdk_csv_cells_as_blank(self):
        # Under an SDK-column header a whitespace-only optional counter cell is
        # absent exactly like an empty one; nonblank values and zero survive.
        header = (
            "provider,inputTokens,cacheReadInputTokens,cacheCreationInputTokens,"
            "cacheWriteInputTokens,outputTokens\n"
        )
        rows = ("bedrock,70,8192,{},4096,16\n"
                "anthropic,70,8192,4096,{},16\n"
                "anthropic,70,{},4096,{},16\n")
        blank, blank_summary = self.csv_usage(header + rows.format("", "", "", ""))
        for cell in (" ", "\t", "  "):
            with self.subTest(cell=repr(cell)):
                spaced, spaced_summary = self.csv_usage(header + rows.format(*[cell] * 4))
                self.assertEqual(spaced, blank)
                self.assertEqual(spaced_summary, blank_summary)
        self.assertEqual([event["denominator_status"] for event in blank], ["valid"] * 3)
        kept, _ = self.csv_usage(
            header + "anthropic,70, 0 ,4096, ,16\nanthropic,70, bad ,4096, ,16\n"
        )
        self.assertEqual(kept[0]["total_input_tokens"], 4166)
        self.assertEqual(kept[0]["denominator_status"], "valid")
        self.assertEqual(kept[0]["source_fields"]["cache_read_input_tokens"],
                         "cacheReadInputTokens")
        self.assertEqual(kept[1]["denominator_status"], "invalid")
        # Without an SDK creation column a whitespace cell keeps its path.
        events, _ = self.csv_usage(
            "provider,input_tokens,cache_read_input_tokens,cache_creation_input_tokens,"
            "output_tokens\nanthropic,70,8192, ,16\n"
        )
        self.assertEqual(events[0]["total_input_tokens"], 8262)
        self.assertEqual(events[0]["denominator_status"], "valid")
        self.assertEqual(
            events[0]["source_fields"], self.anthropic_sdk_source_fields("snake", "")
        )

    def test_analyze_usage_logs_reads_mixed_snake_and_bedrock_csv(self):
        # A fixed header mixing snake_case and Bedrock/SDK spellings without an
        # SDK creation column: each row's blank optional cells are absent.
        snake = self.anthropic_sdk_source_fields("snake", "")
        camel = {**self.anthropic_sdk_source_fields("camel", ""),
                 "cache_creation_input_tokens": "cacheWriteInputTokens"}
        for cell in ("", " "):
            with self.subTest(cell=repr(cell)):
                events, summary = self.csv_usage(
                    "provider,input_tokens,cache_read_input_tokens,"
                    "cache_creation_input_tokens,inputTokens,cacheReadInputTokens,"
                    "cacheWriteInputTokens,output_tokens,outputTokens\n"
                    "anthropic,70,8192,4096,{0},{0},{0},5,{0}\n"
                    "bedrock,{0},{0},{0},70,8192,4096,{0},5\n"
                    ",70,8192,4096,{0},{0},{0},5,{0}\n".format(cell)
                )
                expected = [("anthropic", snake), ("bedrock", camel),
                            ("anthropic-compatible", snake)]
                for event, (provider, fields) in zip(events, expected):
                    self.assertEqual(event["provider"], provider)
                    self.assertEqual(event["total_input_tokens"], 12358)
                    self.assertEqual(event["denominator_status"], "valid")
                    self.assertEqual(event["warnings"], [])
                    self.assertEqual(event["source_fields"], fields)
                self.assertEqual(summary["denominator_status"], "valid")
                self.assertEqual(summary["measured_cache_hit_ratio"], 0.6629)
        # Snake columns plus only an empty SDK outputTokens alias.
        for cell in ("", " "):
            with self.subTest(output_alias=repr(cell)):
                events, _ = self.csv_usage(
                    "provider,input_tokens,cache_read_input_tokens,"
                    "cache_creation_input_tokens,output_tokens,outputTokens\n"
                    f"anthropic,70,8192,4096,5,{cell}\n"
                )
                self.assertEqual(events[0]["total_input_tokens"], 12358)
                self.assertEqual(events[0]["denominator_status"], "valid")
                self.assertEqual(events[0]["warnings"], [])
                self.assertEqual(events[0]["source_fields"], snake)
        # Snake read/input beside one blank Bedrock write column is mixed too.
        for cell in ("", " "):
            with self.subTest(sparse=repr(cell)):
                events, _ = self.csv_usage(
                    "provider,input_tokens,cache_read_input_tokens,cacheWriteInputTokens\n"
                    f"anthropic,70,8192,{cell}\n"
                )
                self.assertEqual(events[0]["total_input_tokens"], 8262)
                self.assertEqual(events[0]["denominator_status"], "valid")
                self.assertEqual(events[0]["warnings"], [])
                self.assertEqual(
                    events[0]["source_fields"],
                    {**snake, "cache_creation_input_tokens": None, "output_tokens": None},
                )
        # Explicit Anthropic rows under shared-casing columns: a blank Bedrock
        # write is absent; the real Bedrock row keeps its write.
        for cell in ("", " "):
            with self.subTest(read_only_sdk=repr(cell)):
                events, _ = self.csv_usage(
                    "provider,inputTokens,cacheReadInputTokens,cacheWriteInputTokens\n"
                    f"anthropic,70,8192,{cell}\nbedrock,70,8192,4096\n"
                )
                shared = {**camel, "output_tokens": None}
                expected = [
                    ("anthropic", 8262, {**shared, "cache_creation_input_tokens": None}),
                    ("bedrock", 12358, shared),
                ]
                for event, (provider, total, fields) in zip(events, expected):
                    self.assertEqual(event["provider"], provider)
                    self.assertEqual(event["total_input_tokens"], total)
                    self.assertEqual(event["denominator_status"], "valid")
                    self.assertEqual(event["warnings"], [])
                    self.assertEqual(event["source_fields"], fields)
        # Single-shape Bedrock CSV keeps a blank cell's raw path.
        for cell in ("", " "):
            with self.subTest(single_shape=repr(cell)):
                events, _ = self.csv_usage(
                    "provider,inputTokens,cacheReadInputTokens,cacheWriteInputTokens,"
                    f"outputTokens\nbedrock,70,8192,{cell},16\n"
                )
                self.assertEqual(events[0]["total_input_tokens"], 8262)
                self.assertEqual(events[0]["denominator_status"], "valid")
                self.assertEqual(events[0]["source_fields"], camel)

    def test_analyze_usage_logs_accepts_empty_csv(self):
        # A zero-byte CSV has no header and no rows; it is empty input, not an error.
        events, summary = self.csv_usage("")
        self.assertEqual(events, [])
        self.assertEqual(summary["records"], 0)
        self.assertEqual(summary["warnings"], [])

    def test_analyze_usage_logs_reports_gemini_interactions_provenance(self):
        event = self.normalized_event(
            {
                "event_type": "step.stop",
                "metadata": {
                    "total_usage": {
                        "total_cached_tokens": 600,
                        "total_input_tokens": 1000,
                        "total_output_tokens": 100,
                    }
                },
            }
        )

        self.assertEqual(
            event["source_fields"],
            {
                "input_tokens": "metadata.total_usage.total_input_tokens",
                "cached_tokens": "metadata.total_usage.total_cached_tokens",
                "cache_read_input_tokens": None,
                "cache_creation_input_tokens": None,
                "cache_write_tokens": None,
                "output_tokens": "metadata.total_usage.total_output_tokens",
            },
        )
        self.assertEqual(event["denominator_status"], "valid")

    def test_analyze_usage_logs_reports_gemini_generate_content_provenance(self):
        event = self.normalized_event(
            {
                "provider": "gemini",
                "usageMetadata": {
                    "promptTokenCount": 1000,
                    "cachedContentTokenCount": 600,
                    "candidatesTokenCount": 100,
                },
            }
        )

        self.assertEqual(
            event["source_fields"],
            {
                "input_tokens": "usageMetadata.promptTokenCount",
                "cached_tokens": "usageMetadata.cachedContentTokenCount",
                "cache_read_input_tokens": None,
                "cache_creation_input_tokens": None,
                "cache_write_tokens": None,
                "output_tokens": "usageMetadata.candidatesTokenCount",
            },
        )
        self.assertEqual(event["denominator_status"], "valid")

    def test_analyze_usage_logs_adds_gemini_generate_content_thought_tokens(self):
        # GenerateContentResponse.usageMetadata reports candidatesTokenCount and
        # thoughtsTokenCount as disjoint addends of totalTokenCount; both bill
        # as output. A derived sum has no single raw path, so provenance is null.
        record = {
            "provider": "gemini",
            "model": "gemini-3-flash-preview",
            "usageMetadata": {
                "promptTokenCount": 20000,
                "cachedContentTokenCount": 18000,
                "candidatesTokenCount": 500,
                "thoughtsTokenCount": 8000,
                "totalTokenCount": 28500,
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "thoughts.jsonl"
            log_path.write_text(json.dumps(record))
            result = run_script("analyze_usage_logs.py", log_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads(result.stdout)
        self.assertEqual(summary["output_tokens"], 8500)
        self.assertEqual(summary["output_share"], 0.2982)
        self.assertEqual(summary["total_input_tokens"], 20000)
        self.assertEqual(summary["measured_cache_hit_ratio"], 0.9)
        self.assertEqual(summary["denominator_status"], "valid")

        event = self.normalized_event(record)
        self.assertEqual(event["output_tokens"], 8500)
        self.assertNotIn("usage_shape", event)
        self.assertEqual(
            event["source_fields"],
            {
                "input_tokens": "usageMetadata.promptTokenCount",
                "cached_tokens": "usageMetadata.cachedContentTokenCount",
                "cache_read_input_tokens": None,
                "cache_creation_input_tokens": None,
                "cache_write_tokens": None,
                "output_tokens": None,
            },
        )

    def test_analyze_usage_logs_counts_repeated_gemini_aliases_once(self):
        # The established alias rule reads snake_case first, so a differing
        # camelCase duplicate is ignored and each count is added once.
        for name, camel_offset in (("equal duplicates", 0), ("differing duplicates", 1)):
            with self.subTest(name):
                event = self.normalized_event(
                    {
                        "provider": "gemini",
                        "usage_metadata": {
                            "prompt_token_count": 1200,
                            "cached_content_token_count": 1050,
                            "tool_use_prompt_token_count": 300,
                            "candidatesTokenCount": 30 + camel_offset,
                            "candidates_token_count": 30,
                            "thoughtsTokenCount": 170 + camel_offset,
                            "thoughts_token_count": 170,
                            "total_token_count": 1700,
                        },
                    }
                )

                self.assertEqual(event["output_tokens"], 200)
                self.assertEqual(event["input_tokens"], 1200)
                self.assertEqual(event["cached_tokens"], 1050)
                self.assertIsNone(event["source_fields"]["output_tokens"])
                self.assertEqual(
                    event["source_fields"]["input_tokens"],
                    "usage_metadata.prompt_token_count",
                )
                self.assertEqual(event["denominator_status"], "valid")

    def test_analyze_usage_logs_guards_gemini_thought_output_operands(self):
        candidates = "usageMetadata.candidatesTokenCount"
        snake = "usage_metadata.candidates_token_count"
        cases = (
            ("snake pair", {"candidates_token_count": 500, "thoughts_token_count": 8000}, 8500, None),
            ("decimal strings", {"candidatesTokenCount": "500", "thoughtsTokenCount": "8000.0"}, 8500, None),
            ("large whole floats", {"candidatesTokenCount": 1e308, "thoughtsTokenCount": 1e308}, 2 * int(1e308), None),
            ("zero thoughts", {"candidatesTokenCount": 500, "thoughtsTokenCount": 0}, 500, None),
            ("zero candidates", {"candidatesTokenCount": 0, "thoughtsTokenCount": 8000}, 8000, None),
            ("absent thoughts", {"candidatesTokenCount": 500}, 500, candidates),
            ("absent snake thoughts", {"candidates_token_count": 500}, 500, snake),
            ("absent candidates", {"thoughtsTokenCount": 8000}, 0, None),
            ("fractional thoughts", {"candidatesTokenCount": 500, "thoughtsTokenCount": 2.5}, 500, candidates),
            ("negative thoughts", {"candidatesTokenCount": 500, "thoughtsTokenCount": -1}, 500, candidates),
            ("null thoughts", {"candidatesTokenCount": 500, "thoughtsTokenCount": None}, 500, candidates),
            ("boolean thoughts", {"candidatesTokenCount": 500, "thoughtsTokenCount": True}, 500, candidates),
            ("text thoughts", {"candidatesTokenCount": 500, "thoughtsTokenCount": "many"}, 500, candidates),
            ("negative candidates", {"candidatesTokenCount": -1, "thoughtsTokenCount": 8000}, 0, candidates),
            ("fractional candidates", {"candidatesTokenCount": 2.5, "thoughtsTokenCount": 8000}, 0, candidates),
            ("null candidates", {"candidatesTokenCount": None, "thoughtsTokenCount": 8000}, 0, candidates),
            ("boolean candidates", {"candidatesTokenCount": False, "thoughtsTokenCount": 8000}, 0, candidates),
            ("negative candidates, no thoughts", {"candidatesTokenCount": -5}, 0, candidates),
            ("fractional candidates, no thoughts", {"candidatesTokenCount": 2.5}, 0, candidates),
        )
        for name, counts, output, path in cases:
            with self.subTest(name):
                if any("_" in key for key in counts):
                    envelope, prompt = "usage_metadata", "prompt_token_count"
                else:
                    envelope, prompt = "usageMetadata", "promptTokenCount"
                event = self.normalized_event(
                    {"provider": "gemini", envelope: {prompt: 20000, **counts}}
                )
                self.assertEqual(event["provider"], "gemini")
                self.assertEqual(event["accounting_semantics"], "inclusive")
                self.assertEqual(event["output_tokens"], output)
                self.assertEqual(event["source_fields"]["output_tokens"], path)

    def test_analyze_usage_logs_reads_gemini_thoughts_from_selected_envelope_only(self):
        for extra in (
            {"usage": {"thoughtsTokenCount": 8000}},
            {"thoughtsTokenCount": 8000},
        ):
            with self.subTest(extra=extra):
                event = self.normalized_event(
                    {
                        "provider": "gemini",
                        "usageMetadata": {
                            "promptTokenCount": 20000,
                            "cachedContentTokenCount": 18000,
                            "candidatesTokenCount": 500,
                        },
                        **extra,
                    }
                )
                self.assertEqual(event["output_tokens"], 500)
                self.assertEqual(
                    event["source_fields"]["output_tokens"],
                    "usageMetadata.candidatesTokenCount",
                )

    def test_analyze_usage_logs_does_not_detect_gemini_from_thoughts_alone(self):
        for record in (
            {"usageMetadata": {"thoughtsTokenCount": 8000}},
            {"provider": "gemini", "usageMetadata": {"thoughtsTokenCount": 8000}},
        ):
            with self.subTest(record=record):
                event = self.normalized_event(record)
                self.assertEqual(event["accounting_semantics"], "ambiguous")
                self.assertEqual(event["output_tokens"], 0)
                self.assertIsNone(event["source_fields"]["output_tokens"])

    def test_analyze_usage_logs_keeps_gemini_interactions_output_unchanged(self):
        for key, names in (
            ("total_usage", ("total_input_tokens", "total_cached_tokens", "total_output_tokens", "total_thought_tokens")),
            ("totalUsage", ("totalInputTokens", "totalCachedTokens", "totalOutputTokens", "totalThoughtTokens")),
        ):
            with self.subTest(key=key):
                event = self.normalized_event(
                    {
                        "provider": "gemini",
                        "metadata": {
                            key: dict(zip(names, (20000, 18000, 500, 8000)))
                        },
                    }
                )
                prefix = f"metadata.{key}."
                self.assertEqual(event["output_tokens"], 500)
                self.assertEqual(event["input_tokens"], 20000)
                self.assertEqual(event["cached_tokens"], 18000)
                self.assertEqual(
                    event["source_fields"],
                    {
                        "input_tokens": prefix + names[0],
                        "cached_tokens": prefix + names[1],
                        "cache_read_input_tokens": None,
                        "cache_creation_input_tokens": None,
                        "cache_write_tokens": None,
                        "output_tokens": prefix + names[2],
                    },
                )
                self.assertEqual(event["denominator_status"], "valid")

    def test_analyze_usage_logs_reports_nested_wrapper_provenance(self):
        record = {
            "provider": "openrouter",
            "data": {
                "usage": {
                    "prompt_tokens": 1000,
                    "cached_tokens": 600,
                    "completion_tokens": 50,
                }
            },
        }

        event = self.normalized_event(record)
        overridden = self.normalized_event(record, "--accounting-mode", "inclusive")

        self.assertEqual(
            event["source_fields"],
            {
                "input_tokens": "data.usage.prompt_tokens",
                "cached_tokens": "data.usage.cached_tokens",
                "cache_read_input_tokens": None,
                "cache_creation_input_tokens": None,
                "cache_write_tokens": None,
                "output_tokens": "data.usage.completion_tokens",
            },
        )
        self.assertEqual(event["accounting_semantics"], "ambiguous")
        self.assertEqual(event["denominator_status"], "ambiguous")
        self.assertEqual(overridden["accounting_semantics"], "inclusive")
        self.assertEqual(overridden["denominator_status"], "valid")

    def test_analyze_usage_logs_marks_inclusive_contradiction_invalid(self):
        event = self.normalized_event(
            {
                "provider": "gemini",
                "usageMetadata": {
                    "promptTokenCount": 1000,
                    "cachedContentTokenCount": 1200,
                    "candidatesTokenCount": 100,
                },
            }
        )

        self.assertEqual(event["denominator_status"], "invalid")
        self.assertEqual(
            event["warnings"][0]["code"],
            "INCLUSIVE_CACHE_BREAKDOWN_EXCEEDS_INPUT",
        )
        self.assertEqual(event["warnings"][0]["field"], "cached_tokens")

    def test_analyze_usage_logs_aggregates_worst_denominator_status(self):
        valid_record = {
            "provider": "openai",
            "usage": {
                "input_tokens": 1000,
                "input_tokens_details": {"cached_tokens": 600},
                "output_tokens": 50,
            },
        }
        ambiguous_record = {
            "provider": "openrouter",
            "usage": {"input_tokens": 1000, "cached_tokens": 600},
        }
        invalid_record = {
            "provider": "gemini",
            "usageMetadata": {
                "promptTokenCount": 100,
                "cachedContentTokenCount": 900,
            },
        }

        def summarize(*records):
            with tempfile.TemporaryDirectory() as tmp:
                log_path = Path(tmp) / "usage.jsonl"
                log_path.write_text(
                    "\n".join(json.dumps(record) for record in records)
                )
                result = run_script("analyze_usage_logs.py", log_path)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        self.assertEqual(summarize(valid_record)["denominator_status"], "valid")
        self.assertEqual(
            summarize(valid_record, ambiguous_record)["denominator_status"],
            "ambiguous",
        )
        self.assertEqual(
            summarize(valid_record, ambiguous_record, invalid_record)[
                "denominator_status"
            ],
            "invalid",
        )

    def test_analyze_usage_logs_reports_ambiguous_denominator_without_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "empty.jsonl"
            log_path.write_text("")

            result = run_script("analyze_usage_logs.py", log_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["records"], 0)
        self.assertEqual(output["denominator_status"], "ambiguous")

    def test_analyze_usage_logs_marks_evidence_free_record_ambiguous(self):
        evidence_free_record = {
            "provider": "openai",
            "model": "gpt-5.4",
            "route": "responses-api",
        }
        valid_record = {
            "provider": "openai",
            "usage": {
                "input_tokens": 1000,
                "input_tokens_details": {"cached_tokens": 600},
                "output_tokens": 50,
            },
        }

        event = self.normalized_event(evidence_free_record)

        self.assertEqual(event["denominator_status"], "ambiguous")
        self.assertEqual(set(event["source_fields"].values()), {None})

        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "usage.jsonl"
            log_path.write_text(
                "\n".join(
                    json.dumps(record)
                    for record in (valid_record, evidence_free_record)
                )
            )
            result = run_script("analyze_usage_logs.py", log_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout)["denominator_status"], "ambiguous"
        )

    def test_analyze_usage_logs_keeps_additive_denominator_without_uncached_input(self):
        event = self.normalized_event(
            {
                "provider": "anthropic",
                "usage": {
                    "input_tokens": 0,
                    "cache_read_input_tokens": 800,
                    "output_tokens": 40,
                },
            }
        )

        self.assertEqual(event["total_input_tokens"], 800)
        self.assertEqual(event["denominator_status"], "valid")

    def test_analyze_usage_logs_marks_zero_denominator_ambiguous(self):
        event = self.normalized_event(
            {
                "provider": "openai",
                "usage": {"input_tokens": 0, "output_tokens": 40},
            }
        )

        self.assertEqual(event["total_input_tokens"], 0)
        self.assertEqual(event["denominator_status"], "ambiguous")

    def test_analyze_usage_logs_keeps_inclusive_contradiction_over_zero_input(self):
        event = self.normalized_event(
            {
                "provider": "gemini",
                "usageMetadata": {
                    "promptTokenCount": 0,
                    "cachedContentTokenCount": 900,
                },
            }
        )

        self.assertEqual(event["denominator_status"], "invalid")
        self.assertEqual(
            event["warnings"][0]["code"],
            "INCLUSIVE_CACHE_BREAKDOWN_EXCEEDS_INPUT",
        )

    def test_analyze_usage_logs_keeps_zero_valued_wrapper_alias_provenance(self):
        event = self.normalized_event(
            {
                "provider": "openrouter",
                "usage": {
                    "input_tokens": 1000,
                    "cached_tokens": 0,
                    "prompt_cache_hit_tokens": 0,
                    "output_tokens": 50,
                },
            }
        )

        self.assertEqual(event["cached_tokens"], 0)
        self.assertEqual(event["source_fields"]["cached_tokens"], "usage.cached_tokens")

    def test_analyze_usage_logs_flags_inclusive_override_contradiction(self):
        event = self.normalized_event(
            {
                "provider": "openrouter",
                "usage": {
                    "input_tokens": 100,
                    "cached_tokens": 400,
                    "output_tokens": 50,
                },
            },
            "--accounting-mode",
            "inclusive",
        )

        self.assertEqual(event["denominator_status"], "invalid")
        self.assertEqual(
            event["warnings"][0]["code"],
            "INCLUSIVE_CACHE_BREAKDOWN_EXCEEDS_INPUT",
        )
        self.assertEqual(event["warnings"][0]["field"], "cached_tokens")

    def test_analyze_usage_logs_flags_inclusive_read_aliases_exceeding_input(self):
        record = {
            "data": {
                "usage": {
                    "prompt_tokens": 1000,
                    "cached_tokens": 600,
                    "cache_read_tokens": 700,
                    "completion_tokens": 50,
                }
            }
        }

        event = self.normalized_event(record, "--accounting-mode", "inclusive")

        self.assertEqual(event["cached_tokens"], 600)
        self.assertEqual(event["cache_read_input_tokens"], 700)
        self.assertEqual(event["denominator_status"], "invalid")
        self.assertEqual(len(event["warnings"]), 1)
        self.assertEqual(
            event["warnings"][0]["code"],
            "INCLUSIVE_CACHE_BREAKDOWN_EXCEEDS_INPUT",
        )
        self.assertEqual(event["warnings"][0]["field"], "cache_benefit_tokens")

        with tempfile.TemporaryDirectory() as tmp:
            log_path = self.write_usage_log(tmp, (record,))
            result = run_script(
                "analyze_usage_logs.py", "--accounting-mode", "inclusive", log_path
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        totals = json.loads(result.stdout)
        self.assertEqual(totals["denominator_status"], "invalid")
        self.assertEqual(totals["cache_hit_ratio"], 1.3)

    def test_analyze_usage_logs_keeps_exact_inclusive_split_valid(self):
        event = self.normalized_event(
            {
                "data": {
                    "usage": {
                        "prompt_tokens": 1000,
                        "cached_tokens": 400,
                        "cache_read_tokens": 600,
                        "completion_tokens": 50,
                    }
                }
            },
            "--accounting-mode",
            "inclusive",
        )

        self.assertEqual(event["cache_benefit_tokens"], 1000)
        self.assertEqual(event["denominator_status"], "valid")
        self.assertEqual(event["warnings"], [])

    def test_analyze_usage_logs_flags_inclusive_write_total_exceeding_input(self):
        event = self.normalized_event(
            {
                "data": {
                    "usage": {
                        "prompt_tokens": 1000,
                        "cache_write_tokens": 600,
                        "cache_creation_input_tokens": 700,
                        "completion_tokens": 50,
                    }
                }
            },
            "--accounting-mode",
            "inclusive",
        )

        self.assertEqual(event["denominator_status"], "invalid")
        self.assertEqual(len(event["warnings"]), 1)
        self.assertEqual(
            event["warnings"][0]["code"],
            "INCLUSIVE_CACHE_BREAKDOWN_EXCEEDS_INPUT",
        )
        self.assertEqual(event["warnings"][0]["field"], "cache_write_total_tokens")

    def test_analyze_usage_logs_flags_inclusive_read_write_split_exceeding_input(self):
        event = self.normalized_event(
            {
                "data": {
                    "usage": {
                        "prompt_tokens": 1000,
                        "cached_tokens": 600,
                        "cache_write_tokens": 600,
                        "completion_tokens": 50,
                    }
                }
            },
            "--accounting-mode",
            "inclusive",
        )

        self.assertEqual(event["denominator_status"], "invalid")
        self.assertEqual(len(event["warnings"]), 1)
        self.assertEqual(
            event["warnings"][0]["code"],
            "INCLUSIVE_CACHE_BREAKDOWN_EXCEEDS_INPUT",
        )
        self.assertEqual(
            event["warnings"][0]["field"], "cache_accounted_input_tokens"
        )

    def test_analyze_usage_logs_prefers_individual_openai_breakdown_violation(self):
        event = self.normalized_event(
            {
                "provider": "openai",
                "usage": {
                    "input_tokens": 100,
                    "input_tokens_details": {
                        "cached_tokens": 120,
                        "cache_write_tokens": 90,
                    },
                    "output_tokens": 50,
                },
            }
        )

        self.assertEqual(event["denominator_status"], "invalid")
        self.assertEqual(len(event["warnings"]), 1)
        self.assertEqual(
            event["warnings"][0]["code"],
            "OPENAI_CACHE_BREAKDOWN_EXCEEDS_INPUT",
        )
        self.assertEqual(event["warnings"][0]["field"], "cached_tokens")

    def test_analyze_usage_logs_reports_flat_openai_provenance(self):
        event = self.normalized_event(
            {
                "provider": "openai",
                "input_tokens": 1000,
                "cached_tokens": 600,
                "cache_write_tokens": 200,
                "output_tokens": 50,
            }
        )

        self.assertEqual(
            event["source_fields"],
            {
                "input_tokens": "input_tokens",
                "cached_tokens": "cached_tokens",
                "cache_read_input_tokens": None,
                "cache_creation_input_tokens": None,
                "cache_write_tokens": "cache_write_tokens",
                "output_tokens": "output_tokens",
            },
        )
        self.assertEqual(event["denominator_status"], "valid")

    def test_analyze_usage_logs_reports_gemini_interactions_usage_envelope_provenance(
        self,
    ):
        event = self.normalized_event(
            {
                "provider": "gemini",
                "usage": {
                    "total_input_tokens": 1000,
                    "total_cached_tokens": 600,
                    "total_output_tokens": 100,
                },
            }
        )

        self.assertEqual(
            event["source_fields"],
            {
                "input_tokens": "usage.total_input_tokens",
                "cached_tokens": "usage.total_cached_tokens",
                "cache_read_input_tokens": None,
                "cache_creation_input_tokens": None,
                "cache_write_tokens": None,
                "output_tokens": "usage.total_output_tokens",
            },
        )
        self.assertEqual(event["denominator_status"], "valid")

    def test_analyze_usage_logs_rejects_non_canonical_extraction_fields(self):
        analyzer = load_script_module("analyze_usage_logs.py")

        with self.assertRaises(ValueError):
            analyzer.extraction(cached_token=(600, "usage.cached_token"))

        _, source_fields = analyzer.extraction(
            cached_tokens=(600, "usage.cached_tokens")
        )
        self.assertEqual(
            tuple(source_fields), tuple(analyzer.CANONICAL_USAGE_FIELDS)
        )

    def test_estimate_cache_roi_outputs_cost_delta_json(self):
        result = run_script(
            "estimate_cache_roi.py",
            "--static-tokens",
            "9000",
            "--dynamic-tokens",
            "300",
            "--output-tokens",
            "2000",
            "--requests",
            "100",
            "--hit-rate",
            "0.8",
            "--input-price-per-mtok",
            "2.0",
            "--cached-input-price-per-mtok",
            "0.2",
            "--output-price-per-mtok",
            "8.0",
        )

        self.assertEqual(result.returncode, 0)
        output = json.loads(result.stdout)
        self.assertEqual(output["requests"], 100)
        self.assertEqual(output["input_baseline_cost"], 1.86)
        self.assertEqual(output["input_with_cache_cost"], 0.564)
        self.assertEqual(output["output_cost"], 1.6)
        self.assertEqual(output["total_baseline_cost"], 3.46)
        self.assertEqual(output["total_with_cache_cost"], 2.164)
        self.assertEqual(output["input_savings"], 1.296)
        self.assertEqual(output["total_savings_pct"], 37.46)

    def test_estimate_cache_roi_prices_cache_writes(self):
        result = run_script(
            "estimate_cache_roi.py",
            "--static-tokens",
            "1000",
            "--dynamic-tokens",
            "100",
            "--output-tokens",
            "0",
            "--requests",
            "10",
            "--hit-rate",
            "0.5",
            "--cache-write-rate",
            "0.4",
            "--input-price-per-mtok",
            "1",
            "--cached-input-price-per-mtok",
            "0.1",
            "--cache-write-input-price-per-mtok",
            "3",
            "--output-price-per-mtok",
            "0",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["producer"], "estimate_cache_roi.py")
        self.assertEqual(output["cache_read_input_tokens"], 5000)
        self.assertEqual(output["cache_write_input_tokens"], 4000)
        self.assertEqual(output["ordinary_input_tokens"], 2000)
        self.assertEqual(output["cache_write_input_cost"], 0.012)
        self.assertEqual(output["total_baseline_cost"], 0.011)
        self.assertEqual(output["total_with_cache_cost"], 0.0145)
        self.assertEqual(output["total_savings"], -0.0035)

    def test_estimate_cache_roi_rejects_invalid_write_assumptions(self):
        common = (
            "--static-tokens",
            "1000",
            "--dynamic-tokens",
            "0",
            "--output-tokens",
            "0",
            "--requests",
            "10",
            "--input-price-per-mtok",
            "1",
            "--cached-input-price-per-mtok",
            "0.1",
            "--output-price-per-mtok",
            "0",
        )
        missing_price = run_script(
            "estimate_cache_roi.py",
            *common,
            "--hit-rate",
            "0.5",
            "--cache-write-rate",
            "0.2",
        )
        excess_rate = run_script(
            "estimate_cache_roi.py",
            *common,
            "--hit-rate",
            "0.8",
            "--cache-write-rate",
            "0.3",
            "--cache-write-input-price-per-mtok",
            "1",
        )

        self.assertEqual(missing_price.returncode, 2)
        self.assertIn("write price", missing_price.stderr)
        self.assertEqual(excess_rate.returncode, 2)
        self.assertIn("sum", excess_rate.stderr)

    def test_estimate_cache_roi_writes_only_uncached_static_prefix(self):
        common = (
            "--static-tokens", "1000", "--dynamic-tokens", "1000",
            "--output-tokens", "0", "--requests", "1",
            "--hit-rate", "0.8", "--input-price-per-mtok", "1",
            "--cached-input-price-per-mtok", "0.1",
            "--cache-write-input-price-per-mtok", "1.25",
            "--output-price-per-mtok", "0",
        )
        valid = run_script("estimate_cache_roi.py", *common, "--cache-write-rate", "0.2")
        excess = run_script("estimate_cache_roi.py", *common, "--cache-write-rate", "0.5")

        self.assertEqual(valid.returncode, 0, valid.stderr)
        output = json.loads(valid.stdout)
        self.assertEqual(output["cache_read_input_tokens"], 800)
        self.assertEqual(output["cache_write_input_tokens"], 200)
        self.assertEqual(output["ordinary_input_tokens"], 1000)
        self.assertEqual(excess.returncode, 2)
        self.assertIn("sum", excess.stderr)

    def test_render_audit_report_outputs_markdown_from_usage_fixture(self):
        result = run_script(
            "render_audit_report.py",
            "--usage-log",
            FIXTURES / "openai" / "repeated_prefix_usage.jsonl",
            "--provider",
            "openai",
            "--engine",
            "Responses API",
            "--finding",
            "fixtures/openai/repeated_prefix_usage.jsonl:1 | low | openai | cold request has zero cached tokens | first request pays full prefill | warm repeated prefix before measuring steady state | confirm warm cached_tokens increase",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("# Prompt Cache Audit", result.stdout)
        self.assertIn("## Executive Summary", result.stdout)
        self.assertIn("## Findings", result.stdout)
        self.assertIn("## Expected Impact", result.stdout)
        self.assertIn("Cache hit ratio: 0.5962", result.stdout)
        self.assertIn("Measurement change: unknown", result.stdout)
        self.assertIn("Prompt behavior change: unknown", result.stdout)
        self.assertIn("Provider/routing change: unknown", result.stdout)
        self.assertIn("Confidence: low", result.stdout)
        self.assertIn("Do first: analyze usage logs and validate prefix stability", result.stdout)
        self.assertIn(
            "Do not do yet: make provider/routing changes without telemetry",
            result.stdout,
        )
        self.assertIn("cold request has zero cached tokens", result.stdout)

    def test_render_audit_report_outputs_json_from_usage_fixture(self):
        result = run_script(
            "render_audit_report.py",
            "--json",
            "--usage-log",
            FIXTURES / "openai" / "repeated_prefix_usage.jsonl",
            "--provider",
            "openai",
            "--engine",
            "Responses API",
            "--finding",
            "AP-1 | low | openai | fixture finding | impact | fix | validation",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["provider"], "openai")
        self.assertEqual(output["engine"], "Responses API")
        self.assertEqual(output["measurement_change"], "unknown")
        self.assertEqual(output["prompt_behavior_change"], "unknown")
        self.assertEqual(output["provider_routing_change"], "unknown")
        self.assertEqual(output["confidence"], "low")
        self.assertEqual(
            output["do_first"],
            "analyze usage logs and validate prefix stability",
        )
        self.assertEqual(
            output["do_not_do_yet"],
            "make provider/routing changes without telemetry",
        )
        self.assertEqual(output["usage"]["cache_hit_ratio"], 0.5962)
        self.assertEqual(output["findings"][0]["severity"], "low")

    def test_render_audit_report_preserves_extended_finding_contract(self):
        finding = " | ".join(
            [
                "app/services/llm/client.py:124",
                "medium",
                "openrouter",
                "dynamic opening message fragments route locality",
                "code shows session_id in the first user message",
                "confirmed from code",
                "medium",
                "matters when the operation has repeated long prefixes",
                "can split sticky-route cache families",
                "add observability without changing prompt behavior",
                "test a stable operation anchor on one hot path",
                "compare routed provider/model, cached_tokens, and cache_write_tokens",
                "do not add cache_control or pin providers yet",
            ]
        )
        result = run_script(
            "render_audit_report.py",
            "--json",
            "--usage-log",
            FIXTURES / "openai" / "repeated_prefix_usage.jsonl",
            "--provider",
            "openrouter",
            "--engine",
            "Chat Completions",
            "--finding",
            finding,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        parsed = output["findings"][0]
        self.assertEqual(parsed["source"], "app/services/llm/client.py:124")
        self.assertEqual(parsed["evidence"], "code shows session_id in the first user message")
        self.assertEqual(parsed["evidence_type"], "confirmed from code")
        self.assertEqual(parsed["confidence"], "medium")
        self.assertEqual(
            parsed["impact_condition"],
            "matters when the operation has repeated long prefixes",
        )
        self.assertEqual(
            parsed["safe_first_action"],
            "add observability without changing prompt behavior",
        )
        self.assertEqual(
            parsed["do_not_do_yet"],
            "do not add cache_control or pin providers yet",
        )

    def test_rendered_openai_report_matches_expected_fixture(self):
        finding = "fixtures/openai/repeated_prefix_usage.jsonl:1 | low | openai | cold request has zero cached tokens | first request pays full prefill | warm repeated prefix before measuring steady state | confirm warm cached_tokens increase"
        result = run_script(
            "render_audit_report.py",
            "--usage-log",
            FIXTURES / "openai" / "repeated_prefix_usage.jsonl",
            "--provider",
            "openai",
            "--engine",
            "Responses API",
            "--finding",
            finding,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        expected = (FIXTURES / "expected" / "report_openai.md").read_text()
        self.assertEqual(result.stdout, expected)

    def test_render_audit_report_distinguishes_unpriced_cache_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            usage_path = Path(tmp) / "usage.json"
            usage_path.write_text(
                json.dumps(
                    {
                        "provider": "openai",
                        "usage": {
                            "input_tokens": 1000,
                            "input_tokens_details": {
                                "cached_tokens": 500,
                                "cache_write_tokens": 250,
                            },
                            "output_tokens": 50,
                        },
                    }
                )
            )

            result = run_script("render_audit_report.py", "--usage-log", usage_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Cache read tokens: 500", result.stdout)
        self.assertIn("Cache write tokens: 250", result.stdout)
        self.assertIn("Cost impact: unknown (no pricing supplied)", result.stdout)

    def test_render_audit_report_accepts_estimator_roi(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            usage_path = tmp_path / "usage.json"
            usage_path.write_text(
                json.dumps(
                    {
                        "provider": "openai",
                        "usage": {
                            "input_tokens": 1000,
                            "input_tokens_details": {"cache_write_tokens": 800},
                            "output_tokens": 0,
                        },
                    }
                )
            )
            roi_result = run_script(
                "estimate_cache_roi.py",
                "--static-tokens",
                "1000",
                "--dynamic-tokens",
                "0",
                "--output-tokens",
                "0",
                "--requests",
                "10",
                "--hit-rate",
                "0.1",
                "--cache-write-rate",
                "0.8",
                "--input-price-per-mtok",
                "1",
                "--cached-input-price-per-mtok",
                "0.1",
                "--cache-write-input-price-per-mtok",
                "2",
                "--output-price-per-mtok",
                "0",
            )
            self.assertEqual(roi_result.returncode, 0, roi_result.stderr)
            roi_path = tmp_path / "roi.json"
            roi_path.write_text(roi_result.stdout)

            result = run_script(
                "render_audit_report.py",
                "--usage-log",
                usage_path,
                "--roi-json",
                roi_path,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Cost impact: increased cost", result.stdout)
        self.assertIn("Priced Cache Scenario", result.stdout)

    def test_render_audit_report_rejects_untrusted_roi_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            usage_path = tmp_path / "usage.json"
            usage_path.write_text(json.dumps({"usage": {"input_tokens": 10}}))
            roi_path = tmp_path / "roi.json"
            roi_path.write_text(
                json.dumps(
                    {
                        "producer": "other.py",
                        "schema_version": 1,
                        "total_baseline_cost": 1,
                        "total_with_cache_cost": 0.5,
                        "total_savings": 0.5,
                        "pricing": {},
                    }
                )
            )

            result = run_script(
                "render_audit_report.py",
                "--usage-log",
                usage_path,
                "--roi-json",
                roi_path,
            )

        self.assertEqual(result.returncode, 2)
        self.assertIn("producer", result.stderr)

    @staticmethod
    def write_usage_log(directory, records):
        path = Path(directory) / "usage.jsonl"
        path.write_text("\n".join(json.dumps(record) for record in records))
        return path

    AMBIGUOUS_USAGE_RECORDS = (
        {
            "provider": "openai",
            "usage": {
                "input_tokens": 1000,
                "input_tokens_details": {"cached_tokens": 600},
                "output_tokens": 50,
            },
        },
        {"provider": "openai", "model": "gpt-5.4", "route": "responses-api"},
    )
    INVALID_USAGE_RECORDS = (
        {
            "provider": "gemini",
            "usageMetadata": {
                "promptTokenCount": 100,
                "cachedContentTokenCount": 900,
                "candidatesTokenCount": 10,
            },
        },
    )
    UNKNOWN_WRAPPER_USAGE_RECORDS = (
        {
            "data": {
                "usage": {
                    "prompt_tokens": 1000,
                    "cached_tokens": 600,
                    "completion_tokens": 50,
                }
            }
        },
    )
    CONTRADICTORY_WRAPPER_USAGE_RECORDS = (
        {
            "data": {
                "usage": {
                    "prompt_tokens": 100,
                    "cached_tokens": 900,
                    "completion_tokens": 10,
                }
            }
        },
    )
    AGGREGATE_CONTRADICTORY_WRAPPER_USAGE_RECORDS = (
        {
            "data": {
                "usage": {
                    "prompt_tokens": 1000,
                    "cached_tokens": 600,
                    "cache_read_tokens": 700,
                    "completion_tokens": 50,
                }
            }
        },
    )
    VALID_USAGE_RECORDS = (
        {
            "provider": "anthropic",
            "usage": {
                "input_tokens": 400,
                "cache_read_input_tokens": 600,
                "cache_creation_input_tokens": 100,
                "output_tokens": 50,
            },
        },
    )
    ROI_JSON = {
        "producer": "estimate_cache_roi.py",
        "schema_version": 1,
        "pricing": {},
        "cache_read_input_cost": 0.1,
        "cache_write_input_cost": 0.0,
        "total_baseline_cost": 1.0,
        "total_with_cache_cost": 0.5,
        "total_savings": 0.5,
    }

    def write_roi_json(self, directory):
        path = Path(directory) / "roi.json"
        path.write_text(json.dumps(self.ROI_JSON))
        return path

    def test_render_audit_report_keeps_unknown_wrapper_ambiguous_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            usage_path = self.write_usage_log(
                tmp, self.UNKNOWN_WRAPPER_USAGE_RECORDS
            )
            json_result = run_script(
                "render_audit_report.py", "--json", "--usage-log", usage_path
            )
            pass_result = run_script(
                "render_audit_report.py",
                "--usage-log",
                usage_path,
                "--usage-accounting",
                "pass",
            )

        self.assertEqual(json_result.returncode, 0, json_result.stderr)
        output = json.loads(json_result.stdout)
        self.assertEqual(output["usage"]["denominator_status"], "ambiguous")
        self.assertEqual(output["clinic_summary"]["usage_accounting"], "warning")
        self.assertEqual(pass_result.returncode, 2, pass_result.stdout)
        self.assertIn("usage_accounting", pass_result.stderr)

    def test_render_audit_report_accepts_operator_supplied_accounting_mode(self):
        for mode in ("inclusive", "additive"):
            with self.subTest(mode=mode):
                with tempfile.TemporaryDirectory() as tmp:
                    usage_path = self.write_usage_log(
                        tmp, self.UNKNOWN_WRAPPER_USAGE_RECORDS
                    )
                    result = run_script(
                        "render_audit_report.py",
                        "--json",
                        "--usage-log",
                        usage_path,
                        "--accounting-mode",
                        mode,
                        "--usage-accounting",
                        "pass",
                    )

                self.assertEqual(result.returncode, 0, result.stderr)
                output = json.loads(result.stdout)
                self.assertEqual(output["usage"]["denominator_status"], "valid")
                self.assertEqual(
                    output["clinic_summary"]["usage_accounting"], "pass"
                )

    def test_render_audit_report_rejects_pass_on_inclusive_contradiction(self):
        with tempfile.TemporaryDirectory() as tmp:
            usage_path = self.write_usage_log(
                tmp, self.CONTRADICTORY_WRAPPER_USAGE_RECORDS
            )
            json_result = run_script(
                "render_audit_report.py",
                "--json",
                "--usage-log",
                usage_path,
                "--accounting-mode",
                "inclusive",
            )
            pass_result = run_script(
                "render_audit_report.py",
                "--usage-log",
                usage_path,
                "--accounting-mode",
                "inclusive",
                "--usage-accounting",
                "pass",
            )

        self.assertEqual(json_result.returncode, 0, json_result.stderr)
        output = json.loads(json_result.stdout)
        self.assertEqual(output["usage"]["denominator_status"], "invalid")
        self.assertEqual(output["clinic_summary"]["usage_accounting"], "fail")
        self.assertEqual(pass_result.returncode, 2, pass_result.stdout)
        self.assertIn("usage_accounting", pass_result.stderr)

    def test_render_audit_report_rejects_pass_on_aggregate_inclusive_contradiction(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            usage_path = self.write_usage_log(
                tmp, self.AGGREGATE_CONTRADICTORY_WRAPPER_USAGE_RECORDS
            )
            json_result = run_script(
                "render_audit_report.py",
                "--json",
                "--usage-log",
                usage_path,
                "--accounting-mode",
                "inclusive",
            )
            markdown_result = run_script(
                "render_audit_report.py",
                "--usage-log",
                usage_path,
                "--accounting-mode",
                "inclusive",
            )
            pass_result = run_script(
                "render_audit_report.py",
                "--usage-log",
                usage_path,
                "--accounting-mode",
                "inclusive",
                "--usage-accounting",
                "pass",
            )

        self.assertEqual(json_result.returncode, 0, json_result.stderr)
        output = json.loads(json_result.stdout)
        self.assertEqual(output["usage"]["denominator_status"], "invalid")
        self.assertEqual(output["usage"]["cache_hit_ratio"], 1.3)
        self.assertEqual(output["clinic_summary"]["usage_accounting"], "fail")
        self.assertEqual(markdown_result.returncode, 0, markdown_result.stderr)
        self.assertIn(
            "- Cache hit ratio: 1.3 (non-decision-grade; denominator invalid)",
            markdown_result.stdout,
        )
        self.assertIn(
            "(usage ratio non-decision-grade; denominator invalid)",
            markdown_result.stdout,
        )
        self.assertEqual(pass_result.returncode, 2, pass_result.stdout)
        self.assertIn("usage_accounting", pass_result.stderr)

    def test_render_audit_report_rejects_unknown_accounting_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            usage_path = self.write_usage_log(
                tmp, self.UNKNOWN_WRAPPER_USAGE_RECORDS
            )
            result = run_script(
                "render_audit_report.py",
                "--usage-log",
                usage_path,
                "--accounting-mode",
                "guess",
            )

        self.assertEqual(result.returncode, 2)
        self.assertIn("--accounting-mode", result.stderr)
        self.assertIn("invalid choice", result.stderr)

    def test_render_audit_report_qualifies_cost_lines_on_bad_denominator(self):
        cases = (
            (self.AMBIGUOUS_USAGE_RECORDS, "ambiguous"),
            (self.INVALID_USAGE_RECORDS, "invalid"),
        )
        for records, denominator in cases:
            with self.subTest(denominator=denominator):
                with tempfile.TemporaryDirectory() as tmp:
                    usage_path = self.write_usage_log(tmp, records)
                    roi_path = self.write_roi_json(tmp)
                    result = run_script(
                        "render_audit_report.py",
                        "--usage-log",
                        usage_path,
                        "--roi-json",
                        roi_path,
                    )

                self.assertEqual(result.returncode, 0, result.stderr)
                qualifier = (
                    f"(usage ratio non-decision-grade; denominator {denominator})"
                )
                self.assertIn(
                    f"- Cost impact: savings of $0.500000 {qualifier}",
                    result.stdout,
                )
                self.assertIn(
                    f"- Assessment: savings of $0.500000 {qualifier}",
                    result.stdout,
                )
                self.assertIn("estimates $0.500000 in savings", result.stdout)
                self.assertIn("must not support a savings claim", result.stdout)

    def test_render_audit_report_keeps_plain_cost_lines_on_valid_denominator(self):
        with tempfile.TemporaryDirectory() as tmp:
            usage_path = self.write_usage_log(tmp, self.VALID_USAGE_RECORDS)
            roi_path = self.write_roi_json(tmp)
            result = run_script(
                "render_audit_report.py",
                "--usage-log",
                usage_path,
                "--roi-json",
                roi_path,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("- Cost impact: savings of $0.500000\n", result.stdout)
        self.assertIn("- Assessment: savings of $0.500000\n", result.stdout)
        self.assertNotIn("non-decision-grade", result.stdout)

    def test_render_audit_report_canonicalizes_cache_planes_and_clinic_statuses(self):
        result = run_script(
            "render_audit_report.py",
            "--json",
            "--usage-log",
            FIXTURES / "openai" / "repeated_prefix_usage.jsonl",
            "--cache-plane",
            "engine_kv",
            "--cache-plane",
            "gateway_response",
            "--cache-plane",
            "engine_kv",
            "--cache-plane",
            "provider_prompt",
            "--applicability",
            "pass",
            "--prefix-stability",
            "warning",
            "--isolation",
            "not_applicable",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(
            output["cache_planes"],
            ["gateway_response", "provider_prompt", "engine_kv"],
        )
        self.assertEqual(
            output["clinic_summary"],
            {
                "applicability": "pass",
                "evidence_quality": "unknown",
                "prefix_stability": "warning",
                "usage_accounting": "unknown",
                "routing_locality": "unknown",
                "economics": "unknown",
                "isolation": "not_applicable",
            },
        )

        markdown_result = run_script(
            "render_audit_report.py",
            "--usage-log",
            FIXTURES / "openai" / "repeated_prefix_usage.jsonl",
            "--cache-plane",
            "engine_kv",
            "--cache-plane",
            "gateway_response",
            "--cache-plane",
            "engine_kv",
            "--cache-plane",
            "provider_prompt",
        )
        self.assertEqual(markdown_result.returncode, 0, markdown_result.stderr)
        self.assertIn(
            "Cache planes: gateway_response, provider_prompt, engine_kv",
            markdown_result.stdout,
        )

    def test_render_audit_report_markdown_renders_unknown_clinic_summary(self):
        result = run_script(
            "render_audit_report.py",
            "--usage-log",
            FIXTURES / "openai" / "repeated_prefix_usage.jsonl",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("## Cache Clinic Summary", result.stdout)
        self.assertLess(
            result.stdout.index("## Cache Clinic Summary"),
            result.stdout.index("## Findings"),
        )
        self.assertIn("Cache planes: unknown", result.stdout)
        for label in (
            "Applicability",
            "Evidence quality",
            "Prefix stability",
            "Usage accounting",
            "Routing locality",
            "Economics",
            "Isolation",
        ):
            self.assertIn(f"- {label}: unknown", result.stdout)

    def test_render_audit_report_rejects_invalid_clinic_choices(self):
        usage_log = FIXTURES / "openai" / "repeated_prefix_usage.jsonl"

        bad_status = run_script(
            "render_audit_report.py",
            "--usage-log",
            usage_log,
            "--economics",
            "excellent",
        )
        bad_plane = run_script(
            "render_audit_report.py",
            "--usage-log",
            usage_log,
            "--cache-plane",
            "cdn_cache",
        )

        self.assertEqual(bad_status.returncode, 2)
        self.assertIn("--economics", bad_status.stderr)
        self.assertIn("invalid choice", bad_status.stderr)
        self.assertEqual(bad_plane.returncode, 2)
        self.assertIn("--cache-plane", bad_plane.stderr)
        self.assertIn("invalid choice", bad_plane.stderr)

    def test_render_audit_report_rejects_pass_usage_accounting_on_bad_denominator(self):
        for records in (self.AMBIGUOUS_USAGE_RECORDS, self.INVALID_USAGE_RECORDS):
            with self.subTest(records=records):
                with tempfile.TemporaryDirectory() as tmp:
                    usage_path = self.write_usage_log(tmp, records)
                    result = run_script(
                        "render_audit_report.py",
                        "--usage-log",
                        usage_path,
                        "--usage-accounting",
                        "pass",
                    )

                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn("usage_accounting", result.stderr)

    def test_render_audit_report_derives_usage_accounting_from_denominator(self):
        cases = (
            (self.AMBIGUOUS_USAGE_RECORDS, "ambiguous", "warning"),
            (self.INVALID_USAGE_RECORDS, "invalid", "fail"),
        )
        for records, denominator, expected_status in cases:
            with self.subTest(denominator=denominator):
                with tempfile.TemporaryDirectory() as tmp:
                    usage_path = self.write_usage_log(tmp, records)
                    json_result = run_script(
                        "render_audit_report.py",
                        "--json",
                        "--usage-log",
                        usage_path,
                    )
                    markdown_result = run_script(
                        "render_audit_report.py",
                        "--usage-log",
                        usage_path,
                    )

                self.assertEqual(json_result.returncode, 0, json_result.stderr)
                output = json.loads(json_result.stdout)
                self.assertEqual(output["usage"]["denominator_status"], denominator)
                self.assertEqual(
                    output["clinic_summary"]["usage_accounting"], expected_status
                )
                self.assertNotIn("Observed cache benefit on", output["expected_impact"])
                self.assertIn(denominator, output["expected_impact"])
                self.assertIn("must not support a savings claim", output["expected_impact"])

                self.assertEqual(markdown_result.returncode, 0, markdown_result.stderr)
                self.assertIn(
                    f"- Usage accounting: {expected_status}", markdown_result.stdout
                )
                self.assertIn(
                    f"Usage denominator status: {denominator}", markdown_result.stdout
                )
                self.assertRegex(
                    markdown_result.stdout,
                    rf"Cache hit ratio: .*non-decision-grade; denominator {denominator}",
                )
                self.assertNotIn("Observed cache benefit on", markdown_result.stdout)

    def test_render_audit_report_qualifies_empty_evidence_ratio(self):
        with tempfile.TemporaryDirectory() as tmp:
            usage_path = self.write_usage_log(tmp, ())
            result = run_script(
                "render_audit_report.py",
                "--usage-log",
                usage_path,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "Cache hit ratio: 0 (non-decision-grade; denominator ambiguous)",
            result.stdout,
        )

    def test_render_audit_report_keeps_denominator_caveat_with_roi(self):
        with tempfile.TemporaryDirectory() as tmp:
            usage_path = self.write_usage_log(tmp, self.INVALID_USAGE_RECORDS)
            roi_path = Path(tmp) / "roi.json"
            roi_path.write_text(
                json.dumps(
                    {
                        "producer": "estimate_cache_roi.py",
                        "schema_version": 1,
                        "pricing": {},
                        "cache_read_input_cost": 0.1,
                        "cache_write_input_cost": 0.0,
                        "total_baseline_cost": 1.0,
                        "total_with_cache_cost": 0.5,
                        "total_savings": 0.5,
                    }
                )
            )
            result = run_script(
                "render_audit_report.py",
                "--usage-log",
                usage_path,
                "--roi-json",
                roi_path,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("estimates $0.500000 in savings", result.stdout)
        self.assertIn("Usage denominator status is invalid", result.stdout)
        self.assertIn("must not support a savings claim", result.stdout)

    def test_render_audit_report_has_no_aggregate_clinic_rollup(self):
        with tempfile.TemporaryDirectory() as tmp:
            usage_path = self.write_usage_log(tmp, self.INVALID_USAGE_RECORDS)
            json_result = run_script(
                "render_audit_report.py",
                "--json",
                "--usage-log",
                usage_path,
                "--cache-plane",
                "engine_kv",
                "--applicability",
                "pass",
            )
            markdown_result = run_script(
                "render_audit_report.py",
                "--usage-log",
                usage_path,
                "--cache-plane",
                "engine_kv",
                "--applicability",
                "pass",
            )

        self.assertEqual(json_result.returncode, 0, json_result.stderr)
        output = json.loads(json_result.stdout)
        forbidden = ("score", "rank", "grade", "percentage", "rollup", "traffic_light")
        def nested_keys(value):
            if isinstance(value, dict):
                for key, child in value.items():
                    yield key
                    yield from nested_keys(child)
            elif isinstance(value, list):
                for child in value:
                    yield from nested_keys(child)

        for key in nested_keys(output):
            self.assertFalse(
                any(
                    f"clinic_{token}" in key or f"{token}_clinic" in key
                    for token in forbidden
                ),
                f"unexpected aggregate key: {key}",
            )
        self.assertEqual(json_result.returncode, 0)

        self.assertEqual(markdown_result.returncode, 0, markdown_result.stderr)
        lowered = markdown_result.stdout.lower()
        for token in ("clinic score", "overall score", "clinic grade", "clinic rank"):
            self.assertNotIn(token, lowered)

    def test_extract_llm_calls_finds_provider_signals(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            source = tmp_path / "src" / "llm.py"
            source.parent.mkdir()
            source.write_text(
                "\n".join(
                    [
                        "from openai import OpenAI",
                        "client = OpenAI()",
                        "def call(messages):",
                        "    return client.responses.create(model='gpt-5.4', input=messages)",
                    ]
                )
            )
            ignored = tmp_path / ".git" / "ignored.py"
            ignored.parent.mkdir()
            ignored.write_text("client.responses.create(model='gpt-5.4', input='x')")

            result = run_script("extract_llm_calls.py", tmp_path)

            self.assertEqual(result.returncode, 0)
            output = json.loads(result.stdout)
            self.assertEqual(output["files_scanned"], 1)
            self.assertEqual(output["matches"], 2)
            self.assertEqual(output["providers"]["openai"], 2)
            self.assertEqual(output["findings"][0]["path"], "src/llm.py")

    def test_extract_llm_calls_does_not_read_symlink_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "project"
            outside = tmp_path / "outside"
            (root / "src").mkdir(parents=True)
            outside.mkdir()
            (root / "src" / "llm.py").write_text("from openai import OpenAI\n")
            (root / "Makefile").write_text("serve: # vllm\n")
            (root / ".env").write_text("OPENROUTER_API_KEY=internal-secret\n")
            (outside / "private.py").write_text("OPENROUTER_API_KEY=outside-secret\n")
            (outside / "private.env").write_text("cache_control=outside-env\n")
            (outside / "nested.py").write_text("import anthropic\n")
            try:
                (root / "config.py").symlink_to(outside / "private.py")
                (root / "Dockerfile").symlink_to(outside / "private.env")
                (root / "settings.py").symlink_to(root / ".env")
                (root / "broken.py").symlink_to(outside / "missing.py")
                (root / "linked-dir").symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlinks unavailable: {exc}")

            result = run_script("extract_llm_calls.py", root)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["files_scanned"], 2)
        self.assertEqual(output["providers"], {"openai": 1, "vllm": 1})
        self.assertEqual(
            {finding["path"] for finding in output["findings"]},
            {"src/llm.py", "Makefile"},
        )
        self.assertNotIn("outside-secret", result.stdout)
        self.assertNotIn("internal-secret", result.stdout)

    def test_extract_llm_calls_rejects_file_replaced_after_discovery(self):
        module = load_script_module("extract_llm_calls.py")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "project"
            root.mkdir()
            outside = tmp_path / "outside.py"
            outside.write_text("OPENROUTER_API_KEY=outside-secret\n")
            candidate = root / "config.py"
            candidate.write_text("from openai import OpenAI\n")
            try:
                probe = root / "probe.py"
                probe.symlink_to(outside)
                probe.unlink()
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlinks unavailable: {exc}")

            discovered = module.iter_files

            def replace_after_discovery(scan_root):
                for path in discovered(scan_root):
                    path.unlink()
                    path.symlink_to(outside)
                    yield path

            module.iter_files = replace_after_discovery
            output = module.find_matches(root)

        self.assertEqual(output["files_scanned"], 0)
        self.assertEqual(output["findings"], [])

    def test_extract_llm_calls_rejects_parent_replaced_after_discovery(self):
        module = load_script_module("extract_llm_calls.py")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "project"
            source_dir = root / "src"
            source_dir.mkdir(parents=True)
            (source_dir / "llm.py").write_text("from openai import OpenAI\n")
            outside = tmp_path / "outside"
            outside.mkdir()
            (outside / "llm.py").write_text("OPENROUTER_API_KEY=outside-secret\n")
            try:
                probe = root / "probe.py"
                probe.symlink_to(outside / "llm.py")
                probe.unlink()
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlinks unavailable: {exc}")

            discovered = module.iter_files

            def replace_parent_after_discovery(scan_root):
                for path in discovered(scan_root):
                    source_dir.rename(root / "retired-src")
                    source_dir.symlink_to(outside, target_is_directory=True)
                    yield path

            module.iter_files = replace_parent_after_discovery
            output = module.find_matches(root)

        self.assertEqual(output["files_scanned"], 0)
        self.assertEqual(output["findings"], [])

    def test_extract_llm_calls_rejects_root_replaced_before_open(self):
        module = load_script_module("extract_llm_calls.py")
        if not (hasattr(module.os, "O_NOFOLLOW") and module.os.open in module.os.supports_dir_fd):
            self.skipTest("descriptor-anchored opens unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "project"
            root.mkdir()
            (root / "app.py").write_text("from openai import OpenAI\n")
            outside = tmp_path / "outside"
            outside.mkdir()
            (outside / "app.py").write_text("OPENROUTER_API_KEY=outside-secret\n")
            original_open_root = module.open_root_directory
            swapped = False

            def replace_root_on_open(path):
                nonlocal swapped
                swapped = True
                root.rename(tmp_path / "retired-project")
                root.symlink_to(outside, target_is_directory=True)
                return original_open_root(path)

            module.open_root_directory = replace_root_on_open
            try:
                output = module.find_matches(root)
            finally:
                module.open_root_directory = original_open_root

        self.assertTrue(swapped)
        self.assertEqual(output["files_scanned"], 0)
        self.assertEqual(output["findings"], [])

    def test_extract_llm_calls_rejects_ancestor_replaced_before_open(self):
        module = load_script_module("extract_llm_calls.py")
        if not (hasattr(module.os, "O_NOFOLLOW") and module.os.open in module.os.supports_dir_fd):
            self.skipTest("descriptor-anchored opens unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            base = tmp_path / "base"
            root = base / "project"
            root.mkdir(parents=True)
            (root / "app.py").write_text("from openai import OpenAI\n")
            outside = tmp_path / "outside"
            (outside / "project").mkdir(parents=True)
            (outside / "project" / "app.py").write_text(
                "OPENROUTER_API_KEY=outside-secret\n"
            )
            original_open_root = module.open_root_directory
            swapped = False

            def replace_ancestor_on_open(path):
                nonlocal swapped
                swapped = True
                base.rename(tmp_path / "retired-base")
                base.symlink_to(outside, target_is_directory=True)
                return original_open_root(path)

            module.open_root_directory = replace_ancestor_on_open
            try:
                output = module.find_matches(root)
            finally:
                module.open_root_directory = original_open_root

        self.assertTrue(swapped)
        self.assertEqual(output["files_scanned"], 0)
        self.assertEqual(output["findings"], [])

    def test_extract_llm_calls_portable_open_rejects_swapped_root(self):
        module = load_script_module("extract_llm_calls.py")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp).resolve()
            root = tmp_path / "project"
            root.mkdir()
            source = root / "app.py"
            source.write_text("from openai import OpenAI\n")
            self.assertEqual(
                module.read_source_lines(root, source, None),
                ["from openai import OpenAI"],
            )
            outside = tmp_path / "outside"
            outside.mkdir()
            (outside / "app.py").write_text("OPENROUTER_API_KEY=outside-secret\n")
            try:
                root.rename(tmp_path / "retired-project")
                root.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlinks unavailable: {exc}")

            lines = module.read_source_lines(root, source, None)

        self.assertIsNone(lines)

    def test_extract_llm_calls_elides_arbitrary_source_shapes_from_json(self):
        cases = {
            "serve.sh": (
                "VLLM_API_KEY=48915732 vllm serve model --enable-prefix-caching",
                "vllm serve model --api-key 1234567890 --enable-prefix-caching",
                'AUTH_TOKEN=00000000 vllm serve model --prefix-caching-hash-algo sha256',
                'api_key: str = "sk-type-SECRET-01" vllm serve model',
                'if os.environ["OPENAI_API_KEY"] == "sk-eq-SECRET-02": vllm serve model',
                'export ANTHROPIC_API_KEY=${ANTHROPIC_API_KEY} vllm serve model',
                'vllm serve model --api-key `sk-backtick-SECRET-03` --enable-prefix-caching',
                'http -u admin:http-SECRET-04 https://api.anthropic.com/v1 # vllm',
            ),
            "app.py": (
                'password: 987654321  # anthropic',
                'cfg = {"openrouter": {"api_keys": ["sk-array-SECRET-05", "sk-array-SECRET-06"]}}',
                'client = Anthropic(api_key=f"sk-f-SECRET-07")',
            ),
            "Makefile": (
                'serve:\n\t$(CURL) --user svc:make-SECRET-08 https://openrouter.ai/api/v1/models # openrouter',
            ),
        }
        sentinels = {
            "48915732",
            "1234567890",
            "00000000",
            "sk-type-SECRET-01",
            "sk-eq-SECRET-02",
            "sk-backtick-SECRET-03",
            "http-SECRET-04",
            "987654321",
            "sk-array-SECRET-05",
            "sk-array-SECRET-06",
            "sk-f-SECRET-07",
            "make-SECRET-08",
        }

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            for filename, lines in cases.items():
                (tmp_path / filename).write_text("\n".join(lines) + "\n")

            result = run_script("extract_llm_calls.py", tmp_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        rendered = result.stdout

        self.assertEqual(output.get("source_snippet_policy"), "elided")
        self.assertGreater(output["matches"], 0)
        for finding in output["findings"]:
            self.assertEqual(finding["text"], "[SOURCE_SNIPPET_ELIDED]")
            self.assertIn("path", finding)
            self.assertIn("line", finding)
            self.assertIn("provider", finding)
            self.assertIn("pattern", finding)
        self.assertIn("signals", output["findings"][0])
        for sentinel in sentinels:
            self.assertNotIn(sentinel, rendered)

    def test_extract_llm_calls_is_lexical_locator_without_value_or_comment_claims(self):
        module = load_script_module("extract_llm_calls.py")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "compose.yaml").write_text(
                "command: vllm serve model --enable-prefix-caching=false "
                "--prefix-caching-hash-algo xxhash # old setting\n"
                "# command: vllm serve model --enable-prefix-caching\n"
                "args: --no-enable-prefix-caching\n"
            )

            output = module.find_matches(tmp_path)

        self.assertEqual(output["matches"], 3)
        for finding in output["findings"]:
            self.assertEqual(
                set(finding),
                {"path", "line", "provider", "pattern", "text", "signals"},
            )
            self.assertEqual(finding["text"], "[SOURCE_SNIPPET_ELIDED]")
        self.assertIn("--enable-prefix-caching", output["findings"][0]["signals"])
        self.assertIn("--prefix-caching-hash-algo", output["findings"][0]["signals"])
        self.assertIn("--no-enable-prefix-caching", output["findings"][2]["signals"])

    def test_extract_llm_calls_uses_real_vllm_spellings_as_labels(self):
        module = load_script_module("extract_llm_calls.py")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "unknown-env.yaml").write_text(
                "VLLM_ENABLE_PREFIX_CACHING=0\n"
                "VLLM_ENABLE_KV_CACHE_EVENTS=0\n"
                "VLLM_KV_CACHE_EVENTS=0\n"
                "VLLM_PREFIX_CACHING_HASH_ALGO=sha256\n"
            )
            (tmp_path / "stale-flag.sh").write_text(
                "--enable-kv-cache-events\n"
            )
            (tmp_path / "real-config.yaml").write_text(
                "enable_prefix_caching: true\n"
                "enable_kv_cache_events: true\n"
                "prefix_caching_hash_algo: sha256\n"
                "prefix_cache_retention_interval: 300\n"
                "VLLM_PREFIX_CACHE_RETENTION_INTERVAL=300\n"
            )
            (tmp_path / "serve.sh").write_text(
                "vllm serve model --enable-prefix-caching "
                "--no-enable-prefix-caching --kv-events-config config.json "
                "--prefix-caching-hash-algo sha256 "
                "--prefix-cache-retention-interval 300\n"
            )
            output = module.find_matches(tmp_path)

        unknown = [
            finding
            for finding in output["findings"]
            if finding["path"] == "unknown-env.yaml"
        ]
        self.assertEqual(unknown, [])
        stale = [
            finding
            for finding in output["findings"]
            if finding["path"] == "stale-flag.sh"
        ]
        self.assertEqual(len(stale), 1)
        self.assertEqual(stale[0]["signals"], ["--enable-kv-cache-events"])
        by_path = {
            path: {
                signal
                for finding in output["findings"]
                if finding["path"] == path
                for signal in finding["signals"]
            }
            for path in ("real-config.yaml", "serve.sh")
        }
        self.assertEqual(
            by_path["real-config.yaml"],
            {
                "enable_prefix_caching",
                "enable_kv_cache_events",
                "prefix_caching_hash_algo",
                "prefix_cache_retention_interval",
                "VLLM_PREFIX_CACHE_RETENTION_INTERVAL",
            },
        )
        self.assertEqual(
            by_path["serve.sh"],
            {
                "vllm",
                "--enable-prefix-caching",
                "--no-enable-prefix-caching",
                "--kv-events-config",
                "--prefix-caching-hash-algo",
                "--prefix-cache-retention-interval",
            },
        )
        for pattern, label in module.SIGNAL_LABELS.items():
            if pattern in module.PROVIDER_PATTERNS["vllm"]:
                token = label[2:] if label.startswith("--") else label
                self.assertIn(
                    token,
                    pattern.replace("\\b", ""),
                    f"label {label!r} is not represented by pattern {pattern!r}",
                )

    def test_extract_llm_calls_signal_labels_cover_patterns_without_regex_source(self):
        module = load_script_module("extract_llm_calls.py")
        self.assertFalse(hasattr(module, "VLLM_SIGNAL_LABELS"))
        patterns = {
            pattern
            for provider_patterns in module.PROVIDER_PATTERNS.values()
            for pattern in provider_patterns
        }
        self.assertEqual(patterns, set(module.SIGNAL_LABELS))
        for label in module.SIGNAL_LABELS.values():
            self.assertNotRegex(label, r"[\\()]")

    def test_extract_llm_calls_preserves_legacy_pattern_for_split_signals(self):
        module = load_script_module("extract_llm_calls.py")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "bedrock.py").write_text("CacheWriteInputTokens = 128\n")
            (tmp_path / "vllm.yaml").write_text("connector: LMCacheConnector\n")
            (tmp_path / "sglang.py").write_text("pd_disaggregation = true\n")
            output = module.find_matches(tmp_path)

        by_provider = {
            finding["provider"]: finding for finding in output["findings"]
        }
        self.assertEqual(
            by_provider["bedrock"]["pattern"],
            r"\bCache(Read|Write)InputTokens\b",
        )
        self.assertEqual(
            by_provider["vllm"]["pattern"],
            r"\b(kv_transfer_config|kv_connector|LMCacheConnector)\b",
        )
        self.assertEqual(
            by_provider["sglang"]["pattern"],
            r"\b(disaggregation_mode|pd_disaggregation)\b",
        )
        self.assertIn("CacheWriteInputTokens", by_provider["bedrock"]["signals"])
        self.assertIn("LMCacheConnector", by_provider["vllm"]["signals"])
        self.assertIn("pd_disaggregation", by_provider["sglang"]["signals"])

    def test_extract_llm_calls_output_has_recursive_structural_allowlist(self):
        module = load_script_module("extract_llm_calls.py")
        sentinel = "recursive-source-secret-7f4a"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "serve.sh").write_text(
                f"vllm serve model --api-key {sentinel} --enable-prefix-caching\n"
            )
            result = run_script("extract_llm_calls.py", tmp_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertNotIn(sentinel, result.stdout)
        allowed_keys = {
            "root",
            "files_scanned",
            "matches",
            "providers",
            "findings",
            "source_snippet_policy",
            "path",
            "line",
            "provider",
            "pattern",
            "text",
            "signals",
        }
        allowed_values = set(module.SIGNAL_LABELS.values())

        def assert_structure(value, key=None):
            if isinstance(value, dict):
                for child_key, child_value in value.items():
                    if key == "providers":
                        self.assertIn(child_key, module.PROVIDER_PATTERNS)
                        assert_structure(child_value, "provider_count")
                        continue
                    self.assertIn(child_key, allowed_keys)
                    assert_structure(child_value, child_key)
            elif isinstance(value, list):
                for child_value in value:
                    assert_structure(child_value, key)
            elif isinstance(value, str):
                if key in {"root", "path", "pattern"}:
                    return
                if key == "text":
                    self.assertEqual(value, "[SOURCE_SNIPPET_ELIDED]")
                elif key == "signals":
                    self.assertIn(value, allowed_values)
                else:
                    self.assertIn(value, allowed_values | {"elided"})

        assert_structure(output)

    def test_extract_llm_calls_docs_describe_locator_only_contract(self):
        module = load_script_module("extract_llm_calls.py")
        expected = (
            "lexical locator only",
            "snippets are always elided",
            "comments, dead code, or overridden configuration",
            "never resolves active/effective values or source precedence",
            "path:line",
            "verify the resolved runtime configuration",
        )
        documents = (
            module.__doc__,
            (ROOT / "docs" / "usage.md").read_text(),
            (ROOT / "audit-prompt-caching" / "SKILL.md").read_text(),
        )
        for document in documents:
            document = " ".join(document.split())
            for phrase in expected:
                self.assertIn(phrase, document)
        for document in documents:
            document = " ".join(document.split())
            self.assertNotIn("closed signal/value allow-lists", document)
            self.assertNotIn("allow-listed vLLM values", document)
            self.assertNotRegex(document, r"bare boolean flags? mean")

    def test_extract_llm_calls_detects_openai_prompt_cache_retention(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            config = tmp_path / "llm-config.json"
            config.write_text('{"prompt_cache_retention": "24h"}')

            result = run_script("extract_llm_calls.py", tmp_path)

            self.assertEqual(result.returncode, 0)
            output = json.loads(result.stdout)
            self.assertEqual(output["files_scanned"], 1)
            self.assertEqual(output["providers"]["openai"], 1)
            self.assertEqual(output["findings"][0]["path"], "llm-config.json")

    def test_extract_llm_calls_detects_explicit_breakpoint_without_other_openai_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "prompt.json"
            config.write_text('{"prompt_cache_breakpoint": {"mode": "explicit"}}')

            result = run_script("extract_llm_calls.py", tmp)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["providers"]["openai"], 1)
        self.assertIn("prompt_cache_breakpoint", output["findings"][0]["signals"])

    def test_extract_llm_calls_scans_dockerfile_for_vllm_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "Dockerfile").write_text(
                "\n".join(
                    [
                        'CMD ["vllm", "serve", "model"]',
                        "ARG VLLM_ARGS=--enable-prefix-caching",
                    ]
                )
            )

            result = run_script("extract_llm_calls.py", tmp_path)

            self.assertEqual(result.returncode, 0)
            output = json.loads(result.stdout)
            self.assertEqual(output["files_scanned"], 1)
            self.assertEqual(output["providers"]["vllm"], 2)
            self.assertEqual(output["findings"][0]["path"], "Dockerfile")

    def test_extract_llm_calls_matches_sglang_dash_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            compose = tmp_path / "compose.yaml"
            compose.write_text("command: sglang.launch_server\nargs: --disable-radix-cache\n")

            result = run_script("extract_llm_calls.py", tmp_path)

            self.assertEqual(result.returncode, 0)
            output = json.loads(result.stdout)
            self.assertGreaterEqual(output["providers"]["sglang"], 2)

    def test_extract_llm_calls_detects_kv_events_and_hicache_tiers(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "compose.yaml").write_text(
                "\n".join(
                    [
                        "command: vllm serve model --kv-events-config config.json",
                        "kv_transfer_config: {kv_connector: LMCacheConnectorV1}",
                        "command: sglang.launch_server --enable-hierarchical-cache",
                        "hicache_storage_backend: disk",
                        "disaggregation_mode: prefill",
                    ]
                )
            )

            result = run_script("extract_llm_calls.py", tmp_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertGreaterEqual(output["providers"]["vllm"], 2)
        self.assertGreaterEqual(output["providers"]["sglang"], 3)

    def test_extract_llm_calls_collects_vllm_retention_and_hash_signals(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "deployment.yaml").write_text(
                "prefix_cache_retention_interval: 0\n"
                "prefix_caching_hash_algo: sha256\n"
                "VLLM_PREFIX_CACHE_RETENTION_INTERVAL: 0\n"
            )
            (tmp_path / "engine.py").write_text(
                "prefix_cache_retention_interval = 0\n"
                "prefix_caching_hash_algo = 'sha256_cbor'\n"
            )
            (tmp_path / "serve.sh").write_text(
                "vllm serve model --prefix-cache-retention-interval 0 "
                "--prefix-caching-hash-algo sha256\n"
            )
            (tmp_path / "vllm.service").write_text(
                "ExecStart=/usr/bin/vllm serve model "
                "--prefix-cache-retention-interval 64\n"
            )
            (tmp_path / "Makefile").write_text(
                "serve:\n\tvllm serve model --prefix-caching-hash-algo xxhash\n"
            )

            result = run_script("extract_llm_calls.py", tmp_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["files_scanned"], 5)
        self.assertIn("vllm", output["providers"])
        signals = {
            signal
            for finding in output["findings"]
            for signal in finding["signals"]
        }
        for signal in (
            "--prefix-cache-retention-interval",
            "prefix_cache_retention_interval",
            "VLLM_PREFIX_CACHE_RETENTION_INTERVAL",
            "--prefix-caching-hash-algo",
            "prefix_caching_hash_algo",
        ):
            self.assertIn(signal, signals)

    def test_extract_llm_calls_keeps_generic_and_specific_vllm_signals_additive(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "compose.yaml").write_text(
                "command: vllm serve model --prefix-cache-retention-interval 0 "
                "--prefix-caching-hash-algo sha256\n"
            )

            result = run_script("extract_llm_calls.py", tmp_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["providers"]["vllm"], 1)
        self.assertEqual(output["matches"], 1)
        finding = output["findings"][0]
        self.assertEqual(finding["provider"], "vllm")
        self.assertIn("vllm", finding["signals"])
        self.assertIn("--prefix-cache-retention-interval", finding["signals"])
        self.assertIn("--prefix-caching-hash-algo", finding["signals"])

    def test_extract_llm_calls_does_not_classify_generic_pythonhashseed_as_vllm(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "service.py").write_text(
                "import os\nos.environ['PYTHONHASHSEED'] = '42'\n"
            )

            result = run_script("extract_llm_calls.py", tmp_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertNotIn("vllm", output["providers"])

    def test_extract_llm_calls_elides_source_snippet_for_long_lines(self):
        module = load_script_module("extract_llm_calls.py")
        long_line = "vllm " + ("A-" * 6000) + "\n"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "long.yaml").write_text(long_line)

            started = time.monotonic()
            output = module.find_matches(tmp_path)
            elapsed = time.monotonic() - started

        self.assertLess(elapsed, 2.0, f"long-line scan took {elapsed:.3f}s")
        self.assertEqual(output["providers"].get("vllm"), 1)
        self.assertEqual(len(output["findings"]), 1)
        self.assertEqual(output["findings"][0]["text"], "[SOURCE_SNIPPET_ELIDED]")
        self.assertEqual(output["source_snippet_policy"], "elided")

    def test_extract_llm_calls_excludes_dotenv_files_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / ".env").write_text(
                "VLLM_PREFIX_CACHE_RETENTION_INTERVAL=0\n"
                "PYTHONHASHSEED=dotenv-secret\n"
            )
            (tmp_path / ".env.production").write_text(
                "vllm serve model --prefix-cache-retention-interval 0\n"
            )
            (tmp_path / ".env.yaml").write_text(
                "command: vllm serve model --prefix-cache-retention-interval 0\n"
            )
            (tmp_path / ".env.sh").write_text(
                "vllm serve model --prefix-cache-retention-interval 0\n"
            )
            (tmp_path / ".env.json").write_text(
                '{"command": "vllm serve model --prefix-cache-retention-interval 0"}\n'
            )
            (tmp_path / ".env.d").mkdir()
            (tmp_path / ".env.d" / "production.yaml").write_text(
                "command: vllm serve model --prefix-cache-retention-interval 0\n"
            )
            (tmp_path / ".envs").mkdir()
            (tmp_path / ".envs" / "serve.sh").write_text(
                "vllm serve model --prefix-cache-retention-interval 0\n"
            )
            (tmp_path / "serve.sh").write_text(
                "vllm serve model --prefix-cache-retention-interval 0\n"
            )

            result = run_script("extract_llm_calls.py", tmp_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["files_scanned"], 1)
        scanned_paths = "\n".join(f["path"] for f in output["findings"])
        for env_name in (
            ".env",
            ".env.production",
            ".env.yaml",
            ".env.sh",
            ".env.json",
            ".env.d",
            ".envs",
        ):
            self.assertNotIn(env_name, scanned_paths)
        self.assertNotIn("dotenv-secret", result.stdout)

    def test_extract_llm_calls_excludes_dotenv_root_target(self):
        module = load_script_module("extract_llm_calls.py")
        with tempfile.TemporaryDirectory() as tmp:
            env_root = Path(tmp) / ".env.d"
            env_root.mkdir()
            (env_root / "serve.sh").write_text(
                "vllm serve model --prefix-cache-retention-interval 0\n"
            )

            output = module.find_matches(env_root)

        self.assertEqual(output["files_scanned"], 0)
        self.assertEqual(output["matches"], 0)

    def test_extract_llm_calls_scans_root_under_skipped_named_ancestor(self):
        module = load_script_module("extract_llm_calls.py")
        with tempfile.TemporaryDirectory() as tmp:
            service_root = Path(tmp) / "build" / "pkg"
            service_root.mkdir(parents=True)
            (service_root / "serve.sh").write_text(
                "vllm serve model --prefix-cache-retention-interval 0\n"
            )

            output = module.find_matches(service_root)

        self.assertEqual(output["files_scanned"], 1)
        self.assertEqual(output["matches"], 1)

    def test_skill_frontmatter_description_is_yaml_safe_and_retains_trigger_terms(self):
        skill = (ROOT / "audit-prompt-caching" / "SKILL.md").read_text()
        frontmatter = skill.split("---", 2)[1]
        lines = frontmatter.splitlines()
        description_index = next(
            index
            for index, line in enumerate(lines)
            if line.startswith("description:")
        )
        description_line = lines[description_index]
        self.assertRegex(description_line, r'^description:\s+".*"$')
        description = json.loads(description_line.split("description:", 1)[1].strip())
        for required in (
            "Use whenever the user mentions",
            "cached_tokens=0",
            "total_cached_tokens",
            "prompt_cache_options",
            "previous_interaction_id",
            "tools",
            "schemas",
            "response_format",
            "model/router",
            "prefix_cache_retention_interval",
            "prefix_caching_hash_algo",
            "Mamba/SWA/hybrid",
            "cross-process block hash",
        ):
            self.assertIn(required, description)
        self.assertNotIn("provider API surface", description)

    def test_skill_frontmatter_trigger_terms_keep_lexical_boundaries(self):
        skill = (ROOT / "audit-prompt-caching" / "SKILL.md").read_text()
        frontmatter = skill.split("---", 2)[1]
        description_line = next(
            line for line in frontmatter.splitlines() if line.startswith("description:")
        )
        self.assertRegex(description_line, r'^description:\s+".*"$')
        description = json.loads(description_line.split("description:", 1)[1].strip())

        self.assertNotIn("provider API surface", description)
        for required in (
            "cached_tokens=0",
            "total_cached_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
            "cache_write_tokens",
            "prompt_cache_key",
            "prompt_cache_options",
            "prompt_cache_breakpoint",
            "previous_interaction_id",
            "cache_control/cachePoint",
        ):
            self.assertRegex(
                description,
                rf"(?<![A-Za-z0-9_]){re.escape(required)}(?![A-Za-z0-9_])",
            )
        for left, right in (
            ("cached_tokens=0", "total_cached_tokens"),
            ("total_cached_tokens=0", "cache_read_input_tokens"),
            ("total_cached_tokens", "cache_read_input_tokens"),
            ("TTFT", "KV reuse"),
            ("KV reuse", "prefix_cache_retention_interval"),
            ("tools", "schemas"),
            ("schemas", "response_format"),
            ("Not for generic prompt writing", "RAG"),
            ("RAG", "token counts"),
            ("token counts", "non-LLM perf"),
        ):
            self.assertNotIn(
                f"{left}{right}",
                description,
                f"glued trigger terms: {left!r} + {right!r}",
            )

        for term in (
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
            "cache_write_tokens",
            "prompt_cache_key",
            "prompt_cache_options",
            "prompt_cache_breakpoint",
            "previous_interaction_id",
            "cache_control/cachePoint",
            "TTFT",
            "KV reuse",
            "prefix_cache_retention_interval",
            "prefix_caching_hash_algo",
            "Mamba/SWA/hybrid",
            "cross-process block hash",
            "LLM cost or speed regressed",
            "repeated long prompts",
            "speeding up agents",
            "LLM request shape changes",
            "tools",
            "schemas",
            "response_format",
            "model/router",
            "agent loops",
            "compaction",
            "Not for generic prompt writing",
            "RAG",
            "token counts",
            "non-LLM perf",
        ):
            with self.subTest(term=term):
                self.assertRegex(
                    description,
                    rf"(?<![A-Za-z0-9_]){re.escape(term)}(?![A-Za-z0-9_])",
                )

    def test_vllm_contract_rows_encode_version_geometry_and_hash_upgrade_delta(self):
        reference = (ROOT / "audit-prompt-caching" / "references" / "vllm.md").read_text()
        feature_rows = parse_markdown_table(
            reference,
            "| Runtime evidence | Feature surface | Default/meaning |",
        )
        feature_by_runtime = {row["Runtime evidence"]: row for row in feature_rows}
        self.assertEqual(
            feature_by_runtime["stable `v0.27.1` source/release"]["Feature surface"],
            "env `VLLM_PREFIX_CACHE_RETENTION_INTERVAL`; coordinator consumes it",
        )
        self.assertIn(
            "default `None`",
            feature_by_runtime["stable `v0.27.1` source/release"]["Default/meaning"],
        )
        self.assertIn(
            "CLI/config `prefix_cache_retention_interval`",
            feature_by_runtime["source/nightly containing `017e9f4`"]["Feature surface"],
        )
        self.assertIn(
            "default `0`",
            feature_by_runtime["source/nightly containing `017e9f4`"]["Default/meaning"],
        )

        retention_rows = parse_markdown_table(
            reference,
            "| Runtime | Effective value | Dense/non-eligible groups | SWA/Mamba/hybrid groups |",
        )
        retention = {
            (row["Runtime"], row["Effective value"]): row for row in retention_rows
        }
        stable_none = retention[("stable `v0.27.1` env-only", "`None`")]
        stable_zero = retention[("stable `v0.27.1` env-only", "`0`")]
        stable_positive = retention[("stable `v0.27.1` env-only", "positive")]
        post_zero = retention[("post-`017e9f4` source/main", "`0`")]
        post_positive = retention[("post-`017e9f4` source/main", "positive")]
        self.assertIn("interval does not apply", stable_none["Dense/non-eligible groups"])
        self.assertIn("dense checkpoints", stable_none["SWA/Mamba/hybrid groups"])
        self.assertIn("startup/config error", stable_zero["Dense/non-eligible groups"])
        self.assertIn("semantic checkpoints", stable_zero["SWA/Mamba/hybrid groups"])
        self.assertIn("latest replay boundary", stable_zero["SWA/Mamba/hybrid groups"])
        self.assertIn("shared-prefix junctions", stable_zero["SWA/Mamba/hybrid groups"])
        self.assertIn("startup/config error", stable_positive["Dense/non-eligible groups"])
        self.assertIn("multiple of effective `scheduler_block_size`", stable_positive["SWA/Mamba/hybrid groups"])
        self.assertIn("permitted no-op", post_zero["Dense/non-eligible groups"])
        self.assertIn("semantic checkpoints", post_zero["SWA/Mamba/hybrid groups"])
        self.assertIn("startup/config error", post_positive["Dense/non-eligible groups"])
        self.assertIn("full-attention groups ignore it", post_positive["SWA/Mamba/hybrid groups"])

        geometry_rows = parse_markdown_table(
            reference,
            "| Concrete KV spec class | Retention-interval eligibility |",
        )
        geometry = {row["Concrete KV spec class"]: row["Retention-interval eligibility"] for row in geometry_rows}
        self.assertEqual(
            geometry["`SlidingWindowSpec`, including `SlidingWindowMLASpec`"],
            "eligible",
        )
        self.assertEqual(geometry["`MambaSpec`"], "eligible")
        self.assertEqual(
            geometry["`FullAttentionSpec` and subclasses, including `RSWASpec` and `SinkFullAttentionSpec`"],
            "not eligible",
        )
        self.assertEqual(geometry["`ChunkedLocalAttentionSpec`"], "not eligible in the checked validator")
        self.assertEqual(geometry["unknown/new spec"], "`unknown` until a source/runtime probe confirms it")

        hash_rows = parse_markdown_table(
            reference,
            "| Runtime evidence | Algorithm | Effective default seed | Cross-process reuse |",
        )
        hash_by_key = {(row["Runtime evidence"], row["Algorithm"]): row for row in hash_rows}
        self.assertIn(
            "random `os.urandom(32)` per process",
            hash_by_key[("stable `v0.27.1`", "every supported algorithm")]["Effective default seed"],
        )
        self.assertIn(
            "deterministic from the supplied value",
            hash_by_key[("stable `v0.27.1`", "any algorithm with an explicitly common `PYTHONHASHSEED`")]["Effective default seed"],
        )
        self.assertIn(
            "fixed deterministic default",
            hash_by_key[("post-`ef47a897` source/main", "`sha256`, `sha256_cbor`")]["Effective default seed"],
        )
        self.assertIn(
            "random per process",
            hash_by_key[("post-`ef47a897` source/main", "`xxhash`, `xxhash_cbor`")]["Effective default seed"],
        )
        self.assertIn(
            "explicit `PYTHONHASHSEED` wins",
            hash_by_key[("post-`ef47a897` source/main", "any algorithm with an explicit `PYTHONHASHSEED`")]["Effective default seed"],
        )
        self.assertIn(
            "same algorithm and all other inputs",
            hash_by_key[("post-`ef47a897` source/main", "`sha256`, `sha256_cbor`")]["Cross-process reuse"],
        )

    def test_vllm_version_geometry_contract_is_documented(self):
        root = ROOT / "audit-prompt-caching"
        vllm = (root / "references" / "vllm.md").read_text()
        skill = (root / "SKILL.md").read_text()
        checklist = (root / "references" / "predeploy-checklist.md").read_text()
        observability = (root / "references" / "observability.md").read_text()
        report = (root / "references" / "report-template.md").read_text()
        rules = json.loads((root / "references" / "rules.json").read_text())

        vllm_locator_docs = " ".join(vllm.split())
        self.assertIn("--kv-events-config", vllm_locator_docs)
        self.assertIn(
            "If a deployment line uses `--enable-kv-cache-events`, treat it as "
            "stale/integration-specific deployment guidance; verify exact runtime "
            "parser/version/startup acceptance, and do not assume upstream vLLM "
            "support.",
            vllm_locator_docs,
        )

        for required in (
            "Version and capability gate",
            "v0.27.1",
            "017e9f4",
            "ef47a897",
            "prefix_cache_retention_interval",
            "SlidingWindowSpec",
            "SlidingWindowMLASpec",
            "MambaSpec",
            "RSWASpec",
            "ChunkedLocalAttentionSpec",
            "scheduler_block_size",
            "prefix_match_unit",
            "sha256_cbor",
            "xxhash_cbor",
            "P2P handshake",
            "FS/OBJ",
            "Compatibility is not isolation",
            "cache_salt",
            "raw seed",
        ):
            self.assertIn(required, vllm, required)

        for required in (
            "image digest",
            "feature presence",
            "effective retention",
            "KV-group topology",
            "scheduler block size",
            "hash algorithm",
            "seed compatibility status",
            "tier type",
            "retention/geometry mismatch",
            "cross-process hash mismatch",
            "feature detection",
            "prefix_cache_retention_interval",
            "prefix_caching_hash_algo",
            "AP-1 through AP-15",
            "AP-9b",
            "AP-14",
            "AP-15",
        ):
            self.assertIn(required, skill, required)

        for required in (
            "retention flag/env",
            "positive interval",
            "different algorithms",
            "different effective seeds",
            "PYTHONHASHSEED",
            "rolling upgrade",
            "image digest",
            "resolved cache config",
            "compatibility status",
        ):
            self.assertIn(required, checklist, required)

        for required in (
            "engine_version",
            "engine_commit",
            "image_digest",
            "retention_feature_present",
            "retention_effective_value",
            "attention_geometry",
            "scheduler_block_size",
            "hash_algorithm",
            "seed_compatibility_status",
            "pythonhashseed_present",
            "pythonhashseed_match_status",
            "kv_tier_type",
            "cache_salt_boundary_fingerprint",
            "matched",
            "mismatched",
            "unknown",
            "Raw seed",
            "bounded cardinality",
        ):
            self.assertIn(required, observability, required)

        for required in (
            "Deployment Audit",
            "Engine version/commit/image:",
            "Capability evidence:",
            "Attention/KV geometry:",
            "Effective retention and source:",
            "Scheduler block size:",
            "Hash algorithm:",
            "Seed compatibility status:",
            "KV tier:",
            "Isolation/cache_salt boundary:",
        ):
            self.assertIn(required, report, required)

        rule_map = {rule["id"]: rule for rule in rules["rules"]}
        for rule_id in ("AP-13", "AP-14"):
            self.assertIn(rule_id, rule_map)
            self.assertEqual(rule_map[rule_id]["default_severity"], "medium")
        self.assertIn("raw seed", rule_map["AP-14"]["avoid"].lower())
        self.assertIn("cache_salt", rule_map["AP-14"]["avoid"])

    def test_vllm_contract_rejects_shortcuts_and_raw_isolation_identifiers(self):
        root = ROOT / "audit-prompt-caching"
        vllm = (root / "references" / "vllm.md").read_text()
        observability = (root / "references" / "observability.md").read_text()
        rules = json.loads((root / "references" / "rules.json").read_text())
        rule_map = {rule["id"]: rule for rule in rules["rules"]}

        def assert_retention_semantics(reference_text):
            retention_rows = parse_markdown_table(
                reference_text,
                "| Runtime | Effective value | Dense/non-eligible groups | SWA/Mamba/hybrid groups |",
            )
            retention = {
                (row["Runtime"], row["Effective value"]): row
                for row in retention_rows
            }
            self.assertIn(
                "startup/config error",
                retention[("stable `v0.27.1` env-only", "`0`")]["Dense/non-eligible groups"],
            )
            self.assertIn(
                "startup/config error",
                retention[("stable `v0.27.1` env-only", "positive")]["Dense/non-eligible groups"],
            )
            self.assertIn(
                "permitted no-op",
                retention[("post-`017e9f4` source/main", "`0`")]["Dense/non-eligible groups"],
            )
            self.assertIn(
                "full-attention groups ignore it",
                retention[("post-`017e9f4` source/main", "positive")]["SWA/Mamba/hybrid groups"],
            )

        assert_retention_semantics(vllm)
        for original, replacement in (
            (
                "startup/config error: any non-`None` env value requires SWA/Mamba groups",
                "permitted no-op",
            ),
            ("permitted no-op", "startup/config error"),
            ("full-attention groups ignore it", "full-attention groups keep it"),
        ):
            mutated_reference = vllm.replace(original, replacement, 1)
            self.assertNotEqual(mutated_reference, vllm)
            with self.subTest(original=original):
                with self.assertRaises(AssertionError):
                    assert_retention_semantics(mutated_reference)

        self.assertIn("algorithm and effective seed are necessary but insufficient", vllm)
        self.assertIn("serialization/runtime", vllm)
        self.assertIn("tenant ID", observability)
        self.assertIn("unbounded metric cardinality", observability)
        self.assertIn("PYTHONHASHSEED", rule_map["AP-14"]["avoid"])

    def test_validate_skill_package_checks_required_files_and_references(self):
        result = run_script("validate_skill_package.py", ROOT / "audit-prompt-caching")

        self.assertEqual(result.returncode, 0)
        output = json.loads(result.stdout)
        self.assertEqual(output["status"], "ok")
        self.assertIn("SKILL.md", output["checks"])
        self.assertIn("evals", output["checks"])
        self.assertEqual(output["errors"], [])

    def test_validate_skill_package_reports_missing_references(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            skill_dir = tmp_path / "bad-skill"
            skill_dir.mkdir()
            (skill_dir / "SKILL.md").write_text(
                "\n".join(
                    [
                        "---",
                        "name: bad-skill",
                        "description: Use when testing bad references",
                        "---",
                        "",
                        "Load `references/missing.md`.",
                    ]
                )
            )

            result = run_script("validate_skill_package.py", skill_dir)

            self.assertEqual(result.returncode, 1)
            output = json.loads(result.stdout)
            self.assertEqual(output["status"], "error")
            self.assertEqual(output["checks"]["references"], "error")
            self.assertTrue(
                any("references/missing.md" in error for error in output["errors"])
            )

    def test_validate_skill_package_marks_eval_and_script_checks_as_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            skill_dir = tmp_path / "bad-skill"
            (skill_dir / "evals").mkdir(parents=True)
            (skill_dir / "scripts").mkdir()
            (skill_dir / "SKILL.md").write_text(
                "\n".join(
                    [
                        "---",
                        "name: bad-skill",
                        "description: Use when testing bad package",
                        "---",
                    ]
                )
            )
            (skill_dir / "evals" / "broken.json").write_text("{")
            (skill_dir / "scripts" / "broken.py").write_text("def nope(:\n")

            result = run_script("validate_skill_package.py", skill_dir)

            self.assertEqual(result.returncode, 1)
            output = json.loads(result.stdout)
            self.assertEqual(output["checks"]["evals"], "error")
            self.assertEqual(output["checks"]["scripts"], "error")

    def test_run_trigger_eval_summarizes_coverage(self):
        result = run_script("run_trigger_eval.py", ROOT / "audit-prompt-caching")

        self.assertEqual(result.returncode, 0)
        output = json.loads(result.stdout)
        self.assertEqual(output["status"], "ok")
        self.assertGreater(output["positive_cases"], 0)
        self.assertGreater(output["negative_cases"], 0)
        self.assertEqual(output["errors"], [])

    def test_rules_reference_is_machine_readable(self):
        path = ROOT / "audit-prompt-caching" / "references" / "rules.json"

        self.assertTrue(path.exists(), "missing machine-readable rules.json")
        data = json.loads(path.read_text())
        rules = {rule["id"]: rule for rule in data["rules"]}
        for rule_id in ("AP-1", "AP-2", "AP-7", "AP-11"):
            self.assertIn(rule_id, rules)
        for rule in data["rules"]:
            for key in (
                "id",
                "category",
                "default_severity",
                "summary",
                "validation",
            ):
                self.assertIn(key, rule)
            self.assertIn(
                rule["default_severity"],
                ("critical", "high", "medium", "low"),
            )

    def test_layout_linter_flags_bad_prompt_layout(self):
        result = run_script(
            "layout_linter.py",
            FIXTURES / "layout" / "bad_openai_request.json",
        )

        self.assertEqual(result.returncode, 1, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["status"], "findings")
        rule_ids = {finding["rule_id"] for finding in output["findings"]}
        self.assertIn("AP-1", rule_ids)
        self.assertIn("AP-2", rule_ids)

    def test_layout_linter_passes_good_prompt_layout(self):
        result = run_script(
            "layout_linter.py",
            FIXTURES / "layout" / "good_openai_request.json",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["status"], "ok")
        self.assertEqual(output["findings"], [])
        self.assertIn("AP-1", output["clean_checks"])
        self.assertIn("AP-2", output["clean_checks"])

    def test_layout_linter_flags_bad_responses_prompt_layout(self):
        result = run_script(
            "layout_linter.py",
            FIXTURES / "layout" / "bad_openai_responses_request.json",
        )

        self.assertEqual(result.returncode, 1, result.stdout)
        output = json.loads(result.stdout)
        self.assertEqual(output["status"], "findings")
        rule_ids = {finding["rule_id"] for finding in output["findings"]}
        self.assertIn("AP-1", rule_ids)

    def test_layout_linter_passes_good_responses_prompt_layout(self):
        result = run_script(
            "layout_linter.py",
            FIXTURES / "layout" / "good_openai_responses_request.json",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["status"], "ok")
        self.assertEqual(output["findings"], [])
        self.assertIn("AP-1", output["clean_checks"])

    def test_layout_linter_flags_responses_string_input_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            request_path = Path(tmp) / "responses-string.json"
            request_path.write_text(
                json.dumps(
                    {
                        "model": "gpt-5.4",
                        "input": (
                            "Today is 2026-05-02. request_id=req_string_123. "
                            "Stable reusable policy: apply the same compliance "
                            "taxonomy for every request."
                        ),
                    }
                )
            )

            result = run_script("layout_linter.py", request_path)

        self.assertEqual(result.returncode, 1, result.stdout)
        output = json.loads(result.stdout)
        self.assertEqual(output["status"], "findings")
        self.assertEqual(output["findings"][0]["rule_id"], "AP-1")
        self.assertIn("input contains", output["findings"][0]["evidence"])

    def test_layout_linter_skips_gpt62_onward_responses_root_instructions_for_ap1(self):
        # OpenAI prompt-caching guide (GPT-6.2 changelog, Nov 17, 2026): models
        # starting with GPT-6.2 append Responses top-level `instructions` after
        # `input`, beyond eligible cache breakpoints, so only `input` is the
        # AP-1 prefix for the exact verified IDs below (GPT-6.3 Astra per its
        # model page and changelog, observed Dec 13, 2026), whatever the root
        # instructions say. A stable-looking suffix must not hide input volatility.
        stable = "Stable reusable policy. Classify the supplied document."
        volatile = "Today is 2026-11-18. request_id=req_gpt62"
        for model in ("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.3-astra"):
            for label, reusable, dynamic in (
                (
                    "input[0]",
                    [{"role": "developer", "content": stable}],
                    [{"role": "user", "content": volatile}],
                ),
                ("input", stable, volatile),
            ):
                for case, instructions, value, expected in (
                    ("root-only volatility", volatile, reusable, 0),
                    ("early input volatility", volatile, dynamic, 1),
                    ("stable-looking suffix", stable, dynamic, 1),
                ):
                    payload = {"model": model, "instructions": instructions, "input": value}
                    with self.subTest(model=model, input=label, case=case):
                        status, output = lint_payload(payload)
                        findings = output["findings"]

                        self.assertEqual(status, expected, output)
                        if expected:
                            self.assertEqual([item["rule_id"] for item in findings], ["AP-1"])
                            self.assertTrue(
                                findings[0]["evidence"].startswith(f"{label} contains"),
                                findings[0]["evidence"],
                            )
                        else:
                            self.assertEqual(output["status"], "ok")
                            self.assertEqual(findings, [])
                            self.assertIn("AP-1", output["clean_checks"])

    def test_layout_linter_keeps_root_instructions_first_outside_gpt62_onward_responses(self):
        # Only exact direct GPT-6.2 Sol/Astra and GPT-6.3 Astra IDs on an
        # unambiguous Responses surface drop root instructions from AP-1; other
        # or unverified IDs (including healthcare configurations), case variants,
        # proxy prefixes, snapshots, Chat, ambiguous, and missing surfaces keep
        # them first.
        stable = [{"role": "developer", "content": "Stable reusable policy."}]
        cases = {
            model: {"model": model, "input": stable}
            for model in (
                "gpt-6.1-sol",
                "gpt-6.2",
                "gpt-6.3-sol",
                "gpt-6.3",
                "gpt-6.3-astra-healthcare",
                "gpt-6.2-sol-2026-11-17",
                "gpt-6.3-astra-2026-12-10",
                "openai/gpt-6.2-sol",
                "openai.gpt-6.2-astra",
                "openai/gpt-6.3-astra",
                "openai.gpt-6.3-astra",
                "GPT-6.2-SOL",
                "GPT-6.3-ASTRA",
                "custom-alias",
            )
        }
        for model in ("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.3-astra"):
            cases[f"{model} chat"] = {"model": model, "messages": stable}
            cases[f"{model} ambiguous"] = {"model": model, "messages": stable, "input": stable}
            cases[f"{model} missing surface"] = {"model": model}
        for case, payload in cases.items():
            payload["instructions"] = "Today is 2026-11-18. request_id=req_gpt62"
            with self.subTest(case=case):
                status, output = lint_payload(payload)
                finding = output["findings"][0]

                self.assertEqual(status, 1, output)
                self.assertEqual(finding["rule_id"], "AP-1")
                self.assertTrue(
                    finding["evidence"].startswith("instructions contains"),
                    finding["evidence"],
                )

    def test_layout_linter_keeps_gpt62_cache_and_effort_contracts(self):
        # The AP-1 instructions exclusion does not extend the AP-11 cache-control
        # or AP-15 configuration_update allowlists to GPT-6.2; each needs its own
        # documented evidence before those exact-ID sets change. Unlisted GPT-6+
        # effort support is unknown, so AP-15 neither passes nor flags it.
        for model in ("gpt-6.2-sol", "gpt-6.2-astra"):
            payload = gpt61_sol_payload(model=model, instructions="Today is 2026-11-18.")
            payload["input"].insert(
                1, {"type": "configuration_update", "reasoning": {"effort": "high"}}
            )
            with self.subTest(model=model):
                status, output = lint_payload(payload)

                self.assertEqual(status, 0, output)
                self.assertEqual(output["findings"], [])
                self.assertEqual(output["clean_checks"], ["AP-1", "AP-2"])
                self.assertEqual(output["cache_policy"]["model_support"], "unknown")
                self.assertFalse(output["cache_policy"]["validated"])
                self.assertIsNone(output["effort_policy"]["per_message_effort_supported"])
                self.assertFalse(output["effort_policy"]["validated"])
                self.assertIsNone(output["effort_policy"]["valid"])

    def test_layout_linter_validates_direct_gpt56_explicit_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            request_path = Path(tmp) / "request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "model": "gpt-5.6-terra",
                        "messages": [
                            {
                                "role": "system",
                                "content": [
                                    {
                                        "type": "text",
                                        "text": "Stable policy",
                                        "prompt_cache_breakpoint": {
                                            "mode": "explicit"
                                        },
                                    }
                                ],
                            }
                        ],
                        "prompt_cache_options": {
                            "mode": "explicit",
                            "ttl": "30m",
                        },
                    }
                )
            )

            result = run_script("layout_linter.py", request_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertTrue(output["cache_policy"]["validated"])
        self.assertEqual(output["cache_policy"]["api_surface"], "chat")
        self.assertEqual(output["cache_policy"]["mode"], "explicit")
        self.assertEqual(output["cache_policy"]["explicit_breakpoints"], 1)
        self.assertIn("AP-11", output["clean_checks"])

    def test_layout_linter_flags_explicit_mode_without_breakpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            request_path = Path(tmp) / "request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "model": "gpt-5.6-terra",
                        "messages": [
                            {"role": "system", "content": "Stable policy"}
                        ],
                        "prompt_cache_options": {
                            "mode": "explicit",
                            "ttl": "30m",
                        },
                    }
                )
            )

            result = run_script("layout_linter.py", request_path)

        self.assertEqual(result.returncode, 1, result.stderr)
        output = json.loads(result.stdout)
        finding = next(
            item
            for item in output["findings"]
            if item["rule_id"] == "AP-11"
        )
        self.assertEqual(finding["severity"], "medium")
        self.assertIn("no valid prompt_cache_breakpoint", finding["issue"])
        self.assertFalse(output["cache_policy"]["valid"])

    def test_layout_linter_reports_invalid_gpt56_cache_controls(self):
        with tempfile.TemporaryDirectory() as tmp:
            request_path = Path(tmp) / "request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "model": "gpt-5.6",
                        "input": [
                            {
                                "role": "user",
                                "content": [
                                    {
                                        "type": "output_text",
                                        "text": "Question",
                                        "prompt_cache_breakpoint": {
                                            "mode": "implicit"
                                        },
                                    }
                                ],
                            }
                        ],
                        "prompt_cache_options": {
                            "mode": "automatic",
                            "ttl": "24h",
                        },
                        "prompt_cache_retention": "24h",
                    }
                )
            )

            result = run_script("layout_linter.py", request_path)

        self.assertEqual(result.returncode, 1, result.stderr)
        output = json.loads(result.stdout)
        ap11 = [item for item in output["findings"] if item["rule_id"] == "AP-11"]
        evidence = "\n".join(item["evidence"] for item in ap11)
        self.assertIn("prompt_cache_options.mode", evidence)
        self.assertIn("prompt_cache_options.ttl", evidence)
        self.assertIn("prompt_cache_retention", evidence)
        self.assertIn("prompt_cache_breakpoint", evidence)

    def test_layout_linter_does_not_treat_write_slots_as_a_marker_limit(self):
        blocks = [
            {
                "type": "input_text",
                "text": f"Stable section {index}",
                "prompt_cache_breakpoint": {"mode": "explicit"},
            }
            for index in range(5)
        ]
        with tempfile.TemporaryDirectory() as tmp:
            request_path = Path(tmp) / "request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "model": "gpt-5.6",
                        "input": [{"role": "user", "content": blocks}],
                        "prompt_cache_options": {"mode": "explicit"},
                    }
                )
            )

            result = run_script("layout_linter.py", request_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["cache_policy"]["explicit_breakpoints"], 5)

    def test_layout_linter_validates_direct_gpt6_astra_cache_controls(self):
        with tempfile.TemporaryDirectory() as tmp:
            request_path = Path(tmp) / "request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "model": "gpt-6-astra",
                        "reasoning": {"effort": "medium"},
                        "input": [
                            {
                                "role": "developer",
                                "content": [
                                    {
                                        "type": "input_text",
                                        "text": "Stable policy",
                                        "prompt_cache_breakpoint": {
                                            "mode": "explicit"
                                        },
                                    }
                                ],
                            },
                            {
                                "type": "configuration_update",
                                "reasoning": {"effort": "high"},
                            },
                            {"role": "user", "content": "Hard follow-up"},
                        ],
                        "prompt_cache_options": {"mode": "explicit", "ttl": "30m"},
                        "prompt_cache_key": "policy-family-v1",
                    }
                )
            )

            result = run_script("layout_linter.py", request_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["cache_policy"]["model_support"], "gpt-6")
        self.assertTrue(output["cache_policy"]["validated"])
        self.assertIn("AP-11", output["clean_checks"])
        self.assertIn("AP-15", output["clean_checks"])
        self.assertEqual(output["effort_policy"]["provider"], "openai")
        self.assertEqual(output["effort_policy"]["request_effort"], "medium")
        self.assertEqual(output["effort_policy"]["per_message_effort_items"], 1)
        self.assertTrue(output["effort_policy"]["per_message_effort_supported"])

    def test_layout_linter_accepts_gpt6_sol_configuration_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            request_path = Path(tmp) / "request.json"
            request_path.write_text(json.dumps({
                "model": "gpt-6-sol",
                "reasoning": {"effort": "medium"},
                "input": [
                    {"role": "developer", "content": "Stable policy"},
                    {"type": "configuration_update", "reasoning": {"effort": "high"}},
                    {"role": "user", "content": "Hard follow-up"},
                ],
                "prompt_cache_options": {"mode": "implicit", "ttl": "30m"},
            }))

            result = run_script("layout_linter.py", request_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["cache_policy"]["model_support"], "gpt-6")
        self.assertTrue(output["effort_policy"]["per_message_effort_supported"])
        self.assertIn("AP-15", output["clean_checks"])

    def test_layout_linter_validates_direct_gpt61_sol_cache_controls(self):
        # OpenAI prompt-caching guide (verified 2026-09-30) documents the
        # GPT-5.6+ controls on direct gpt-6.1-sol for Chat and Responses.
        implicit_options = {"prompt_cache_options": {"mode": "implicit", "ttl": "30m"}}
        for surface in ("responses", "chat"):
            for overrides in ({}, implicit_options):
                payload = gpt61_sol_payload(surface, **overrides)
                with self.subTest(surface=surface, options=payload["prompt_cache_options"]):
                    status, output = lint_payload(payload)

                    self.assertEqual(status, 0, output["findings"])
                    policy = output["cache_policy"]
                    self.assertEqual(policy["model_support"], "gpt-6")
                    self.assertEqual(policy["api_surface"], surface)
                    self.assertTrue(policy["validated"])
                    self.assertTrue(policy["valid"])
                    self.assertEqual(policy["explicit_breakpoints"], 1)
                    self.assertIn("AP-11", output["clean_checks"])

    def test_layout_linter_flags_invalid_gpt61_sol_cache_controls(self):
        def without_marker(surface):
            payload = gpt61_sol_payload(surface)
            root = "input" if surface == "responses" else "messages"
            del payload[root][0]["content"][0]["prompt_cache_breakpoint"]
            return payload

        def malformed_marker(surface):
            payload = gpt61_sol_payload(surface)
            root = "input" if surface == "responses" else "messages"
            payload[root][0]["content"][0]["prompt_cache_breakpoint"] = {"mode": "implicit"}
            return payload

        cases = []
        for surface in ("responses", "chat"):
            root = "input" if surface == "responses" else "messages"
            marker_path = f"$.{root}[0].content[0].prompt_cache_breakpoint"
            cases.extend([
                (surface, gpt61_sol_payload(surface, prompt_cache_options={"mode": "automatic"}),
                 "prompt_cache_options.mode", "implicit or explicit"),
                (surface, gpt61_sol_payload(surface, prompt_cache_options={"mode": "explicit", "ttl": "24h"}),
                 "prompt_cache_options.ttl", "must be 30m"),
                (surface, gpt61_sol_payload(surface, prompt_cache_retention="24h"),
                 "prompt_cache_retention", "deprecated"),
                (surface, without_marker(surface),
                 "prompt_cache_options.mode", "cache writes are disabled"),
                (surface, malformed_marker(surface), marker_path, "must be exactly"),
            ])
        for surface, payload, evidence, issue in cases:
            with self.subTest(surface=surface, evidence=evidence, issue=issue):
                status, output = lint_payload(payload)

                self.assertEqual(status, 1, output)
                ap11 = [item for item in output["findings"] if item["rule_id"] == "AP-11"]
                self.assertTrue(
                    any(item["evidence"] == evidence and issue in item["issue"] for item in ap11),
                    ap11,
                )
                self.assertTrue(output["cache_policy"]["validated"])
                self.assertFalse(output["cache_policy"]["valid"])
                self.assertNotIn("AP-11", output["clean_checks"])

    def assert_ap11_coherent(self, status, output):
        """Exit code, status, validity, clean checks, and AP-11 findings agree."""
        self.assertEqual(status, 1 if output["findings"] else 0, output)
        self.assertEqual(output["status"], "findings" if output["findings"] else "ok")
        policy = output["cache_policy"]
        has_ap11 = any(item["rule_id"] == "AP-11" for item in output["findings"])
        self.assertEqual(policy["valid"], (not has_ap11) if policy["validated"] else None)
        self.assertEqual("AP-11" in output["clean_checks"], policy["validated"] and not has_ap11)

    def test_layout_linter_scopes_request_ttl_by_surface(self):
        # Responses/Chat create references and pinned OpenAPI (2026-12-13):
        # request ttl is "30m" (default) or "12h" on Responses, only "30m" on
        # Chat. Offline contract only; no live server acceptance observed.
        responses = {"input": "Explain why the sky is blue."}
        chat = {"messages": [{"role": "user", "content": "Explain why the sky is blue."}]}
        fix = "set ttl to {} for this GPT-5.6 contract snapshot"
        r_issue = ("prompt_cache_options.ttl must be 30m or 12h", fix.format("30m or 12h"))
        c_issue = ("Chat prompt_cache_options.ttl must be 30m", fix.format("30m"))
        old_issue = ("prompt_cache_options.ttl must be 30m", fix.format("30m"))
        # (surface fields, ttl or ... when omitted, expected issue/fix or None)
        cases = [(responses, "12h", None), (responses, "30m", None), (responses, ..., None),
                 (chat, "30m", None), (chat, ..., None), (chat, "12h", c_issue),
                 ({**responses, **chat}, "12h", old_issue)]
        for value in ("1h", "12H", "", None, 720, True, ["12h"], {"ttl": "12h"}):
            cases += [(responses, value, r_issue), (chat, value, c_issue)]
        for surface, ttl, issue in cases:
            options = {"mode": "implicit"} if ttl is ... else {"mode": "implicit", "ttl": ttl}
            payload = {"model": "gpt-5.6", **surface, "prompt_cache_options": options}
            with self.subTest(surface=list(surface), ttl=ttl):
                status, output = lint_payload(payload)

                self.assert_ap11_coherent(status, output)
                found = [(item["rule_id"], item["severity"], item["issue"], item["fix"])
                         for item in output["findings"]
                         if item["evidence"] == "prompt_cache_options.ttl"]
                if issue is None:
                    self.assertEqual(status, 0, output["findings"])
                    self.assertEqual(output["cache_policy"]["ttl"], "30m" if ttl is ... else ttl)
                else:
                    self.assertEqual(found, [("AP-11", "high", *issue)])

    def test_layout_linter_accepts_responses_breakpoint_ttl_override(self):
        # Prompt-caching guide, Responses create reference, openai-node v7.45.1
        # and openai-python v3.41.0 (checked 2026-10-29): a Responses content
        # marker may set ttl "30m" or "12h"; omitted ttl inherits the request
        # default. Offline contract only; no live server acceptance observed.
        blocks = {
            "input_text": {"type": "input_text", "text": "Stable shared policy"},
            "input_image": {"type": "input_image", "image_url": "https://example.com/a.png"},
            "input_file": {"type": "input_file", "file_id": "file-stable"},
        }
        for request_mode in ("explicit", "implicit"):
            for block_type, block in blocks.items():
                for marker in ({"mode": "explicit"}, {"mode": "explicit", "ttl": "30m"},
                               {"mode": "explicit", "ttl": "12h"}):
                    payload = gpt61_sol_payload(
                        prompt_cache_options={"mode": request_mode, "ttl": "30m"}
                    )
                    payload["input"][0]["content"][0] = {**block, "prompt_cache_breakpoint": marker}
                    with self.subTest(mode=request_mode, block=block_type, marker=marker):
                        status, output = lint_payload(payload)

                        self.assert_ap11_coherent(status, output)
                        self.assertEqual(status, 0, output["findings"])
                        policy = output["cache_policy"]
                        self.assertTrue(policy["validated"])
                        self.assertEqual(policy["mode"], request_mode)
                        self.assertEqual(policy["ttl"], "30m")
                        self.assertEqual(policy["explicit_breakpoints"], 1)

        # Guide "Mix lifetimes in one request" shape: 12h prefix, inherited 30m.
        mixed = gpt61_sol_payload()
        mixed["input"][0]["content"][0]["prompt_cache_breakpoint"] = {"mode": "explicit", "ttl": "12h"}
        mixed["input"][1]["content"] = [
            {"type": "input_text", "text": "Session context",
             "prompt_cache_breakpoint": {"mode": "explicit"}},
            {"type": "input_text", "text": "Current question"},
        ]
        status, output = lint_payload(mixed)
        self.assert_ap11_coherent(status, output)
        self.assertEqual(status, 0, output["findings"])
        self.assertEqual(output["cache_policy"]["explicit_breakpoints"], 2)

        # Same acceptance for every existing direct model ID, and no others.
        linter = load_script_module("layout_linter.py")
        for model in sorted(linter.EXPLICIT_CACHE_MODELS):
            payload = gpt61_sol_payload(model=model)
            payload["input"][0]["content"][0]["prompt_cache_breakpoint"]["ttl"] = "12h"
            with self.subTest(model=model):
                policy = linter.lint(payload)["cache_policy"]
                self.assertTrue(policy["valid"])
                self.assertEqual(policy["explicit_breakpoints"], 1)

    def test_layout_linter_keeps_breakpoint_ttl_rejections(self):
        def responses(marker=None, block_type="input_text", **overrides):
            payload = gpt61_sol_payload(**overrides)
            block = payload["input"][0]["content"][0]
            block["type"] = block_type
            if marker is not None:
                block["prompt_cache_breakpoint"] = marker
            return payload

        def chat(marker):
            payload = gpt61_sol_payload("chat")
            payload["messages"][0]["content"][0]["prompt_cache_breakpoint"] = marker
            return payload

        def item_level_marker():
            payload = responses()
            del payload["input"][0]["content"][0]["prompt_cache_breakpoint"]
            payload["input"][0]["prompt_cache_breakpoint"] = {"mode": "explicit", "ttl": "12h"}
            return payload

        marker_path = "$.input[0].content[0].prompt_cache_breakpoint"
        chat_path = "$.messages[0].content[0].prompt_cache_breakpoint"
        rejected = "must be exactly"
        twelve = {"mode": "explicit", "ttl": "12h"}
        # (label, payload, evidence, issue, explicit_breakpoints)
        cases = [
            ("chat 12h", chat(twelve), chat_path, rejected, 0),
            ("chat 30m", chat({"mode": "explicit", "ttl": "30m"}), chat_path, rejected, 0),
            ("ttl 1h", responses({"mode": "explicit", "ttl": "1h"}), marker_path, rejected, 0),
            ("ttl 24h", responses({"mode": "explicit", "ttl": "24h"}), marker_path, rejected, 0),
            ("ttl case", responses({"mode": "explicit", "ttl": "12H"}), marker_path, rejected, 0),
            ("ttl null", responses({"mode": "explicit", "ttl": None}), marker_path, rejected, 0),
            ("ttl int", responses({"mode": "explicit", "ttl": 720}), marker_path, rejected, 0),
            ("ttl list", responses({"mode": "explicit", "ttl": ["12h"]}), marker_path, rejected, 0),
            ("extra type", responses({**twelve, "type": "explicit"}), marker_path, rejected, 0),
            ("extra key", responses({**twelve, "scope": "shared"}), marker_path, rejected, 0),
            ("mode implicit", responses({"mode": "implicit", "ttl": "12h"}), marker_path, rejected, 0),
            ("mode missing", responses({"ttl": "12h"}), marker_path, rejected, 0),
            ("not object", responses("12h"), marker_path, rejected, 0),
            ("unsupported block", responses(twelve, block_type="output_text"),
             marker_path, "unsupported content block type", 0),
            ("item-level path", item_level_marker(), "$.input[0].prompt_cache_breakpoint",
             "supported content block", 0),
            ("request 1h", responses(twelve, prompt_cache_options={"mode": "explicit", "ttl": "1h"}),
             "prompt_cache_options.ttl", "must be 30m", 1),
            ("retention", responses(twelve, prompt_cache_retention="24h"),
             "prompt_cache_retention", "deprecated", 1),
        ]
        for label, payload, evidence, issue, count in cases:
            with self.subTest(label):
                status, output = lint_payload(payload)

                self.assert_ap11_coherent(status, output)
                self.assertEqual(status, 1, output)
                ap11 = [item for item in output["findings"] if item["rule_id"] == "AP-11"]
                self.assertTrue(
                    any(item["evidence"] == evidence and issue in item["issue"] for item in ap11),
                    ap11,
                )
                self.assertTrue(output["cache_policy"]["validated"])
                self.assertEqual(output["cache_policy"]["explicit_breakpoints"], count)

        # Unsupported model IDs and provider prefixes stay unvalidated.
        for model in ("openai/gpt-6.1-sol", "openrouter/gpt-5.6", "gpt-6.1-sol-2026-12-01"):
            with self.subTest(model=model):
                status, output = lint_payload(responses(twelve, model=model))

                self.assert_ap11_coherent(status, output)
                self.assertEqual(status, 0, output["findings"])
                self.assertEqual(output["cache_policy"]["model_support"], "unknown")
                self.assertFalse(output["cache_policy"]["validated"])
                self.assertEqual(output["cache_policy"]["explicit_breakpoints"], 0)

    def test_layout_linter_accepts_gpt61_sol_configuration_update(self):
        # Reasoning guide (verified 2026-09-30): configuration_update is a GPT-6
        # family feature in standard single-agent mode; no 6.1-specific page
        # contradicts it. This relies on the family contract, not a live call.
        payload = gpt61_sol_payload()
        payload["input"].insert(
            1, {"type": "configuration_update", "reasoning": {"effort": "high"}}
        )

        status, output = lint_payload(payload)

        self.assertEqual(status, 0, output["findings"])
        self.assertTrue(output["effort_policy"]["per_message_effort_supported"])
        self.assertEqual(output["effort_policy"]["request_effort"], "medium")
        self.assertEqual(output["effort_policy"]["per_message_effort_items"], 1)
        self.assertIn("AP-11", output["clean_checks"])
        self.assertIn("AP-15", output["clean_checks"])

    def test_layout_linter_keeps_gpt61_sol_configuration_update_limits(self):
        payload = gpt61_sol_payload(reasoning={"effort": "high", "mode": "pro"})
        payload["input"].insert(
            1,
            {
                "type": "configuration_update",
                "reasoning": {"effort": "low"},
                "instructions": "not allowed here",
            },
        )

        status, output = lint_payload(payload)

        self.assertEqual(status, 1, output)
        issues = [item["issue"] for item in output["findings"] if item["rule_id"] == "AP-15"]
        self.assertTrue(any("pro" in issue for issue in issues), issues)
        self.assertTrue(any("only reasoning.effort" in issue for issue in issues), issues)
        # The model itself is supported; only the incompatible usage is flagged.
        self.assertFalse(any("documented only" in issue for issue in issues), issues)
        self.assertTrue(output["effort_policy"]["per_message_effort_supported"])
        self.assertNotIn("AP-15", output["clean_checks"])

    def test_layout_linter_accepts_configuration_update_text_format(self):
        # openai-python v3.42.0 (commit bd61e84) types configuration_update as
        # reasoning (effort only), text.format (text or json_schema), or both,
        # with an optional echoed id. Structural acceptance says nothing about
        # server acceptance, per-model text support, or cache effects, and the
        # linter does not validate JSON-schema internals.
        text_reset = {"format": {"type": "text"}}
        schema_text = {"format": ANSWER_WITH_EVIDENCE_FORMAT}
        cases = {
            "A text json_schema": {"type": "configuration_update", "text": schema_text},
            "B text reset": {"type": "configuration_update", "text": text_reset},
            "C effort plus text": {
                "type": "configuration_update",
                "reasoning": {"effort": "high"},
                "text": schema_text,
            },
            "D effort only": {
                "type": "configuration_update",
                "reasoning": {"effort": "high"},
            },
            "O echoed id": {
                "id": "cnfu_1",
                "type": "configuration_update",
                "text": text_reset,
            },
        }
        for label, item in cases.items():
            with self.subTest(label):
                status, output = lint_payload(configuration_update_payload(item))

                self.assertEqual(status, 0, output["findings"])
                self.assertEqual(output["findings"], [])
                self.assertTrue(output["effort_policy"]["valid"])
                self.assertEqual(output["effort_policy"]["per_message_effort_items"], 1)
                self.assertTrue(output["effort_policy"]["per_message_effort_supported"])
                self.assertIn("AP-15", output["clean_checks"])

    def test_layout_linter_flags_malformed_configuration_update_shapes(self):
        schema_text = {"format": ANSWER_WITH_EVIDENCE_FORMAT}
        cases = {
            "E json_object format": {"text": {"format": {"type": "json_object"}}},
            "F text without format": {"text": {"verbosity": "low"}},
            "G empty update": {},
            "J extra instructions": {
                "reasoning": {"effort": "low"},
                "instructions": "x",
            },
            "K reasoning summary": {"reasoning": {"effort": "low", "summary": "auto"}},
            "L Beta agent key": {"agent": {"name": "x"}, "text": schema_text},
            "M text plus unknown key": {"text": schema_text, "instructions": "x"},
            "N text null": {"text": None},
            "text key beside format": {
                "text": {"format": {"type": "text"}, "verbosity": "low"}
            },
            "format not an object": {"text": {"format": "text"}},
            "format without type": {"text": {"format": {"name": "x"}}},
            "text not an object": {"text": "text"},
        }
        for label, fields in cases.items():
            payload = configuration_update_payload({"type": "configuration_update", **fields})
            with self.subTest(label):
                status, output = lint_payload(payload)

                self.assertEqual(status, 1, output)
                self.assertFalse(output["effort_policy"]["valid"])
                self.assertNotIn("AP-15", output["clean_checks"])
                ap15 = [found for found in output["findings"] if found["rule_id"] == "AP-15"]
                self.assertEqual(len(ap15), 1, ap15)
                self.assertEqual(ap15[0]["severity"], "medium")
                self.assertEqual(ap15[0]["category"], "effort-continuity")
                self.assertEqual(ap15[0]["evidence"], "$.input[0]")
                self.assertIn("only reasoning.effort", ap15[0]["issue"])
                self.assertIn("text.format", ap15[0]["issue"])
                self.assertIn("text", ap15[0]["fix"])

    def test_layout_linter_keeps_configuration_update_text_route_gates(self):
        text_reset = {"type": "configuration_update", "text": {"format": {"type": "text"}}}
        cases = {
            "H pro mode": (
                configuration_update_payload(text_reset, mode="pro"),
                "configuration_update is rejected in reasoning.mode pro",
            ),
            "I non-GPT-6 model": (
                configuration_update_payload(text_reset, model="gpt-5.6-sol"),
                "configuration_update is documented only for GPT-6 and later",
            ),
        }
        for label, (payload, issue) in cases.items():
            with self.subTest(label):
                status, output = lint_payload(payload)

                self.assertEqual(status, 1, output)
                self.assertFalse(output["effort_policy"]["valid"])
                self.assertNotIn("AP-15", output["clean_checks"])
                ap15 = [found for found in output["findings"] if found["rule_id"] == "AP-15"]
                self.assertEqual(len(ap15), 1, ap15)
                self.assertEqual(ap15[0]["severity"], "high")
                self.assertTrue(ap15[0]["issue"].startswith(issue), ap15)

    def test_layout_linter_excludes_gpt61_sol_aliases_from_direct_contract(self):
        # Exact direct IDs only: Bedrock, wrapper, and future variants need
        # their own evidence before the direct OpenAI contract applies; their
        # configuration_update support is unknown rather than rejected.
        for model in (
            "openai.gpt-6.1-sol",
            "openai/gpt-6.1-sol",
            "gpt-6.1-sol-2026-12-01",
            "gpt-6.1",
            "gpt-6.2-sol",
        ):
            payload = gpt61_sol_payload(model=model)
            payload["input"].insert(
                1, {"type": "configuration_update", "reasoning": {"effort": "high"}}
            )
            with self.subTest(model=model):
                status, output = lint_payload(payload)

                self.assertEqual(status, 0, output)
                self.assertEqual(output["cache_policy"]["model_support"], "unknown")
                self.assertFalse(output["cache_policy"]["validated"])
                self.assertNotIn("AP-11", output["clean_checks"])
                self.assertIsNone(output["effort_policy"]["per_message_effort_supported"])
                self.assertEqual(output["findings"], [])
                self.assertNotIn("AP-15", output["clean_checks"])

    def test_layout_linter_classifies_configuration_update_model_support(self):
        # Reasoning guide (fetched 2026-12-13): positional updates work on
        # supported GPT-6 and later models in standard single-agent Responses;
        # it gives no exhaustive model list. Exact verified IDs pass and direct
        # pre-GPT-6/o-series IDs are rejected. Unlisted GPT-6+ IDs and aliases,
        # including provider-prefixed pre-6 IDs, are unknown (JSON null): no
        # removal or root-effort change is prescribed for them.
        item = {"type": "configuration_update", "reasoning": {"effort": "high"}}
        cases = {
            True: ("gpt-6", "gpt-6-astra", "gpt-6-sol", "gpt-6-luna", "gpt-6.1-sol"),
            False: (
                "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5", "gpt-5.4", "gpt-4.1", "gpt-4o",
                "gpt-4o-mini-2024-07-18", "gpt-3.5-turbo", "o1", "o3-mini", "o4-mini",
            ),
            None: (
                "gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1", "gpt-6.1-sol-2026-12-01",
                "gpt-7", "gpt-10.1", "gpt-50", "openai/gpt-6.1-sol", "openai.gpt-6.1-sol",
                "openai/gpt-5.6-sol", "openai.gpt-5.4", "openrouter/openai/gpt-4o",
                "azure/o3-mini", "GPT-5.6", "my-gpt-4o-deployment", None,
            ),
        }
        for supported, models in cases.items():
            for model in models:
                with self.subTest(model=model):
                    status, output = lint_payload(configuration_update_payload(item, model))
                    policy = output["effort_policy"]
                    ap15 = [(found["severity"], found["issue"].split(";")[0])
                            for found in output["findings"] if found["rule_id"] == "AP-15"]

                    self.assertIs(policy["per_message_effort_supported"], supported)
                    self.assertEqual(policy["request_effort"], "medium")
                    self.assertEqual(policy["per_message_effort_items"], 1)
                    self.assertEqual(status, int(supported is False), output["findings"])
                    self.assertEqual(policy["validated"], supported is not None)
                    self.assertIs(policy["valid"], supported)
                    self.assertEqual("AP-15" in output["clean_checks"], supported is True)
                    self.assertEqual(ap15, [(
                        "high", "configuration_update is documented only for GPT-6 and later"
                    )] if supported is False else [])

    def test_layout_linter_keeps_independent_checks_on_unverified_routes(self):
        # AP-15 reports pro mode and effort/format shape findings on unknown routes.
        update = {"type": "configuration_update", "reasoning": {"effort": "high"}}
        malformed = {**update, "reasoning": {"effort": "high", "mode": "standard"}}
        pro = ("high", "configuration_update is rejected in reasoning.mode pro")
        shape = ("medium", "configuration_update changes only reasoning.effort and "
                 "text.format (text or json_schema)")
        pre6 = ("high", "configuration_update is documented only for GPT-6 and later")
        for model in ("gpt-6.3-astra", "gpt-10.1", "openai/gpt-5.6-sol", "gpt-5.6-sol"):
            supported = False if model == "gpt-5.6-sol" else None
            prefix = [pre6] if supported is False else []
            cases = {
                "pro": (configuration_update_payload(update, model, mode="pro"), [pro]),
                "shape": (configuration_update_payload(malformed, model), [shape]),
                "both": (configuration_update_payload(malformed, model, mode="pro"), [pro, shape]),
            }
            for label, (payload, expected) in cases.items():
                with self.subTest(model=model, case=label):
                    status, output = lint_payload(payload)
                    policy = output["effort_policy"]
                    found = [(item["severity"], item["issue"].split(";")[0])
                             for item in output["findings"]]

                    self.assertEqual(status, 1, output)
                    self.assertEqual(found, prefix + expected)
                    self.assertIs(policy["per_message_effort_supported"], supported)
                    self.assertEqual(policy["request_effort"], "medium")
                    self.assertTrue(policy["validated"])
                    self.assertIs(policy["valid"], False)
                    self.assertNotIn("AP-15", output["clean_checks"])

    def test_layout_linter_keeps_provider_absent_effort_default(self):
        # Unknown (null) support is scoped to OpenAI routes; no provider keeps False.
        status, output = lint_payload({})
        policy = output["effort_policy"]
        self.assertEqual(status, 0, output)
        self.assertEqual(
            [policy[key] for key in ("provider", "per_message_effort_supported", "validated", "valid")],
            [None, False, False, None],
        )

    def test_layout_linter_flags_configuration_update_outside_gpt6(self):
        with tempfile.TemporaryDirectory() as tmp:
            request_path = Path(tmp) / "request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "model": "gpt-5.6-terra",
                        "input": [
                            {"role": "developer", "content": "Stable policy"},
                            {
                                "type": "configuration_update",
                                "reasoning": {"effort": "high"},
                            },
                            {"role": "user", "content": "Question"},
                        ],
                    }
                )
            )

            result = run_script("layout_linter.py", request_path)

        self.assertEqual(result.returncode, 1, result.stderr)
        output = json.loads(result.stdout)
        finding = next(
            item for item in output["findings"] if item["rule_id"] == "AP-15"
        )
        self.assertEqual(finding["category"], "effort-continuity")
        self.assertIn("GPT-6", finding["issue"])
        self.assertEqual(finding["evidence"], "$.input[1]")
        self.assertFalse(output["effort_policy"]["per_message_effort_supported"])
        self.assertNotIn("AP-15", output["clean_checks"])

    def test_layout_linter_flags_configuration_update_in_pro_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            request_path = Path(tmp) / "request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "model": "gpt-6-astra",
                        "reasoning": {"effort": "high", "mode": "pro"},
                        "input": [
                            {"role": "developer", "content": "Stable policy"},
                            {
                                "type": "configuration_update",
                                "reasoning": {"effort": "low"},
                                "instructions": "not allowed here",
                            },
                        ],
                    }
                )
            )

            result = run_script("layout_linter.py", request_path)

        self.assertEqual(result.returncode, 1, result.stderr)
        output = json.loads(result.stdout)
        issues = [
            item["issue"] for item in output["findings"] if item["rule_id"] == "AP-15"
        ]
        self.assertTrue(any("pro" in issue for issue in issues), issues)
        self.assertTrue(
            any("only reasoning.effort" in issue for issue in issues), issues
        )

    def test_layout_linter_validates_anthropic_per_message_effort(self):
        with tempfile.TemporaryDirectory() as tmp:
            request_path = Path(tmp) / "request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "model": "claude-fable-5-1",
                        "max_tokens": 4096,
                        "output_config": {"effort": "high"},
                        "system": [
                            {
                                "type": "text",
                                "text": "Stable policy",
                                "cache_control": {"type": "ephemeral"},
                            }
                        ],
                        "messages": [
                            {"role": "user", "content": "Plan the migration."},
                            {"role": "assistant", "content": "Three steps."},
                            {
                                "role": "system",
                                "content": [],
                                "output_config": {"effort": "low"},
                            },
                            {"role": "user", "content": "Summarize it."},
                        ],
                    }
                )
            )

            result = run_script("layout_linter.py", request_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertIn("AP-15", output["clean_checks"])
        self.assertEqual(output["effort_policy"]["provider"], "anthropic")
        self.assertEqual(output["effort_policy"]["request_effort"], "high")
        self.assertEqual(output["effort_policy"]["per_message_effort_items"], 1)
        self.assertTrue(output["effort_policy"]["per_message_effort_supported"])
        self.assertEqual(
            output["effort_policy"]["beta_header"],
            "mid-conversation-output-config-2026-07-01",
        )

    def test_layout_linter_accepts_opus_5_5_per_message_effort(self):
        with tempfile.TemporaryDirectory() as tmp:
            request_path = Path(tmp) / "request.json"
            request_path.write_text(json.dumps({
                "model": "claude-opus-5-5",
                "output_config": {"effort": "medium"},
                "messages": [
                    {"role": "user", "content": "Plan."},
                    {"role": "system", "content": [], "output_config": {"effort": "high"}},
                    {"role": "user", "content": "Review."},
                ],
            }))

            result = run_script("layout_linter.py", request_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertTrue(output["effort_policy"]["per_message_effort_supported"])
        self.assertIn("AP-15", output["clean_checks"])

    def assert_effort_json_matches_exit(self, status, output):
        ap15 = [item for item in output["findings"] if item["rule_id"] == "AP-15"]
        self.assertEqual(status, 1 if output["findings"] else 0, output)
        self.assertEqual(output["status"], "findings" if output["findings"] else "ok")
        self.assertEqual(output["effort_policy"]["valid"], not ap15)
        self.assertEqual("AP-15" in output["clean_checks"], not ap15)

    def test_layout_linter_accepts_sonnet_5_5_adaptive_per_message_effort(self):
        # Adaptive thinking may be explicit or omitted (equivalent on Sonnet 5.5);
        # either way per-message effort may change freely.
        for thinking in ("adaptive", None):
            for effort in ("high", None):
                with self.subTest(thinking=thinking, effort=effort):
                    status, output = lint_payload(
                        claude_effort_payload(["low", "max"], thinking, effort)
                    )

                    self.assertEqual(status, 0, output)
                    self.assert_effort_json_matches_exit(status, output)
                    policy = output["effort_policy"]
                    self.assertTrue(policy["per_message_effort_supported"])
                    self.assertEqual(policy["per_message_effort_items"], 2)
                    self.assertIsNone(policy["between_tools_effort"])
                    self.assertEqual(
                        policy["beta_header"], "mid-conversation-output-config-2026-07-01"
                    )

    def test_layout_linter_flags_sonnet_5_5_between_tools_effort_change(self):
        # Explicit request effort sets the level in effect; omitted means the
        # documented Sonnet 5.5 Claude API default, high.
        for effort, levels, in_effect, changed in (
            ("medium", ["low"], "medium", [2]),
            ("low", ["high"], "low", [2]),
            (None, ["medium"], "high", [2]),
            ("medium", ["medium", "low", "medium"], "medium", [3]),
        ):
            with self.subTest(effort=effort, levels=levels):
                status, output = lint_payload(
                    claude_effort_payload(levels, "between_tools", effort)
                )

                self.assertEqual(status, 1, output)
                self.assert_effort_json_matches_exit(status, output)
                findings = [
                    item for item in output["findings"] if item["rule_id"] == "AP-15"
                ]
                self.assertEqual(
                    [item["evidence"] for item in findings],
                    [f"$.messages[{index}]" for index in changed],
                )
                self.assertTrue(all(item["severity"] == "high" for item in findings))
                self.assertIn("between_tools", findings[0]["issue"])
                self.assertIn(in_effect, findings[0]["issue"])
                self.assertIn("adaptive", findings[0]["fix"])
                policy = output["effort_policy"]
                self.assertTrue(policy["per_message_effort_supported"])
                self.assertEqual(policy["between_tools_effort"], in_effect)
                self.assertFalse(policy["valid"])

    def test_layout_linter_accepts_sonnet_5_5_between_tools_unchanged_effort(self):
        for effort, levels in (
            ("medium", ["medium"]),
            ("low", ["low", "low"]),
            (None, ["high"]),
            ("high", ["high", "high"]),
        ):
            with self.subTest(effort=effort, levels=levels):
                status, output = lint_payload(
                    claude_effort_payload(levels, "between_tools", effort)
                )

                self.assertEqual(status, 0, output)
                self.assert_effort_json_matches_exit(status, output)
                self.assertEqual(
                    output["effort_policy"]["between_tools_effort"], effort or "high"
                )

    def test_layout_linter_keeps_sonnet_5_5_contract_exact(self):
        # Sonnet 5 has no per-message effort; Bedrock-style and dated IDs need
        # their own evidence before the direct contract applies.
        for model in (
            "claude-sonnet-5",
            "anthropic.claude-sonnet-5-5",
            "claude-sonnet-5-5-20260928",
        ):
            with self.subTest(model=model):
                status, output = lint_payload(
                    claude_effort_payload(["low"], "adaptive", "high", model=model)
                )

                self.assertEqual(status, 1, output)
                self.assert_effort_json_matches_exit(status, output)
                policy = output["effort_policy"]
                self.assertFalse(policy["per_message_effort_supported"])
                self.assertIsNone(policy["beta_header"])
                self.assertIsNone(policy["between_tools_effort"])
                issue = next(
                    item["issue"]
                    for item in output["findings"]
                    if item["rule_id"] == "AP-15"
                )
                self.assertIn("Sonnet 5.5", issue)

    def test_layout_linter_limits_between_tools_check_to_sonnet_5_5(self):
        # The fixed-effort restriction is documented only for Sonnet 5.5; prior
        # supported models keep their existing per-message behavior.
        for model in ("claude-opus-5-5", "claude-fable-5-1", "claude-opus-5"):
            with self.subTest(model=model):
                status, output = lint_payload(
                    claude_effort_payload(["low"], "between_tools", "high", model=model)
                )

                self.assertEqual(status, 0, output)
                self.assert_effort_json_matches_exit(status, output)
                self.assertIsNone(output["effort_policy"]["between_tools_effort"])
        linter = load_script_module("layout_linter.py")
        self.assertIn("claude-sonnet-5-5", linter.PER_MESSAGE_EFFORT_MODELS)
        self.assertNotIn("claude-sonnet-5", linter.PER_MESSAGE_EFFORT_MODELS)

    def test_layout_linter_accepts_direct_fable_mythos_haiku_per_message_effort(self):
        # Direct Claude API IDs added by the per-message effort availability
        # table; adaptive thinking (explicit or omitted) varies effort freely.
        for model in ("claude-fable-5-2", "claude-mythos-5-2", "claude-haiku-5-5"):
            for thinking in ("adaptive", None):
                with self.subTest(model=model, thinking=thinking):
                    status, output = lint_payload(
                        claude_effort_payload(["high"], thinking, "medium", model=model)
                    )

                    self.assertEqual(status, 0, output)
                    self.assert_effort_json_matches_exit(status, output)
                    policy = output["effort_policy"]
                    self.assertTrue(policy["per_message_effort_supported"])
                    self.assertEqual(
                        policy["beta_header"], "mid-conversation-output-config-2026-07-01"
                    )
                    self.assertIsNone(policy["between_tools_effort"])
        self.assertEqual(
            load_script_module("layout_linter.py").PER_MESSAGE_EFFORT_MODELS,
            {
                "claude-fable-5-2",
                "claude-mythos-5-2",
                "claude-fable-5-1",
                "claude-mythos-5-1",
                "claude-opus-5-5",
                "claude-opus-5",
                "claude-sonnet-5-5",
                "claude-haiku-5-5",
            },
        )

    def test_layout_linter_flags_haiku_5_5_disabled_thinking_effort_change(self):
        # Haiku 5.5 thinking disabled fixes effort at explicit top-level effort,
        # else the documented default medium; a new per-message level is 400.
        for effort, levels, in_effect, changed in (
            (None, ["high"], "medium", [2]),
            ("low", ["medium"], "low", [2]),
            ("high", ["high", "low"], "high", [3]),
        ):
            with self.subTest(effort=effort, levels=levels):
                status, output = lint_payload(
                    claude_effort_payload(levels, "disabled", effort, model="claude-haiku-5-5")
                )

                self.assertEqual(status, 1, output)
                self.assert_effort_json_matches_exit(status, output)
                findings = [
                    item for item in output["findings"] if item["rule_id"] == "AP-15"
                ]
                self.assertEqual(
                    [item["evidence"] for item in findings],
                    [f"$.messages[{index}]" for index in changed],
                )
                self.assertTrue(all(item["severity"] == "high" for item in findings))
                self.assertIn("disabled", findings[0]["issue"])
                self.assertNotIn("between_tools", findings[0]["issue"])
                self.assertIn(repr(in_effect), findings[0]["issue"])
                self.assertIn("adaptive", findings[0]["fix"])
                policy = output["effort_policy"]
                self.assertTrue(policy["per_message_effort_supported"])
                self.assertEqual(
                    policy["beta_header"], "mid-conversation-output-config-2026-07-01"
                )
                self.assertIsNone(policy["between_tools_effort"])
                self.assertFalse(policy["valid"])

    def test_layout_linter_accepts_haiku_5_5_disabled_thinking_unchanged_effort(self):
        for effort, levels in (
            (None, ["medium"]),
            ("medium", ["medium"]),
            ("low", ["low", "low"]),
            ("high", ["high"]),
        ):
            with self.subTest(effort=effort, levels=levels):
                status, output = lint_payload(
                    claude_effort_payload(levels, "disabled", effort, model="claude-haiku-5-5")
                )

                self.assertEqual(status, 0, output)
                self.assert_effort_json_matches_exit(status, output)
                self.assertIsNone(output["effort_policy"]["between_tools_effort"])

    def test_layout_linter_keeps_new_per_message_contract_exact(self):
        # Dated, Bedrock-style, and older IDs stay unvalidated for this contract.
        for model in (
            "claude-haiku-5-5-20261109",
            "anthropic.claude-haiku-5-5",
            "global.anthropic.claude-fable-5-2",
            "claude-mythos-5-2-20261109",
            "claude-fable-5",
        ):
            with self.subTest(model=model):
                status, output = lint_payload(
                    claude_effort_payload(["high"], None, "medium", model=model)
                )

                self.assertEqual(status, 1, output)
                self.assert_effort_json_matches_exit(status, output)
                policy = output["effort_policy"]
                self.assertFalse(policy["per_message_effort_supported"])
                self.assertIsNone(policy["beta_header"])
                issue = next(
                    item["issue"]
                    for item in output["findings"]
                    if item["rule_id"] == "AP-15"
                )
                self.assertIn("Haiku 5.5", issue)
                # Unvalidated IDs must not be asserted to 400 or restart cache.
                self.assertIn("exact direct Claude API", issue)
                self.assertIn("unvalidated", issue)
                self.assertNotIn("400", issue)
                self.assertNotIn("restart", issue)

    def test_per_message_effort_contract_is_documented(self):
        refs = ROOT / "audit-prompt-caching" / "references"
        ap15 = next(
            rule
            for rule in json.loads((refs / "rules.json").read_text())["rules"]
            if rule["id"] == "AP-15"
        )
        for model in ("claude-fable-5-2", "claude-mythos-5-2", "claude-haiku-5-5"):
            self.assertIn(model, ap15["fix"], model)
        self.assertIn("disabled", ap15["avoid"])
        reference = (refs / "anthropic.md").read_text()
        paragraph = reference.split("**Per-message effort (beta)**", 1)[1]
        paragraph = paragraph.split("\n\n", 1)[0]
        for required in (
            "`claude-fable-5-2`",
            "`claude-mythos-5-2`",
            "`claude-haiku-5-5`",
            "disabled",
            "`medium`",
            "anthropic_beta",
            "Claude Code",
            "applies by position",
            "Keep it in place on later requests",
            "On the direct Claude API, models without it",
            "cache reads",
        ):
            self.assertIn(required, paragraph, required)
        # Position decides when the level starts: a system message right after a
        # new-input user turn applies to that turn's reply, so this phrase is wrong.
        self.assertNotIn("from the next `user` turn", paragraph)
        checklist = reference.split("## Audit Checklist", 1)[1].split("\n## ", 1)[0]
        ap15_item = next(line for line in checklist.splitlines() if "(AP-15)" in line)
        self.assertIn("(#effort-changes-and-the-cache)", ap15_item)
        self.assertIn("https://platform.claude.com/docs/en/build-with-claude/effort-per-message", reference)
        evals = json.loads(
            (ROOT / "audit-prompt-caching" / "evals" / "evals.json").read_text()
        )
        eval35 = next(item for item in evals["evals"] if item["id"] == 35)
        self.assertNotIn("не на Bedrock", eval35["expected_output"])

    def test_sonnet_5_5_effort_contract_is_documented(self):
        refs = ROOT / "audit-prompt-caching" / "references"
        ap15 = next(
            rule
            for rule in json.loads((refs / "rules.json").read_text())["rules"]
            if rule["id"] == "AP-15"
        )
        self.assertIn("claude-sonnet-5-5", ap15["fix"])
        self.assertIn("between_tools", ap15["avoid"])
        playbook = (refs / "agent-tools.md").read_text()
        self.assertIn("anthropic.md#effort-changes-and-the-cache", playbook)
        reference = (refs / "anthropic.md").read_text()
        section = reference.split("## Claude Sonnet 5.5 Cache Snapshot", 1)[1]
        section = section.split("\n## ", 1)[0]
        for required in (
            "Verified 2026-10-02",
            "`claude-sonnet-5-5`",
            "512-token",
            "1-hour",
            "mid-conversation-output-config-2026-07-01",
            "between_tools",
            "defaults to `high`",
            "2026-08-31",
            "400",
            "organization_binding_mismatch",
            "input_transformations",
            "Claude Sonnet 5 lacks",
            "surface",
        ):
            self.assertIn(required, section, required)
        self.assertIn("https://platform.claude.com/docs/en/models/sonnet-5-5/whats-new-sonnet-5-5", reference)

    def test_ap15_rule_and_agent_playbook_match_supported_effort_models(self):
        refs = ROOT / "audit-prompt-caching" / "references"
        rules = json.loads((refs / "rules.json").read_text())
        ap15 = next(rule for rule in rules["rules"] if rule["id"] == "AP-15")
        playbook = (refs / "agent-tools.md").read_text()
        for model in ("gpt-6-astra", "gpt-6-sol", "gpt-6-luna"):
            self.assertIn(model, ap15["fix"], model)
            self.assertIn(model, playbook, model)
        # Claude per-message effort models and fixed-effort thinking modes live
        # only in anthropic.md; the playbook AP-15 bullet links there instead.
        bullet = next(
            line for line in playbook.splitlines() if "per-step effort router" in line
        )
        self.assertIn("(anthropic.md#effort-changes-and-the-cache)", bullet)
        self.assertNotRegex(bullet, r"`claude-[^`]+`")
        effort = (refs / "anthropic.md").read_text()
        effort = effort.split("### Effort changes and the cache", 1)[1].split("\n## ", 1)[0]
        for required in ("Opus 5.5", "Sonnet 5.5", "`claude-haiku-5-5`", "`between_tools`", "`disabled`"):
            self.assertIn(required, effort, required)
        self.assertIn("claude-opus-5-5", ap15["fix"])
        # The playbook's direct OpenAI configuration_update list must name
        # exactly the linter's exact-ID allowlist (no wildcard or Bedrock ID).
        listed = re.search(
            r"`configuration_update` on standard single-agent ((?:`[^`]+`/)*`[^`]+`)",
            playbook,
        )
        self.assertIsNotNone(listed, "playbook configuration_update model list")
        self.assertEqual(
            set(re.findall(r"`([^`]+)`", listed.group(1))),
            load_script_module("layout_linter.py").CONFIGURATION_UPDATE_MODELS,
        )
        self.assertIn("gpt-6.1-sol", re.findall(r"`([^`]+)`", listed.group(1)))

    def test_layout_linter_flags_anthropic_per_message_effort_on_unsupported_model(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            request_path = Path(tmp) / "request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "model": "claude-fable-5",
                        "messages": [
                            {"role": "user", "content": "Plan the migration."},
                            {
                                "role": "system",
                                "content": [],
                                "output_config": {"effort": "low"},
                            },
                            {"role": "user", "content": "Summarize it."},
                        ],
                    }
                )
            )

            result = run_script("layout_linter.py", request_path)

        self.assertEqual(result.returncode, 1, result.stderr)
        output = json.loads(result.stdout)
        finding = next(
            item for item in output["findings"] if item["rule_id"] == "AP-15"
        )
        self.assertEqual(finding["evidence"], "$.messages[1]")
        self.assertIn("per-message effort", finding["issue"])
        self.assertFalse(output["effort_policy"]["per_message_effort_supported"])

    def test_layout_linter_reports_effort_policy_without_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            request_path = Path(tmp) / "request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "model": "gpt-5.4",
                        "messages": [{"role": "user", "content": "Question"}],
                    }
                )
            )

            result = run_script("layout_linter.py", request_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["effort_policy"]["provider"], "openai")
        self.assertIsNone(output["effort_policy"]["request_effort"])
        self.assertEqual(output["effort_policy"]["per_message_effort_items"], 0)
        self.assertNotIn("AP-15", output["clean_checks"])

    def test_layout_fixtures_cover_effort_continuity(self):
        good_astra = FIXTURES / "layout" / "good_openai_astra_effort_request.json"
        bad_astra = FIXTURES / "layout" / "bad_openai_astra_effort_request.json"
        good_claude = FIXTURES / "layout" / "good_anthropic_effort_request.json"
        bad_claude = FIXTURES / "layout" / "bad_anthropic_effort_request.json"
        for path in (good_astra, bad_astra, good_claude, bad_claude):
            self.assertTrue(path.exists(), f"missing fixture: {path}")

        for path in (good_astra, good_claude):
            result = run_script("layout_linter.py", path)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("AP-15", json.loads(result.stdout)["clean_checks"])

        for path in (bad_astra, bad_claude):
            result = run_script("layout_linter.py", path)
            self.assertEqual(result.returncode, 1, result.stderr)
            rule_ids = {
                item["rule_id"] for item in json.loads(result.stdout)["findings"]
            }
            self.assertIn("AP-15", rule_ids)

    def test_layout_linter_leaves_provider_wrappers_unvalidated(self):
        with tempfile.TemporaryDirectory() as tmp:
            request_path = Path(tmp) / "request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "model": "openrouter/gpt-5.6",
                        "messages": [{"role": "user", "content": "Question"}],
                        "prompt_cache_options": {"mode": "made-up"},
                    }
                )
            )

            result = run_script("layout_linter.py", request_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertFalse(output["cache_policy"]["validated"])
        self.assertEqual(output["cache_policy"]["model_support"], "unknown")
        self.assertNotIn("AP-11", output["clean_checks"])

    def test_layout_linter_returns_usage_error_for_malformed_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            request_path = Path(tmp) / "request.json"
            request_path.write_text("{")

            result = run_script("layout_linter.py", request_path)

        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid request JSON", result.stderr)

    def test_productization_files_cover_ci_and_governance(self):
        ci_path = ROOT / ".github" / "workflows" / "ci.yml"
        license_path = ROOT / "LICENSE"
        contributing_path = ROOT / "CONTRIBUTING.md"

        self.assertTrue(ci_path.exists(), "missing GitHub Actions CI workflow")
        self.assertTrue(license_path.exists(), "missing repository license")
        self.assertTrue(contributing_path.exists(), "missing contribution guide")

        ci = ci_path.read_text()
        for expected in (
            "python3 -m unittest discover -s tests -p 'test_*.py'",
            "validate_skill_package.py audit-prompt-caching",
            "run_trigger_eval.py audit-prompt-caching",
            "compile(path.read_text()",
            "fetch-depth: 0",
            "git diff --check \"${BASE_SHA}...HEAD\"",
            "git diff-tree --check --no-commit-id --root -r HEAD",
            "find . \\( -name __pycache__ -o -name '*.pyc' \\) -print",
            "PYTHONDONTWRITEBYTECODE",
        ):
            self.assertIn(expected, ci)
        self.assertNotIn("rm -rf", ci)

    def test_install_script_installs_full_skill_from_local_source(self):
        installer = ROOT / "install.sh"

        with tempfile.TemporaryDirectory() as tmp:
            install_parent = Path(tmp) / "skills"

            result = subprocess.run(
                [
                    "bash",
                    str(installer),
                    "--source-dir",
                    str(ROOT),
                    "--dir",
                    str(install_parent),
                    "--force",
                ],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            installed = install_parent / "audit-prompt-caching"
            for required in [
                "SKILL.md",
                "references/openai.md",
                "scripts/analyze_usage_logs.py",
                "evals/evals.json",
            ]:
                self.assertTrue(
                    (installed / required).exists(),
                    f"missing installed path: {required}",
                )
            self.assertIn(str(installed), result.stdout)

    def test_install_script_refuses_existing_target_without_force(self):
        installer = ROOT / "install.sh"

        with tempfile.TemporaryDirectory() as tmp:
            install_parent = Path(tmp) / "skills"
            existing = install_parent / "audit-prompt-caching"
            existing.mkdir(parents=True)
            marker = existing / "user-file.txt"
            marker.write_text("keep me")

            result = subprocess.run(
                [
                    "bash",
                    str(installer),
                    "--source-dir",
                    str(ROOT),
                    "--dir",
                    str(install_parent),
                ],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(marker.read_text(), "keep me")
            self.assertIn("--force", result.stderr)

    def test_install_script_exposes_simple_install_contract(self):
        installer = ROOT / "install.sh"
        readme = (ROOT / "README.md").read_text()

        self.assertTrue(installer.exists(), "missing install.sh")
        syntax = subprocess.run(
            ["bash", "-n", str(installer)],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

        install_text = installer.read_text()
        for expected in [
            "--agent codex",
            "--agent claude",
            "--agent both",
            "--dir",
            "--source-dir",
            "--force",
            "~/.codex/skills/audit-prompt-caching",
        ]:
            self.assertIn(expected, install_text)

        self.assertIn(
            "npx skills add https://github.com/sernote/audit-prompt-caching --skill audit-prompt-caching",
            readme,
        )
        self.assertNotIn("Manual Install", readme)
        self.assertNotIn("raw.githubusercontent.com/sernote/audit-prompt-caching/main/install.sh", readme)

    def test_usage_guide_demo_uses_successful_linter_command(self):
        guide = (ROOT / "docs" / "usage.md").read_text()

        self.assertIn("fixtures/layout/good_openai_request.json", guide)
        self.assertIn("fixtures/layout/good_openai_responses_request.json", guide)
        self.assertIn("Responses-style", guide)
        self.assertNotIn(
            "python3 audit-prompt-caching/scripts/layout_linter.py \\\n"
            "  fixtures/layout/bad_openai_request.json",
            guide,
        )

    def test_readme_front_door_has_adoption_assets(self):
        readme = (ROOT / "README.md").read_text()
        guide = (ROOT / "docs" / "usage.md").read_text()

        for required in [
            "[![CI]",
            "LLM Cache Audit Skill",
            "Quick Start",
            "docs/first-audit.md",
            "examples/first-audit/README.md",
            "docs/usage.md#bundled-scripts",
            "docs/usage.md#synthetic-usage-and-roi",
            "docs/usage.md#example-prompts",
            "docs/routing-capture.md",
            "git clone --depth 1",
        ]:
            self.assertIn(required, readme)
        self.assertIn("59.62%", guide)
        self.assertIn("$34.60 -> $23.10", guide)
        self.assertNotIn("Prompt Cache Doctor", readme)

    def test_usage_guide_examples_cover_non_obvious_audit_scenarios(self):
        guide = (ROOT / "docs" / "usage.md").read_text()

        for required in [
            "OpenAI-compatible wrapper ambiguity",
            "Claude automatic caching writes every request",
            "Bedrock Converse cross-region cachePoint",
            "MCP tool registry drift",
            "vLLM/SGLang multi-replica KV",
            "High cached tokens, low savings",
        ]:
            self.assertIn(required, guide)

    def test_skill_description_has_stronger_trigger_surface(self):
        skill = (ROOT / "audit-prompt-caching" / "SKILL.md").read_text()

        for required in [
            "Use whenever the user mentions",
            "LLM cost or speed regressed",
            "repeated long prompts",
            "speeding up agents",
        ]:
            self.assertIn(required, skill)

    def test_skill_triggers_on_llm_request_shape_changes(self):
        skill = (ROOT / "audit-prompt-caching" / "SKILL.md").read_text()

        for required in [
            "LLM request shape",
            "prompt text",
            "message order",
            "request builders",
            "provider API surface",
            "model/router settings",
            "context compaction",
            "repeated long prompts, TTFT, cached-token telemetry, or LLM cost",
            "ordinary short prompt edits",
        ]:
            self.assertIn(required, skill)

    def test_skill_defines_explicit_review_default(self):
        skill = (ROOT / "audit-prompt-caching" / "SKILL.md").read_text()

        for required in [
            "Explicit Review Default",
            'asks only "review"',
            "cache-focused review",
            "Do not perform a general code review",
        ]:
            self.assertIn(required, skill)

    def test_trigger_eval_covers_request_shape_change_cases(self):
        trigger_eval = json.loads(
            (ROOT / "audit-prompt-caching" / "evals" / "trigger_eval.json").read_text()
        )
        queries = "\n".join(item["query"] for item in trigger_eval)

        for required in [
            "PR only changes the system prompt wording",
            "moved the shared policy document after the user question",
            "changes tool registry order and response_format serialization",
            "switched from direct Anthropic to OpenRouter",
            "scaled vLLM pods and did not touch prompts",
            "LLM cost increased after an agent refactor",
            "GPT-5.6 prompt_cache_options",
            "Rewrite this short greeting prompt",
        ]:
            self.assertIn(required, queries)

    def test_evals_cover_explicit_review_request(self):
        evals = json.loads(
            (ROOT / "audit-prompt-caching" / "evals" / "evals.json").read_text()
        )
        trigger_eval = json.loads(
            (ROOT / "audit-prompt-caching" / "evals" / "trigger_eval.json").read_text()
        )
        prompts = "\n".join(item["prompt"] for item in evals["evals"])
        expected = "\n".join(item["expected_output"] for item in evals["evals"])
        trigger_queries = "\n".join(item["query"] for item in trigger_eval)

        self.assertIn("Use $audit-prompt-caching. Сделай ревью.", prompts)
        self.assertIn("cache-focused review", expected)
        self.assertIn("not a general code review", expected)
        self.assertIn("Use $audit-prompt-caching. Сделай ревью.", trigger_queries)

    def test_skill_package_has_report_template_and_actionable_sections(self):
        skill = (ROOT / "audit-prompt-caching" / "SKILL.md").read_text()

        self.assertIn("When to use", skill)
        self.assertIn("When not to use", skill)
        self.assertIn("Applicability Gate", skill)
        self.assertIn("extract_llm_calls.py", skill)
        self.assertIn("validate_skill_package.py", skill)
        self.assertIn("run_trigger_eval.py", skill)
        self.assertIn("file:line | severity | provider/engine | issue", skill)
        self.assertTrue(
            (ROOT / "audit-prompt-caching" / "references" / "report-template.md").exists()
        )

    def test_skill_has_agent_first_contracts_and_playbooks(self):
        skill = (ROOT / "audit-prompt-caching" / "SKILL.md").read_text()

        for required in [
            "Agent-First Output Contracts",
            "Quick triage",
            "Code audit findings",
            "Provider migration risk",
            "Agent loop audit",
            "Not worth caching",
            "Audit Playbooks",
            "OpenAI cached_tokens=0",
            "Claude/Bedrock/OpenRouter writes without reads",
            "Dynamic tools in long agent loops",
            "High hit rate but no savings",
            "OpenAI-compatible wrapper ambiguity",
            "Agent-First Quality Bar",
        ]:
            self.assertIn(required, skill)

    def test_report_template_covers_agent_first_outputs(self):
        template = (
            ROOT / "audit-prompt-caching" / "references" / "report-template.md"
        ).read_text()

        for required in [
            "Output Contract Selector",
            "Measurement change",
            "Prompt behavior change",
            "Provider/routing change",
            "Evidence Needed Next",
            "evidence_type",
            "do_not_do_yet",
            "Agent Loop Audit",
            "Not Worth Caching",
        ]:
            self.assertIn(required, template)

    def test_agent_first_evals_cover_project_change_and_wrapper_decisions(self):
        evals = json.loads(
            (ROOT / "audit-prompt-caching" / "evals" / "evals.json").read_text()
        )
        combined_prompts = "\n".join(item["prompt"] for item in evals["evals"])
        combined_expected = "\n".join(item["expected_output"] for item in evals["evals"])

        for required in [
            "new OpenAI prompt caching docs",
            "Do we need to change the project",
            "OpenAI-compatible",
            "prompt_cache_key",
            "MCP tool registry",
            "not worth changing the cache setup",
            "GPT-5.6",
            "prompt_cache_options",
            "cache_write_tokens",
            "pricing",
        ]:
            self.assertIn(required, combined_prompts + "\n" + combined_expected)

    def test_skill_routes_minimal_gpt56_cache_audit_tools(self):
        skill = (ROOT / "audit-prompt-caching" / "SKILL.md").read_text()

        for required in [
            "prompt_cache_options",
            "prompt_cache_breakpoint",
            "cache_write_tokens",
            "--accounting-mode",
            "--cache-write-rate",
            "--cache-write-input-price-per-mtok",
            "--roi-json",
            "whole-input comparison",
            "does not prove explicit breakpoint reuse",
        ]:
            self.assertIn(required, skill)

    def test_skill_requires_project_context_language_and_script_transparency(self):
        skill = (ROOT / "audit-prompt-caching" / "SKILL.md").read_text()

        for required in [
            "Project Context Gate",
            "Language Match Rule",
            "Script Transparency Rule",
            "Applicability Before Severity",
            "review hot paths, repeat cadence, prompt families, and cache applicability",
            "explain what each bundled script reads, writes, and whether it uses network",
        ]:
            self.assertIn(required, skill)

    def test_skill_links_operational_playbook_and_observability_references(self):
        skill_dir = ROOT / "audit-prompt-caching"
        skill = (skill_dir / "SKILL.md").read_text()
        operational = skill_dir / "references" / "operational-playbook.md"
        observability = skill_dir / "references" / "observability.md"

        self.assertTrue(operational.exists(), "missing operational playbook reference")
        self.assertTrue(observability.exists(), "missing observability reference")
        self.assertIn("references/operational-playbook.md", skill)
        self.assertIn("references/observability.md", skill)

        operational_text = operational.read_text()
        for required in [
            "Quick Operational Playbook",
            "low cache hit rate",
            "stable prefix",
            "sliding",
            "provider wrapper",
            "official docs",
        ]:
            self.assertIn(required, operational_text)

        observability_text = observability.read_text()
        for required in [
            "Minimum Telemetry Contract",
            "cache_read_tokens",
            "cache_write_tokens",
            "prefix_hash",
            "first_256_token_hash",
            "Do not log raw prompts",
            "dashboard",
            "alert",
        ]:
            self.assertIn(required, observability_text)

    def test_evals_cover_project_context_and_script_transparency_feedback(self):
        evals = json.loads(
            (ROOT / "audit-prompt-caching" / "evals" / "evals.json").read_text()
        )
        combined = "\n".join(
            item["prompt"] + "\n" + item["expected_output"] for item in evals["evals"]
        )

        for required in [
            "Сделай ревью на русском",
            "7 prompt families",
            "once per day",
            "Script Transparency Rule",
            "do not mark prefix-cache findings high severity",
        ]:
            self.assertIn(required, combined)

    def test_evals_cover_operational_playbook_and_telemetry_contract(self):
        evals = json.loads(
            (ROOT / "audit-prompt-caching" / "evals" / "evals.json").read_text()
        )
        trigger_eval = json.loads(
            (ROOT / "audit-prompt-caching" / "evals" / "trigger_eval.json").read_text()
        )
        combined_evals = "\n".join(
            item["prompt"] + "\n" + item["expected_output"] for item in evals["evals"]
        )
        trigger_queries = "\n".join(item["query"] for item in trigger_eval)

        for required in [
            "quick operational playbook",
            "low cache hit rate",
            "provider wrapper ambiguity",
            "minimum telemetry contract",
            "prefix_hash",
            "first_256_token_hash",
            "Do not log raw prompts",
        ]:
            self.assertIn(required, combined_evals + "\n" + trigger_queries)

    def test_vllm_reference_covers_benchmark_validation(self):
        reference = (
            ROOT / "audit-prompt-caching" / "references" / "vllm.md"
        ).read_text()

        for required in [
            "Benchmark Validation",
            "Applicability Gate",
            "benchmarks/benchmark_prefix_caching.py",
            "vllm bench serve",
            "prefix_repetition",
            "--save-result",
            "--save-detailed",
            "vllm:prefix_cache_hits",
            "vllm:prefix_cache_queries",
            "vllm:prompt_tokens_cached",
            "Synthetic benchmark speedup",
            "production ROI",
        ]:
            self.assertIn(required, reference)

    def test_skill_detects_vllm_benchmark_workflows(self):
        skill = (ROOT / "audit-prompt-caching" / "SKILL.md").read_text()

        for required in [
            "vllm bench serve",
            "prefix_repetition",
            "benchmark_prefix_caching.py",
        ]:
            self.assertIn(required, skill)

    def test_evals_cover_vllm_benchmark_validation(self):
        evals = json.loads(
            (ROOT / "audit-prompt-caching" / "evals" / "evals.json").read_text()
        )
        trigger_eval = json.loads(
            (ROOT / "audit-prompt-caching" / "evals" / "trigger_eval.json").read_text()
        )
        combined = "\n".join(
            item["prompt"] + "\n" + item["expected_output"] for item in evals["evals"]
        )
        trigger_queries = "\n".join(item["query"] for item in trigger_eval)

        for required in [
            "benchmark vLLM APC",
            "vllm bench serve",
            "prefix_repetition",
            "vllm:prefix_cache_hits",
            "vllm:prefix_cache_queries",
            "do not claim production ROI",
        ]:
            self.assertIn(required, combined)

        self.assertIn("vllm bench serve", trigger_queries)
        self.assertIn("prefix_repetition", trigger_queries)

    def test_evals_preserve_provider_pressure_scenarios(self):
        evals = json.loads(
            (ROOT / "audit-prompt-caching" / "evals" / "evals.json").read_text()
        )
        combined = "\n".join(
            item["prompt"] + "\n" + item["expected_output"] for item in evals["evals"]
        )

        for required in [
            "datetime.now().isoformat()",
            "dynamic `requestId`",
            "tools_count changes",
            "four replicas",
            "--max-model-len 131072",
            "DashScope Qwen",
            "cache_creation_input_tokens",
            "RAG document-classification",
            "system instructions, then the user question",
            "OpenRouter usage shows `cache_write_tokens`",
            "Amazon Bedrock Converse",
            "top-level `cache_control`",
        ]:
            self.assertIn(required, combined)

    def test_ap7_treats_cache_aware_routing_as_a_measured_candidate(self):
        root = ROOT / "audit-prompt-caching"
        rules = json.loads((root / "references" / "rules.json").read_text())
        rule_map = {rule["id"]: rule for rule in rules["rules"]}
        ap7 = rule_map["AP-7"]

        self.assertNotIn("Lost locality", ap7["summary"])
        ap7_text = " ".join(ap7[field] for field in ("summary", "fix", "avoid", "validation"))
        self.assertIn("candidate", ap7_text.lower())
        self.assertIn("matched-workload comparison", ap7["fix"])
        self.assertIn("hit-only", ap7["avoid"].lower())
        self.assertIn("capacity at SLO", ap7["validation"])
        self.assertIn("rewarm", ap7["validation"].lower())
        self.assertIn("references/mechanics.md", ap7["fix"])
        summary = ap7["summary"].lower()
        self.assertRegex(summary, r"proposed\s+rollout")
        self.assertIn("open", summary)
        self.assertIn("outcome gap", summary)

        predeploy = (root / "references" / "predeploy-checklist.md").read_text().lower()
        self.assertNotIn("round robin without prefix-aware routing", predeploy)
        self.assertIn("cache-aware or cache-blind", predeploy)
        self.assertIn("references/mechanics.md", predeploy)
        scope = predeploy.split("## blockers", 1)[0]
        self.assertNotIn("these blockers apply to a proposed", scope)
        blockers = extract_markdown_section(predeploy, "blockers")
        routing_scope = next(
            line for line in blockers.splitlines()
            if "scope note:" in line
        )
        for required in (
            "routing-policy",
            "continued operation",
            "unrelated release",
            "emergency rollback",
            "scale-out",
            "candidate",
            "prefix stability",
            "provider correctness",
            "hash/seed compatibility",
            "isolation",
        ):
            with self.subTest(predeploy_scope_anchor=required):
                self.assertIn(required, routing_scope)
        routing_blocker = next(
            line for line in predeploy.splitlines()
            if "routing-policy or replica/kv-topology change" in line
        )
        self.assertIn("scale-out", routing_blocker)
        self.assertIn("is a blocker when", routing_blocker)
        self.assertIn("unreviewed trust-boundary broadening", routing_blocker)
        self.assertNotIn("and no unreviewed trust-boundary broadening", routing_blocker)
        self.assertIn("other blockers here", routing_scope)
        self.assertIn("still apply", routing_scope)
        self.assertIn("remains a candidate", routing_scope)
        self.assertRegex(
            routing_scope,
            r"continued operation.*unrelated release.*unchanged routing policy.*emergency rollback to a previously running policy",
        )
        self.assertIn("does not block", routing_scope)

        self.assertEqual(
            rule_map["AP-9b"],
            {
                "id": "AP-9b",
                "category": "cache-isolation",
                "default_severity": "medium",
                "summary": "Isolation fragmentation.",
                "search": "cache_salt, per-user keys, tenant routing.",
                "fix": "Use coarsest safe trust boundary.",
                "avoid": "Weakening privacy or ZDR.",
                "validation": "Boundary/loss documented.",
            },
        )

    def test_routing_outcome_gate_is_consistent_across_core_references(self):
        root = ROOT / "audit-prompt-caching"
        mechanics = (root / "references" / "mechanics.md").read_text()
        gate = extract_markdown_section(mechanics, "Routing Outcome Gate")

        self.assertIn("Routing Outcome Gate", mechanics)
        for required in ("matched-workload comparison", "capacity at SLO", "rewarm"):
            self.assertIn(required, mechanics)
            self.assertIn(required, gate)
        for required in (
            "cited policy",
            "not itself an outcome gap",
            "For a candidate under evaluation",
            "pilot/canary only",
        ):
            with self.subTest(gate_anchor=required):
                self.assertIn(required.lower(), gate.lower())
        self.assertRegex(
            gate.lower(),
            r"performance.*capacity.*cost.*outcomes.*met.*no unresolved safety or correctness concern",
        )
        self.assertIn("no unresolved safety or correctness concern", gate.lower())
        self.assertNotIn("no separate safety or correctness review is pending", gate.lower())
        self.assertIn("may be no-change", gate.lower())
        self.assertRegex(
            gate.lower(),
            r"for unchanged continued operation or an unrelated release.*may be no-change",
        )
        self.assertRegex(
            gate.lower(),
            r"emergency rollback to a previously running policy.*not a candidate|emergency rollback to a previously running policy.*may proceed",
        )
        self.assertRegex(
            gate.lower(),
            r"for a candidate under evaluation, missing evidence is pilot/canary only",
        )
        self.assertLess(gate.index("Before applying this gate"), gate.index("Require:"))
        self.assertRegex(
            gate.lower(),
            r"routing-policy or replica/kv-topology change.*including scale-out.*candidate",
        )
        self.assertRegex(
            gate.lower(),
            r"unchanged.*continued operation.*unrelated release",
        )
        self.assertIn("restart, scale, and failover", gate.lower())
        for required in (
            "Use this reference when the symptom is latency",
            "### High Hit Rate, Low Savings",
            "### TTFT Improved, Total Latency Did Not",
            "### Total Prompt Tokens Look High",
            "### Self-Hosted Hit Rate Looks Good, Throughput Still Bad",
            "For cost audits, collect raw usage records",
        ):
            self.assertIn(required, mechanics)

        consumers = [
            root / "SKILL.md",
            root / "references" / "predeploy-checklist.md",
            root / "references" / "observability.md",
            root / "references" / "report-template.md",
            root / "references" / "vllm.md",
            root / "references" / "sglang.md",
        ]
        for path in consumers:
            text = path.read_text()
            with self.subTest(path=path):
                self.assertIn("Routing Outcome Gate", text)
                self.assertIn("references/mechanics.md", text)
                self.assertNotIn("use prefix-aware routing", text.lower())

        for path in (root / "references" / "vllm.md", root / "references" / "sglang.md"):
            with self.subTest(engine=path.name):
                engine_text = path.read_text().lower()
                self.assertNotIn("is cache-blind; use", engine_text)

        skill = (root / "SKILL.md").read_text().lower()
        self.assertIn("routing_locality: pass", skill)
        self.assertIn("locality only", skill)
        self.assertIn("rollout approval", skill)
        for required in (
            "tokenizer/chat-template drift",
            "max_model_len",
            "kv pressure/eviction",
            "gateway/service routing",
        ):
            self.assertIn(required, skill)

        observability = (root / "references" / "observability.md").read_text()
        for required in (
            "p50",
            "p95",
            "p99",
            "TTFT",
            "end-to-end latency",
            "throughput",
            "capacity at SLO",
            "queue",
            "per-replica",
            "KV",
            "error",
            "retry",
            "rewarm",
            "recovery time",
        ):
            self.assertIn(required.lower(), observability.lower(), required)

        report = (root / "references" / "report-template.md").read_text().lower()
        self.assertIn("routing_locality: pass", report)
        self.assertIn("locality only", report)
        self.assertIn("cannot by itself", report)
        self.assertIn("approve a routing-policy rollout", report)

    def test_routing_change_contract_is_always_loaded_and_policy_neutral(self):
        # These structural checks pin loading, ordering, and fixture safety only;
        # fresh-context behavioral evaluation remains the proof of agent behavior.
        skill = (ROOT / "audit-prompt-caching" / "SKILL.md").read_text()
        skill_contract = (
            "Evidence requirements gate proposed changes",
            "stated SLOs, targets, and budgets",
            "Change needed: no",
            "not a finding, warning, or precondition",
            "Separate reachable contract violations, proven locally",
            "performance or savings claims requiring measured outcomes",
            "policy, checklist, standard, or ticket",
            "intent claim, not measurement",
            "Do not manufacture a canary, pilot, shadow, or measurement campaign",
        )
        for required in skill_contract:
            with self.subTest(always_loaded_anchor=required):
                self.assertIn(required, skill)

        section = extract_markdown_section(skill, "Agent-First Output Contracts")
        contract_lower = section.lower()
        for required in (
            "performance",
            "capacity",
            "cost",
            "isolation",
            "privacy",
            "zdr",
            "residency",
            "provider correctness",
            "do not waive",
            "change needed: unknown until",
            "outcome targets",
            "escalate",
            "authority",
            "rationale",
        ):
            with self.subTest(safety_or_unknown_anchor=required):
                self.assertIn(required, contract_lower)
        self.assertRegex(
            contract_lower,
            r"healthy outcomes do not waive.*isolation.*privacy/zdr.*residency.*provider correctness",
        )
        self.assertRegex(
            contract_lower,
            r"when a no-change answer rests on claimed.*outcome health.*outcome targets or evidence are absent.*change needed: unknown until.*not no",
        )
        self.assertRegex(
            contract_lower,
            r"this does not override.*applicability gate.*not worth caching",
        )
        self.assertRegex(
            contract_lower,
            r"routing or replica/kv-topology change.*references/mechanics\.md",
        )

        self.assertIn("Evidence requirements gate proposed changes", section)
        self.assertLess(
            skill.index("Evidence requirements gate proposed changes"),
            skill.index("## Evidence-Bearing Findings"),
        )

        package = ROOT / "audit-prompt-caching"
        package_text = "\n".join(
            path.read_text()
            for path in package.rglob("*")
            if path.is_file() and path.suffix in {".md", ".json"}
        ).lower()
        self.assertNotIn("round robin without prefix-aware routing", package_text)

        fixture = json.loads((FIXTURES / "vllm" / "apc_deployment.json").read_text())
        self.assertIn("outcome", fixture["expected_issue"].lower())
        self.assertNotIn("fragment", fixture["expected_issue"].lower())

    def test_routing_verification_does_not_accept_mechanism_only(self):
        skill = self.skill_text()
        verification = extract_markdown_section(skill, "Verification").lower()

        self.assertIn("until the matching scoped check holds", verification)
        self.assertRegex(
            verification,
            r"routing.*full.*routing outcome gate|routing.*routing outcome gate.*not.*prefix-hit",
        )
        self.assertIn("self-hosted non-routing fixes", verification)
        self.assertIn("prefix-hit/kv-pressure", verification)

    def test_evals_cover_routing_harmful_hit_and_evidence_gap(self):
        evals = json.loads(
            (ROOT / "audit-prompt-caching" / "evals" / "evals.json").read_text()
        )
        by_id = {item["id"]: item for item in evals["evals"]}

        evidence_gap = by_id[10]
        evidence_gap_text = (
            evidence_gap["prompt"] + "\n" + evidence_gap["expected_output"]
        )
        for required in ("four replicas", "30k-token", "--max-model-len 131072"):
            self.assertIn(required, evidence_gap_text)
        self.assertIn("matched-workload comparison", evidence_gap["expected_output"])
        self.assertIn("capacity at SLO", evidence_gap["expected_output"])
        self.assertIn("rewarm", evidence_gap["expected_output"].lower())
        self.assertNotIn("use prefix-aware routing", evidence_gap["expected_output"].lower())

        harmful_hit = by_id[30]
        harmful_hit_text = harmful_hit["prompt"] + "\n" + harmful_hit["expected_output"]
        for required in (
            "prefix hit rate from 4% to 22%",
            "p99 TTFT rises from 4s to 9s",
            "capacity at SLO",
            "Do not approve rollout",
            "mechanism",
            "reject",
            "rewarm",
        ):
            self.assertIn(required.lower(), harmful_hit_text.lower(), required)

        sibling = by_id[31]
        sibling_text = sibling["prompt"] + "\n" + sibling["expected_output"]
        for required in (
            "SGLang",
            "approximate-radix-tree",
            "stated outcomes",
            "internal runbook",
            "Change needed: no",
            "intent claim",
            "outcome condition",
        ):
            self.assertIn(required.lower(), sibling_text.lower(), required)

    def test_trigger_eval_preserves_negative_non_cache_cases(self):
        trigger_eval = json.loads(
            (ROOT / "audit-prompt-caching" / "evals" / "trigger_eval.json").read_text()
        )
        negative_queries = "\n".join(
            item["query"] for item in trigger_eval if not item["should_trigger"]
        )

        for required in [
            "Write a friendly system prompt",
            "generic RAG",
            "Count tokens",
            "JSON schema",
            "none of them are LLM inference replicas",
            "Kubernetes Service for a stateless API",
            "OpenRouter model routing basics",
        ]:
            self.assertIn(required, negative_queries)

    def test_rules_reference_has_actionable_antipattern_details(self):
        data = json.loads(
            (ROOT / "audit-prompt-caching" / "references" / "rules.json").read_text()
        )

        for rule in data["rules"]:
            for key in ("search", "fix", "avoid"):
                self.assertIn(key, rule, rule["id"])
                self.assertIsInstance(rule[key], str, rule["id"])
                self.assertTrue(rule[key].strip(), rule["id"])

    def test_moonshot_reference_and_detection_cover_kimi_cache_semantics(self):
        root = ROOT / "audit-prompt-caching"
        reference = (root / "references" / "moonshot.md").read_text()
        for required in (
            "Last reviewed: 2026-10-05",
            "256 tokens",
            "`usage.cached_tokens`",
            "`cache_read_input_tokens`",
            "reasoning effort",
            "`prompt_cache_key`",
            "/v1/caching",
            "provider: moonshot",
        ):
            self.assertIn(required, reference)
        skill = (root / "SKILL.md").read_text()
        self.assertIn("`references/moonshot.md`", skill)

        module = load_script_module("extract_llm_calls.py")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "kimi.py").write_text(
                "client = OpenAI(base_url='https://api.moonshot.ai/v1')\n"
                "model = 'kimi-k2.6'\n"
            )
            output = module.find_matches(tmp_path)
        self.assertEqual(output["providers"]["moonshot"], 2)
        signals = {
            signal
            for finding in output["findings"]
            for signal in finding["signals"]
        }
        self.assertIn("moonshot_api", signals)
        self.assertIn("kimi_model", signals)

    def test_minimax_reference_and_detection_cover_cache_semantics(self):
        root = ROOT / "audit-prompt-caching"
        reference = (root / "references" / "minimax.md").read_text()
        for required in (
            "Last reviewed: 2026-09-12.",
            "512 input tokens",
            "most recent 4 markers",
            "`cache_control`",
            "provider: minimax",
            "5-minute lifetime",
        ):
            self.assertIn(required, reference)
        self.assertIn("`references/minimax.md`", (root / "SKILL.md").read_text())

        module = load_script_module("extract_llm_calls.py")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "client.py").write_text("client = Anthropic(base_url='https://api.minimax.io/anthropic')\nmodel = 'MiniMax-M3'\n")
            output = module.find_matches(tmp_path)
        self.assertGreaterEqual(output["providers"]["minimax"], 1)
        signals = {
            signal
            for finding in output["findings"]
            for signal in finding["signals"]
        }
        self.assertIn("minimax_api", signals)
        self.assertIn("minimax_model", signals)

    def test_xai_reference_and_detection_cover_cache_semantics(self):
        root = ROOT / "audit-prompt-caching"
        reference = (root / "references" / "xai.md").read_text()
        for required in (
            "Last reviewed: 2026-09-12.",
            "`x-grok-conv-id`",
            "`usage.cached_prompt_text_tokens`",
            "`reasoning_content`",
            "including cached tokens",
            "provider: xai",
        ):
            self.assertIn(required, reference)
        self.assertIn("`references/xai.md`", (root / "SKILL.md").read_text())

        module = load_script_module("extract_llm_calls.py")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "client.py").write_text("client = OpenAI(base_url='https://api.x.ai/v1', default_headers={'x-grok-conv-id': conv})\nmodel = 'grok-4.6'\n")
            output = module.find_matches(tmp_path)
        self.assertGreaterEqual(output["providers"]["xai"], 1)
        signals = {
            signal
            for finding in output["findings"]
            for signal in finding["signals"]
        }
        self.assertIn("xai_api", signals)
        self.assertIn("x-grok-conv-id", signals)
        self.assertIn("grok_model", signals)

    def test_mistral_reference_and_detection_cover_cache_semantics(self):
        root = ROOT / "audit-prompt-caching"
        reference = (root / "references" / "mistral.md").read_text()
        for required in (
            "Last reviewed: 2026-09-12.",
            "`prompt_cache_key`",
            "64 tokens",
            "multiple of 64",
            "10% of the input price",
            "provider: mistral",
        ):
            self.assertIn(required, reference)
        self.assertIn("`references/mistral.md`", (root / "SKILL.md").read_text())

        module = load_script_module("extract_llm_calls.py")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "client.py").write_text("from mistralai import Mistral\nclient = Mistral(server_url='https://api.mistral.ai')\nmodel = 'mistral-large-latest'\n")
            output = module.find_matches(tmp_path)
        self.assertGreaterEqual(output["providers"]["mistral"], 1)
        signals = {
            signal
            for finding in output["findings"]
            for signal in finding["signals"]
        }
        self.assertIn("mistralai", signals)
        self.assertIn("mistral_api", signals)
        self.assertIn("mistral_model", signals)

    def test_tencent_reference_and_detection_cover_cache_semantics(self):
        root = ROOT / "audit-prompt-caching"
        reference = (root / "references" / "tencent.md").read_text()
        for required in (
            "Last reviewed: 2026-09-12.",
            "`cached_token`",
            "`prompt_tokens_details.cached_tokens`",
            "provider: tencent",
            "best-effort",
        ):
            self.assertIn(required, reference)
        self.assertIn("`references/tencent.md`", (root / "SKILL.md").read_text())

        module = load_script_module("extract_llm_calls.py")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "client.py").write_text("client = OpenAI(base_url='https://tokenhub-intl.tencentcloudmaas.com/v1')\nmodel = 'hy4-preview'\n")
            output = module.find_matches(tmp_path)
        self.assertGreaterEqual(output["providers"]["tencent"], 1)
        signals = {
            signal
            for finding in output["findings"]
            for signal in finding["signals"]
        }
        self.assertIn("tokenhub_api", signals)
        self.assertIn("hunyuan_model", signals)

    def test_xiaomi_reference_and_detection_cover_cache_semantics(self):
        root = ROOT / "audit-prompt-caching"
        reference = (root / "references" / "xiaomi.md").read_text()
        for required in (
            "Last reviewed: 2026-09-12.",
            "automatic",
            "limited-time free",
            "4096-token",
            "provider: xiaomi",
            "`cached_tokens` granularity",
        ):
            self.assertIn(required, reference)
        self.assertIn("`references/xiaomi.md`", (root / "SKILL.md").read_text())

        module = load_script_module("extract_llm_calls.py")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "client.py").write_text("client = OpenAI(base_url='https://api.xiaomimimo.com/v1')\nmodel = 'mimo-v2.5-pro'\n")
            output = module.find_matches(tmp_path)
        self.assertGreaterEqual(output["providers"]["xiaomi"], 1)
        signals = {
            signal
            for finding in output["findings"]
            for signal in finding["signals"]
        }
        self.assertIn("mimo_api", signals)
        self.assertIn("mimo_model", signals)

    def test_extract_llm_calls_vendor_patterns_skip_common_false_positives(self):
        module = load_script_module("extract_llm_calls.py")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "search.py").write_text(
                "def minimax(node, depth):\n    return depth\n"
                "version = 'hy3'\n"
                "flag = 'hy4'\n"
            )
            output = module.find_matches(tmp_path)
        self.assertNotIn("minimax", output["providers"])
        self.assertNotIn("tencent", output["providers"])

    def test_anthropic_reference_covers_current_prompt_cache_semantics(self):
        reference = (
            ROOT / "audit-prompt-caching" / "references" / "anthropic.md"
        ).read_text()

        for required in [
            "Automatic caching",
            "top-level",
            "Explicit cache breakpoints",
            "20-block lookback",
            "dynamic suffix",
            'ttl": "1h"',
            "longer TTL",
            "thinking blocks",
            "workspace-level isolation",
            "claude-opus-5-5",
            "0.05x",
            "512-token",
        ]:
            self.assertIn(required, reference)

    def test_openai_reference_covers_current_prompt_cache_semantics(self):
        reference = (
            ROOT / "audit-prompt-caching" / "references" / "openai.md"
        ).read_text()

        for required in [
            "prefix hash",
            "prompt_cache_key",
            "15 requests per minute",
            "prompt_cache_retention",
            "in_memory",
            '"24h"',
            "gpt-5.5",
            "Zero Data Retention",
            "Regional Inference",
            "TPM rate limits",
            "GPU-local storage",
            "GPT-5.6",
            "prompt_cache_options",
            "prompt_cache_breakpoint",
            '"mode": "explicit"',
            "cache_write_tokens",
            "30m",
            "four",
            "breakdowns of the reported input total",
            "minimum reuse lifetime",
            "not a Regional processing guarantee",
            "gpt-6-sol",
            "optional on GPT-5.6+",
            "Implicit mode can reuse earlier message boundaries",
        ]:
            self.assertIn(required, reference)
        self.assertNotIn("prompt_cache_key` is required", reference)

    def test_openai_reference_scopes_breakpoint_ttl_override(self):
        # Guide plus openai-node v7.45.1 / openai-python v3.41.0 (2026-10-29):
        # request ttl is the default; a Responses marker ttl may override it.
        # Responses/Chat create references (2026-12-13): request ttl scope by
        # surface and the optional Responses per-TTL write split.
        reference = " ".join(
            (ROOT / "audit-prompt-caching" / "references" / "openai.md").read_text().split()
        )
        for stale in ("the only currently documented TTL", "is the only documented TTL",
                      "as the only TTL", "guide-only"):
            self.assertNotIn(stale, reference)
        for required in (
            'defaults to `mode: "implicit"` and `ttl: "30m"`. `explicit` mode needs markers.',
            'Responses create accepts `ttl: "12h"`. Chat request TTL is `"30m"` only.',
            "inherits TTL. Responses permits overrides. Chat marker TTL is unconfirmed.",
            "Optional `usage.input_tokens_details.cache_write_tokens_details` splits "
            "`cache_write_tokens` into `ttl_30m_tokens` and higher-rate `ttl_12h_tokens`",
        ):
            self.assertIn(required, reference)
        # No new pricing multiplier for 12h writes.
        self.assertNotRegex(reference, r"2\.5\s*[x×]")

    def test_openai_reference_gpt61_sol_prices_keep_model_specific_ratios(self):
        # Changelog, pricing, and model pages (verified 2026-09-30): Standard
        # $2/$0.10/$2.50/$10 per MTok through 272K input tokens and
        # $4/$0.20/$5/$15 for the entire request above it. Reads are 0.05x
        # ordinary input, unlike the usual GPT-5.6+ 0.10x; writes are 1.25x.
        reference = (
            ROOT / "audit-prompt-caching" / "references" / "openai.md"
        ).read_text()
        section = " ".join(
            extract_markdown_section(reference, "GPT-6.1 Sol Snapshot").split()
        )

        tiers = re.findall(
            r"\$(\d+(?:\.\d+)?)/\$(\d+(?:\.\d+)?)/\$(\d+(?:\.\d+)?)/\$(\d+(?:\.\d+)?)",
            section,
        )
        self.assertEqual(
            tiers, [("2", "0.10", "2.50", "10"), ("4", "0.20", "5", "15")]
        )
        for ordinary, read, write, _output in tiers:
            self.assertAlmostEqual(float(read) / float(ordinary), 0.05)
            self.assertAlmostEqual(float(write) / float(ordinary), 1.25)
        for required in (
            "`gpt-6.1-sol`",
            "Standard",
            "272K",
            "entire request",
            "0.05x",
            "1,024 visible tokens",
            "exact eligible boundary",
            "prewarm",
            "configuration_update",
            "GPT-6 family",
            "standard single-agent",
            "`layout_linter.py` cannot establish single-agent mode",
            "optional",
            "breakdowns of the reported input total",
        ):
            self.assertIn(required, section)
        self.assertNotIn("openai.gpt-6.1-sol", reference)

    def test_economics_gpt61_sol_break_even_matches_formula(self):
        # Break-even read fraction R > (w-1)/(w-r) for equivalent tokens written
        # or read. OpenAI GPT-5.6+ writes are 1.25x; gpt-6.1-sol reads are
        # 0.05x (5/24) while most GPT-5.6+ models read at 0.10x (5/23).
        economics = (
            ROOT / "audit-prompt-caching" / "references" / "economics.md"
        ).read_text()
        rows = parse_markdown_table(
            economics,
            "| Cache policy | Write multiplier | Read multiplier | "
            "Minimum read fraction to save input cost |",
        )
        parsed = {}
        for row in rows:
            w = Fraction(row["Write multiplier"].rstrip("×"))
            r = Fraction(row["Read multiplier"].rstrip("×"))
            threshold = re.fullmatch(
                r"Above (\d+\.\d)%", row["Minimum read fraction to save input cost"]
            )
            self.assertIsNotNone(threshold, row)
            break_even = (w - 1) / (w - r)
            with self.subTest(policy=row["Cache policy"]):
                self.assertEqual(f"{float(break_even) * 100:.1f}", threshold.group(1))
            parsed[row["Cache policy"]] = (w, r, break_even)

        sol = [value for key, value in parsed.items() if key.startswith("GPT-6.1 Sol OpenAI")]
        usual = [value for key, value in parsed.items() if key.startswith("GPT-5.6+ OpenAI")]
        self.assertEqual(len(sol), 1, parsed)
        self.assertEqual(len(usual), 1, parsed)
        self.assertEqual(sol[0], (Fraction(5, 4), Fraction(1, 20), Fraction(5, 24)))
        self.assertEqual(usual[0], (Fraction(5, 4), Fraction(1, 10), Fraction(5, 23)))
        self.assertTrue(
            any("most" in key for key in parsed if key.startswith("GPT-5.6+ OpenAI")),
            "the 0.10x row must stay qualified as the usual GPT-5.6+ rate",
        )

        # Rounded thresholds hide borderline cases: a 20.8% read fraction is
        # below 6.1 Sol's exact 5/24 (20.8333%) and does not save input cost.
        self.assertLess(Fraction("0.208"), sol[0][2])
        table_end = economics.index("| Claude Opus 5.5, 1h |")
        caveat = economics[table_end:].split("\n\n", 1)[1].split("\n\n", 1)[0]
        self.assertIn("rounded", caveat)
        self.assertIn("borderline", caveat)
        self.assertIn("`(w-1)/(w-r)`", caveat)

        # A 21% read / 79% write token mix, normalized to ordinary input cost:
        # the generic 0.10x row loses money while 6.1 Sol's 0.05x saves.
        reads = Fraction(21, 100)
        def normalized_cost(write, read):
            return reads * read + (1 - reads) * write
        self.assertEqual(normalized_cost(*usual[0][:2]), Fraction("1.0085"))
        self.assertEqual(normalized_cost(*sol[0][:2]), Fraction("0.998"))

    def test_ap15_rule_names_gpt61_sol_configuration_update(self):
        rules = json.loads(
            (ROOT / "audit-prompt-caching" / "references" / "rules.json").read_text()
        )
        ap15 = next(rule for rule in rules["rules"] if rule["id"] == "AP-15")
        linter = load_script_module("layout_linter.py")

        self.assertIn("gpt-6.1-sol", ap15["fix"])
        self.assertNotIn("openai.gpt-6.1-sol", ap15["fix"])
        self.assertIn("standard single-agent", ap15["fix"])
        self.assertIn("pro mode", ap15["avoid"])
        # Only direct pre-GPT-6 IDs are rejected; other routes stay unverified.
        self.assertIn("pre-GPT-6", ap15["avoid"])
        self.assertNotIn("other models", ap15["avoid"])
        self.assertIn("unverified", ap15["fix"])
        self.assertIn("vary effort only under adaptive thinking", ap15["avoid"])
        for model in linter.CONFIGURATION_UPDATE_MODELS:
            self.assertIn(model, ap15["fix"], model)

    def test_vercel_allowed_tools_contract_is_responses_only_and_version_aware(self):
        reference = (
            ROOT / "audit-prompt-caching" / "references" / "vercel-ai-sdk.md"
        ).read_text()
        section = extract_markdown_section(reference, "OpenAI Responses allowedTools")
        normalized = " ".join(section.split())

        self.assertIn("stable full `tools` catalog", normalized)
        self.assertIn("providerOptions.openai.allowedTools", normalized)
        self.assertIn("Responses-only", normalized)
        self.assertIn("mode: `auto`", normalized)
        self.assertIn("mode: `required`", normalized)
        self.assertIn("toolChoice", normalized)
        self.assertIn("model capability", normalized)
        self.assertIn("tool class", normalized)
        self.assertIn("package.json", normalized)
        self.assertIn("lockfile", normalized)
        self.assertIn("allowedTools capability gate", normalized)
        self.assertIn("allowedTools capability and economics gates", normalized)
        self.assertNotIn("applicability and economics gates", normalized)
        self.assertIn("corrected-mapping gate", normalized)

        chronology = re.search(
            r"May 5, 2026.*?29e6ac6.*?base Responses option.*?"
            r"Aug 18, 2026.*?a062795.*?corrected.*?3\.0\.98.*?4\.0\.43",
            " ".join(section.split()),
        )
        self.assertIsNotNone(
            chronology,
            "base introduction and Aug 18 correction must be distinct chronological evidence",
        )

        rows = parse_markdown_table(
            reference,
            "| `@ai-sdk/openai` line | Availability | Corrected provider-tool mapping |",
        )
        self.assertEqual(len(rows), 4)
        by_line = {row["`@ai-sdk/openai` line"]: row for row in rows}
        self.assertIn("`allowedTools` is absent", by_line["`2.x` / AI SDK v5"]["Availability"])
        self.assertIn("not applicable", by_line["`2.x` / AI SDK v5"]["Corrected provider-tool mapping"])
        self.assertEqual(
            by_line["`3.x` / AI SDK v6"]["Availability"],
            "available from `3.0.62`",
        )
        self.assertEqual(
            by_line["`3.x` / AI SDK v6"]["Corrected provider-tool mapping"],
            "corrected at `>=3.0.98`",
        )
        self.assertEqual(
            by_line["`4.x`"]["Corrected provider-tool mapping"],
            "corrected at `>=4.0.43`",
        )
        self.assertIn("unknown line", by_line)
        self.assertIn("do not transfer floors", by_line["unknown line"]["Corrected provider-tool mapping"])
        self.assertRegex(
            normalized,
            r"For Azure.*references/azure-openai\.md.*endpoint.*deployment/model.*api-version.*Responses tool_choice schema.*final wire",
        )
        self.assertIn("Vercel SDK's name-resolution", normalized)
        self.assertIn("warnings, drop, or error semantics", normalized)
        self.assertNotIn("Do not transfer this behavior to direct OpenAI Responses", normalized)

    def test_vercel_allowed_tools_contract_covers_wire_mapping_and_failure_modes(self):
        reference = (
            ROOT / "audit-prompt-caching" / "references" / "vercel-ai-sdk.md"
        ).read_text()
        section = extract_markdown_section(reference, "OpenAI Responses allowedTools")
        rows = parse_markdown_table(
            section,
            "| Tool class | Entry in `allowed_tools.tools` |",
        )
        self.assertEqual(
            rows,
            [
                {
                    "Tool class": "function",
                    "Entry in `allowed_tools.tools`": "`{type: \"function\", name}`",
                },
                {
                    "Tool class": "custom",
                    "Entry in `allowed_tools.tools`": "`{type: \"custom\", name}`",
                },
                {
                    "Tool class": "MCP",
                    "Entry in `allowed_tools.tools`": "`{type: \"mcp\", server_label}`",
                },
                {
                    "Tool class": "supported built-in/provider-defined tool",
                    "Entry in `allowed_tools.tools`": "`{type}`",
                },
            ],
        )

        normalized = " ".join(section.split())
        for required in [
            "`tool_search`",
            "`deferLoading`",
            "namespaced tools",
            "ambiguous",
            "declared tool name has priority",
            "server-level",
            "empty allow-list",
            "fails with an error",
        ]:
            self.assertIn(required, normalized, required)

    def test_dynamic_tool_references_use_wrapper_aware_economics_gate(self):
        agent_tools = (
            ROOT / "audit-prompt-caching" / "references" / "agent-tools.md"
        ).read_text()
        skill = (ROOT / "audit-prompt-caching" / "SKILL.md").read_text()
        rules = json.loads(
            (ROOT / "audit-prompt-caching" / "references" / "rules.json").read_text()
        )

        agent_section = extract_markdown_section(agent_tools, "Dynamic-tool decision rule")
        agent_normalized = " ".join(agent_section.split())
        self.assertRegex(
            agent_normalized,
            r"global Applicability Gate.*allowedTools capability gate.*stable catalog.*allowed-list.*prefix hashes.*provider usage",
        )
        self.assertRegex(
            agent_normalized,
            r"A direct OpenAI Responses.*Vercel.*different API surfaces",
        )
        self.assertRegex(
            agent_normalized,
            r"Chat Completions.*arbitrary OpenAI-compatible wrapper.*do not inherit",
        )
        self.assertIn("activeTools", agent_normalized)
        self.assertIn("cold or low-reuse route", agent_normalized)
        self.assertNotIn("blanket ban on `activeTools`", agent_normalized)

        playbooks = extract_markdown_section(skill, "Audit Playbooks")
        dynamic_line = next(
            line for line in playbooks.splitlines() if "Dynamic tools in long agent loops" in line
        )
        self.assertIn("economics", dynamic_line)
        self.assertIn("version/model-verified allow-list", dynamic_line)
        self.assertIn("wire proof", dynamic_line)

        ap4 = next(rule for rule in rules["rules"] if rule["id"] == "AP-4")
        self.assertRegex(
            ap4["fix"],
            r"After the global Applicability Gate and economics check, use a stable full catalog plus an endpoint/version-verified allow-list",
        )
        self.assertIn("Mutating activeTools without prefix/economics measurement", ap4["avoid"])
        self.assertIn("provider cache usage", ap4["validation"])
        self.assertNotIn("ban activeTools", ap4["fix"].lower())

    def test_provider_aggregate_evidence_contract_keeps_dashboard_usage_and_request_scopes_separate(self):
        root = ROOT / "audit-prompt-caching"
        openai = (root / "references" / "openai.md").read_text()
        observability = (root / "references" / "observability.md").read_text()
        report = (root / "references" / "report-template.md").read_text()
        evals_text = (root / "evals" / "evals.json").read_text()
        for source_text in (openai, observability, report, evals_text):
            self.assertNotIn(
                "unless its denominator is explicitly defined and recorded",
                source_text,
            )
        openai_section = extract_markdown_section(
            openai, "Prompt Caching dashboard and aggregate evidence"
        )
        marker = "The documented OpenAI Organization Usage API is a separate"
        self.assertIn(marker, openai_section)
        dashboard, _, usage = openai_section.partition(marker)
        self.assertIn("provider_dashboard_aggregate", dashboard)
        self.assertRegex(
            " ".join(dashboard.split()),
            r"evidence_definition_status.*unknown.*evidence_denominator_status.*unknown.*evidence_accounting_semantics.*unknown",
        )
        self.assertIn("provider_usage_api_aggregate", usage)
        usage_normalized = " ".join(usage.split())
        self.assertIn("evidence_definition_status=provider_documented", usage_normalized)
        self.assertIn("evidence_denominator_status=unknown", usage_normalized)
        self.assertIn("evidence_accounting_semantics=provider_defined", usage_normalized)
        self.assertRegex(
            usage_normalized,
            r"input_tokens.*inclusive.*input_uncached_tokens.*uncached input.*excluding cache-write.*neither cache reads nor writes",
        )
        self.assertIn("OpenAI Organization Usage API", usage_normalized)
        self.assertIn("OpenAI prompt-caching guide", usage_normalized)
        self.assertIn("read/write/neither partition", usage_normalized)
        self.assertIn(
            "do not add breakdowns onto inclusive `input_tokens`",
            usage_normalized.lower(),
        )
        self.assertIn("mismatched bucket/group/filter scope", usage_normalized)
        self.assertRegex(
            usage_normalized.lower(),
            r"documented mixed decomposition.*not permission to sum|do not naively sum",
        )
        self.assertRegex(
            usage_normalized.lower(),
            r"optional or missing.*absent/unknown.*never.*zero",
        )
        self.assertNotIn("provider_documented", dashboard)

        observability_section = extract_markdown_section(
            observability, "Provider aggregate evidence boundary"
        )
        contract = re.search(r"```text\n(.*?)\n```", observability_section, re.DOTALL)

        def parse_contract(match, label):
            self.assertIsNotNone(match, label)
            values = {}
            for line in match.group(1).splitlines():
                self.assertRegex(
                    line,
                    r"^[a-z][a-z0-9_]*: .+$",
                    f"malformed {label} line: {line!r}",
                )
                key, value = line.split(":", 1)
                self.assertNotIn(key, values, f"duplicate {label} field: {key}")
                values[key] = value.strip()
            return values

        contract_values = parse_contract(contract, "observability provenance block")
        contract_fields = set(contract_values)
        self.assertEqual(
            contract_fields,
            {
                "evidence_source",
                "provider",
                "time_window",
                "granularity",
                "filters",
                "displayed_metric",
                "displayed_value",
                "evidence_definition_status",
                "evidence_denominator_status",
                "evidence_accounting_semantics",
                "request_correlation",
                "route_correlation",
            },
        )
        observability_normalized = " ".join(observability_section.split())
        self.assertIn("provider_dashboard_aggregate", observability_normalized)
        self.assertIn("provider_usage_api_aggregate", observability_normalized)
        self.assertIn("evidence_definition_status=provider_documented", observability_normalized)
        self.assertIn("evidence_denominator_status=unknown", observability_normalized)
        self.assertIn("evidence_accounting_semantics=provider_defined", observability_normalized)
        self.assertIn("optional or missing fields remain absent/unknown", observability_normalized.lower())
        self.assertIn("never zero", observability_normalized)

        report_section = extract_markdown_section(report, "Evidence Needed Next")
        report_normalized = " ".join(report_section.split())
        report_contract = re.search(r"```text\n(.*?)\n```", report_section, re.DOTALL)
        report_values = parse_contract(report_contract, "report provenance block")
        self.assertEqual(
            report_values,
            contract_values,
            "report-template provenance block must mirror observability schema and enums",
        )
        self.assertIn("Dashboard aggregate", report_normalized)
        self.assertIn("Usage API aggregate", report_normalized)
        for key in (
            "evidence_definition_status",
            "evidence_denominator_status",
            "evidence_accounting_semantics",
        ):
            self.assertIn(key, report_normalized)
        self.assertIn("provider_documented", report_normalized)
        self.assertIn("provider_defined", report_normalized)
        self.assertIn("OpenAI Organization Usage API", report_normalized)
        self.assertIn("OpenAI prompt-caching guide", report_normalized)
        self.assertIn(
            "input_uncached_tokens` is uncached input excluding cache-write tokens",
            report_normalized,
        )
        self.assertIn("read/write/neither partition", report_normalized)
        self.assertIn(
            "optional/missing fields: absent/unknown, never zero",
            report_normalized.lower(),
        )
        self.assertIn("Dashboard statuses remain unknown", report_normalized)

    def test_additive_provider_aggregate_rule_preserves_documented_denominators(self):
        root = ROOT / "audit-prompt-caching"
        observability = (root / "references" / "observability.md").read_text()
        report = (root / "references" / "report-template.md").read_text()
        for reference in (observability, report):
            normalized = " ".join(reference.split())
            self.assertRegex(
                normalized,
                r"additive provider.*full total/denominator.*"
                r"evidence_accounting_semantics=additive.*"
                r"evidence_denominator_status=provider_documented",
            )
            self.assertIn("mismatched bucket/group/filter scopes", normalized)
            self.assertIn("keep the denominator unknown", normalized)
            self.assertIn("Do not apply this additive rule to OpenAI", normalized)

    def test_usage_api_accounting_contract_is_not_reused_for_dashboard_ratios(self):
        openai = (
            ROOT / "audit-prompt-caching" / "references" / "openai.md"
        ).read_text()
        section = extract_markdown_section(
            openai, "Prompt Caching dashboard and aggregate evidence"
        )
        marker = "The documented OpenAI Organization Usage API is a separate"
        self.assertIn(marker, section)
        dashboard, _, usage = section.partition(marker)
        dashboard_normalized = " ".join(dashboard.split())
        usage_normalized = " ".join(usage.split())
        self.assertIn("Dashboard UI", dashboard_normalized)
        self.assertIn("not causal proof", dashboard_normalized)
        self.assertIn("input_tokens` is inclusive", usage_normalized)
        self.assertIn(
            "input_uncached_tokens` is uncached input excluding cache-write tokens",
            usage_normalized,
        )
        self.assertIn("neither cache reads nor writes", usage_normalized)
        self.assertIn("read/write/neither partition", usage_normalized)
        self.assertIn("No same formula is assumed", usage_normalized)
        self.assertIn("denominator is not inferred", usage_normalized)
        self.assertIn("evidence_denominator_status=unknown", usage_normalized)
        self.assertIn("unless the provider documents the denominator", usage_normalized)
        self.assertIn("auditor-defined ratio", usage_normalized)
        self.assertNotIn("input_tokens` is inclusive", dashboard_normalized)

    def test_dynamic_evals_cover_version_wire_contrast_and_aggregate_evidence(self):
        evals = json.loads(
            (ROOT / "audit-prompt-caching" / "evals" / "evals.json").read_text()
        )
        by_id = {item["id"]: item for item in evals["evals"]}
        required_ids = {25, 26, 27, 28, 29}
        for eval_id in sorted(required_ids):
            self.assertIn(eval_id, by_id, f"missing eval id {eval_id}")

        vercel = by_id[25]
        self.assertIn("activeTools", vercel["prompt"])
        self.assertIn("providerOptions.openai.allowedTools", vercel["prompt"])
        self.assertNotIn("server_label", vercel["prompt"])
        for tool_class in ("function", "custom", "MCP", "web-search"):
            self.assertIn(tool_class, vercel["prompt"])
        self.assertNotIn("{type:", vercel["prompt"])
        self.assertRegex(vercel["expected_output"], r"stable full tools catalog.*Responses")
        self.assertIn("mode: auto", vercel["expected_output"])
        self.assertIn("mode: required", vercel["expected_output"])
        self.assertIn("tool_choice wire mapping", vercel["expected_output"])
        self.assertIn("allowedTools capability", vercel["expected_output"])
        self.assertNotIn("tool applicability", vercel["expected_output"])
        for wire_anchor in (
            '{type: "function", name}',
            '{type: "custom", name}',
            '{type: "mcp", server_label}',
            '{type: "web_search"}',
        ):
            self.assertIn(wire_anchor, vercel["expected_output"])
        for unsupported in ("tool_search", "deferLoading", "namespaced tools"):
            self.assertIn(unsupported, vercel["expected_output"])
        self.assertIn("empty allow-list", vercel["expected_output"])
        self.assertIn("fails with an error", vercel["expected_output"])

        version = by_id[26]
        self.assertIn("@ai-sdk/openai ^3.0.70", version["prompt"])
        self.assertIn("openai.responses()", version["prompt"])
        self.assertIn("openai.tools.webSearch()", version["prompt"])
        self.assertIn("Which version evidence and version floors decide", version["prompt"])
        for leaked_floor in ("2.x unavailable", "3.0.62", "3.0.98", "4.0.43"):
            self.assertNotIn(leaked_floor, version["prompt"])
        self.assertRegex(
            version["expected_output"],
            r"2\.x unavailable.*3\.x.*3\.0\.62.*3\.0\.98.*4\.0\.43",
        )

        dashboard = by_id[27]["expected_output"]
        self.assertRegex(
            dashboard,
            r"provider_dashboard_aggregate.*Dashboard aggregate.*evidence_definition_status.*unknown.*evidence_denominator_status.*unknown.*evidence_accounting_semantics.*unknown",
        )
        self.assertNotIn("provider_documented", dashboard)
        self.assertIn("request-level usage", dashboard)
        self.assertIn("route correlation", dashboard)

        usage = by_id[28]["expected_output"]
        self.assertRegex(
            usage,
            r"provider_usage_api_aggregate.*Usage API aggregate.*evidence_definition_status.*provider_documented.*evidence_denominator_status.*unknown.*input_tokens.*inclusive.*input_uncached_tokens.*uncached input.*excluding cache-write.*neither cache reads nor writes",
        )
        self.assertIn("Dashboard UI", usage)
        self.assertIn("filters", usage)
        self.assertIn("not permission to sum", usage)
        self.assertIn("read/write/neither partition", usage)
        self.assertIn("auditor-defined ratio", usage)
        self.assertIn("OpenAI Organization Usage API", usage)

        contrast = by_id[29]["expected_output"]
        self.assertRegex(
            contrast,
            r"Azure.*references/azure-openai\.md.*endpoint.*deployment/model.*api-version",
        )
        self.assertIn("Responses tool_choice schema", contrast)
        self.assertIn("final wire", contrast)
        self.assertIn("without claiming universal support", contrast)

    def test_dynamic_trigger_eval_adds_positive_tool_and_dashboard_pressure(self):
        trigger_eval = json.loads(
            (ROOT / "audit-prompt-caching" / "evals" / "trigger_eval.json").read_text()
        )
        positives = [item["query"] for item in trigger_eval if item["should_trigger"]]
        self.assertTrue(any("activeTools" in query and "allowedTools" in query for query in positives))
        self.assertTrue(any("Prompt Caching dashboard" in query for query in positives))

    def test_wire_mapping_is_not_duplicated_outside_vercel_reference(self):
        root = ROOT / "audit-prompt-caching"
        vercel = (root / "references" / "vercel-ai-sdk.md").read_text()
        section = extract_markdown_section(vercel, "OpenAI Responses allowedTools")
        table_header = "| Tool class | Entry in `allowed_tools.tools` |"
        self.assertEqual(section.count(table_header), 1)
        self.assertEqual(vercel.count(table_header), 1)
        self.assertEqual(
            parse_markdown_table(section, table_header)[0]["Tool class"],
            "function",
        )
        for path in root.rglob("*"):
            if path == root / "references" / "vercel-ai-sdk.md":
                continue
            if path.suffix not in {".md", ".json"}:
                continue
            self.assertNotIn(table_header, path.read_text(), str(path.relative_to(root)))

    def test_azure_responses_capability_gate_has_destination_content(self):
        azure = (
            ROOT / "audit-prompt-caching" / "references" / "azure-openai.md"
        ).read_text()
        self.assertIn("Last reviewed: 2026-09-12.", azure)
        section = extract_markdown_section(azure, "Responses endpoint capability gate")
        normalized = " ".join(section.split())
        self.assertIn("Section reviewed: 2026-08-23.", normalized)
        for required in (
            "Responses endpoint",
            "endpoint",
            "deployment/model",
            "api-version",
            "Responses `tool_choice` schema",
            "final request wire",
            "no universal Azure support claim",
        ):
            self.assertIn(required, normalized)


    def skill_text(self):
        return (ROOT / "audit-prompt-caching" / "SKILL.md").read_text()

    def skill_frontmatter_description(self):
        frontmatter = self.skill_text().split("---", 2)[1]
        self.assertIn("description:", frontmatter)
        description_line = next(
            line for line in frontmatter.splitlines() if line.startswith("description:")
        )
        self.assertRegex(description_line, r'^description:\s+".*"$')
        return json.loads(description_line.split("description:", 1)[1].strip())

    def test_skill_description_is_shorter_but_keeps_trigger_boundaries(self):
        description = self.skill_frontmatter_description()

        self.assertEqual(
            PLUGIN_EVAL_TRIGGER_TOKEN_BUDGET,
            147,
            "the trigger ceiling must stay at the smallest measured parsed-description value",
        )
        self.assertEqual(
            BASELINE_DESCRIPTION_CHARS,
            679,
            "the historical description baseline must remain a fixed contract",
        )

        self.assertLessEqual(
            estimated_plugin_eval_tokens(description),
            PLUGIN_EVAL_TRIGGER_TOKEN_BUDGET,
            "frontmatter description exceeds the plugin-eval moderate trigger ceiling",
        )
        self.assertLess(
            len(description),
            BASELINE_DESCRIPTION_CHARS,
            "frontmatter description exceeds the historical character baseline",
        )

        for required in [
            "Use whenever the user mentions",
            "cached_tokens=0",
            "total_cached_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
            "cache_write_tokens",
            "prompt_cache_key",
            "prompt_cache_options",
            "prompt_cache_breakpoint",
            "previous_interaction_id",
            "cache_control",
            "cachePoint",
            "TTFT",
            "KV reuse",
            "LLM cost or speed regressed",
            "repeated long prompts",
            "speeding up agents",
            "LLM request shape",
            "response_format",
            "agent loops",
            "compaction",
            "Not for generic prompt writing",
            "RAG",
            "token counts",
            "non-LLM perf",
        ]:
            self.assertIn(required, description)

    def test_skill_description_keeps_provider_telemetry_anchors(self):
        description = self.skill_frontmatter_description()
        body = self.skill_text().split("---", 2)[2]

        for anchor in [
            "cached_tokens=0",
            "total_cached_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
            "cache_write_tokens",
            "prompt_cache_key",
            "prompt_cache_options",
            "prompt_cache_breakpoint",
            "previous_interaction_id",
        ]:
            with self.subTest(anchor=anchor):
                self.assertIn(
                    anchor,
                    description,
                    f"{anchor} must be a frontmatter trigger anchor, not body-only",
                )

        self.assertNotIn("description:", body)

    def test_skill_preserves_operational_audit_flow_order_and_classification(self):
        skill = self.skill_text()
        required_flow = (
            "Map prompt structure in order: tools, schemas, system/developer instructions, "
            "examples, static documents, retrieved context, history, user data, volatile values; "
            "mark each segment static, semi-static, dynamic, or volatile."
        )
        self.assertIn(required_flow, skill)
        self.assertLess(
            skill.index("Map prompt structure in order:"),
            skill.index("Ask for usage logs"),
        )
        for required in (
            "a reported hit rate is not trusted",
            "cache salts",
            "tokenizer/chat-template drift",
            "KV pressure",
            "OpenAI-compatible wrapper ambiguity",
        ):
            self.assertIn(required, skill)

    def test_skill_stays_within_invoked_token_baseline(self):
        self.assertEqual(
            PLUGIN_EVAL_SKILL_TOKEN_BASELINE,
            5526,
            "the whole-skill baseline must equal the measured content ceiling",
        )
        self.assertLessEqual(
            estimated_plugin_eval_tokens(self.skill_text()),
            PLUGIN_EVAL_SKILL_TOKEN_BASELINE,
            "SKILL.md grew above the plugin-eval invoked-token baseline",
        )

    def test_deferred_references_stay_within_review_round_ceiling(self):
        deferred_chars = sum(
            len(path.read_text())
            for path in (ROOT / "audit-prompt-caching").rglob("*")
            if path.is_file()
            and path.name != "SKILL.md"
            and "__pycache__" not in path.parts
            and not any(
                part.startswith(".")
                for part in path.relative_to(ROOT / "audit-prompt-caching").parts
            )
        )
        self.assertLessEqual(
            math.ceil(deferred_chars / 4),
            PLUGIN_EVAL_DEFERRED_TOKEN_CEILING,
            "deferred references grew above the measured review-round ceiling",
        )

    def test_package_backticked_references_resolve(self):
        package = ROOT / "audit-prompt-caching"
        path_pattern = re.compile(r"`((?:references|scripts|evals)/[^`\s]+)`")
        bare_json_path_pattern = re.compile(
            r"(?<![`A-Za-z0-9_])((?:references|scripts|evals)/[\w.-]+(?:/[\w.-]+)*\.(?:md|py|json))"
        )

        for source in package.rglob("*"):
            if not source.is_file() or source.suffix not in {".md", ".json"}:
                continue
            for target in path_pattern.findall(source.read_text()):
                with self.subTest(source=source, target=target):
                    self.assertTrue(
                        (package / target).is_file(),
                        f"{source}: missing package reference {target}",
                    )

        for source in package.rglob("*.json"):
            for target in bare_json_path_pattern.findall(source.read_text()):
                with self.subTest(source=source, target=target):
                    self.assertTrue(
                        (package / target).is_file(),
                        f"{source}: missing bare JSON package reference {target}",
                    )

    def test_evals_json_stays_pretty_printed(self):
        path = ROOT / "audit-prompt-caching" / "evals" / "evals.json"
        text = path.read_text()
        expected = json.dumps(json.loads(text), indent=2, ensure_ascii=False) + "\n"
        self.assertEqual(text, expected)

    def test_skill_defines_explicit_cache_plane_gate(self):
        skill = self.skill_text()

        for required in [
            "Cache Plane Gate",
            "gateway_response",
            "provider_prompt",
            "engine_kv",
            "external_kv",
            "semantic_response",
            "several planes at once",
            "Do not infer a plane from provider or model names",
        ]:
            self.assertIn(required, skill)

    def test_skill_defines_usage_evidence_contract(self):
        skill = self.skill_text()

        for required in [
            "Usage Evidence Contract",
            "schema_version",
            "source_fields",
            "accounting_semantics",
            "denominator_status",
            "`warnings`",
            "decision-grade",
            "valid",
            "ambiguous",
            "invalid",
            "Do not build a second normalizer",
        ]:
            self.assertIn(required, skill)

    def test_skill_defines_no_score_clinic_summary(self):
        skill = self.skill_text()

        for required in [
            "Cache Clinic Summary",
            "applicability",
            "evidence_quality",
            "prefix_stability",
            "usage_accounting",
            "routing_locality",
            "economics",
            "isolation",
            "pass/warning/fail/unknown/not_applicable",
            "Leave every unproven dimension `unknown`",
            "never aggregate them into a score, rank, or grade",
        ]:
            self.assertIn(required, skill)

    def test_skill_bounds_prefix_plan_and_isolation_evidence(self):
        skill = self.skill_text()

        for required in [
            "observed rendered payload",
            "request-construction",
            "universal provider-internal serialization order",
            "Isolation review is passive",
            "separate authorization",
            "out of scope",
        ]:
            self.assertIn(required, skill)

    def test_observability_reference_documents_usage_evidence_contract(self):
        reference = (
            ROOT / "audit-prompt-caching" / "references" / "observability.md"
        ).read_text()

        for required in [
            "Usage Evidence Contract",
            "schema_version",
            "source_fields",
            "accounting_semantics",
            "denominator_status",
            "usage.prompt_tokens_details.cached_tokens",
            "human-readable dot paths",
            "not machine-resolvable JSONPath",
            "dynamic map keys",
            "Paths never contain leaf values or raw envelopes",
            "Backward Compatibility",
            "additive",
            "strict JSON consumers must allow new event, summary, and report fields",
            "aggregate and report schema versioning remains deferred",
        ]:
            self.assertIn(required, reference)

    def test_report_template_documents_plane_and_clinic_contract(self):
        template = (
            ROOT / "audit-prompt-caching" / "references" / "report-template.md"
        ).read_text()

        for required in [
            "Cache Planes",
            "--cache-plane",
            "repeatable",
            "gateway_response",
            "provider_prompt",
            "engine_kv",
            "external_kv",
            "semantic_response",
            "Cache Clinic Summary",
            "applicability",
            "evidence_quality",
            "prefix_stability",
            "usage_accounting",
            "routing_locality",
            "economics",
            "isolation",
            "pass/warning/fail/unknown/not_applicable",
            "--usage-accounting",
            "--evidence-quality",
            "non-decision-grade",
            "no aggregate score",
        ]:
            self.assertIn(required, template)

    def test_usage_guide_documents_cache_plane_and_clinic_flags(self):
        guide = (ROOT / "docs" / "usage.md").read_text()

        for required in [
            "--cache-plane gateway_response",
            "--cache-plane provider_prompt",
            "--evidence-quality",
            "--usage-accounting",
            "non-decision-grade",
            "no aggregate score",
        ]:
            self.assertIn(required, guide)

    def test_evals_cover_plane_denominator_and_unknown_dimension_pressure(self):
        evals = json.loads(
            (ROOT / "audit-prompt-caching" / "evals" / "evals.json").read_text()
        )
        combined = "\n".join(
            item["prompt"] + "\n" + item["expected_output"] for item in evals["evals"]
        )

        for required in [
            "gateway response-cache hit rate",
            "cached_tokens stays 0",
            "gateway_response",
            "provider_prompt",
            "unknown OpenAI-compatible wrapper",
            "95 percent cache hit rate",
            "denominator_status",
            "ambiguous",
            "no savings claim",
            "no usage logs",
            "cache clinic summary",
            "unknown",
            "no aggregate score",
        ]:
            self.assertIn(required, combined)

if __name__ == "__main__":
    unittest.main()

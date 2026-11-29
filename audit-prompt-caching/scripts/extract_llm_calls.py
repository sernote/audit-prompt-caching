#!/usr/bin/env python3
"""Find provider/cache signals as lexical locators while eliding snippets.

Findings retain a stable path, line, provider, pattern, and signal contract;
snippets are always elided: the ``text`` field is always
``[SOURCE_SNIPPET_ELIDED]`` and the sole supported source-snippet policy is
``elided``. This scanner is a lexical locator only: a
line may match comments, dead code, or overridden configuration, and the
scanner never resolves active/effective values or source precedence. Paths are
emitted verbatim; open the reported path:line and verify the resolved runtime
configuration during Deployment Audit.
"""

import argparse
import json
import os
import re
import stat
import sys
from pathlib import Path


SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    ".venv",
    "venv",
    "dist",
    "build",
}

SOURCE_SUFFIXES = {
    ".cjs",
    ".go",
    ".java",
    ".js",
    ".json",
    ".jsx",
    ".kt",
    ".mjs",
    ".php",
    ".py",
    ".rb",
    ".rs",
    ".service",
    ".sh",
    ".swift",
    ".toml",
    ".ts",
    ".tsx",
    ".yaml",
    ".yml",
}

SOURCE_FILENAMES = {
    "Dockerfile",
    "Containerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
    "compose.yml",
    "compose.yaml",
    "Makefile",
}

PROVIDER_PATTERNS = {
    "openai": [
        r"\bfrom\s+openai\s+import\b",
        r"\bimport\s+openai\b",
        r"\bresponses\.create\s*\(",
        r"\bchat\.completions\.create\s*\(",
        r"\bprompt_cache_key\b",
        r"\bprompt_cache_retention\b",
        r"\bprompt_cache_options\b",
        r"\bprompt_cache_breakpoint\b",
        r"\bconfiguration_update\b",
        r"\badditional_tools\b",
    ],
    "anthropic": [
        r"\banthropic\b",
        r"\bAnthropic\s*\(",
        r"\bmessages\.create\s*\(",
        r"\bcache_control\b",
        r"\boutput_config\b",
        r"\bmid-conversation-output-config-\d{4}-\d{2}-\d{2}\b",
    ],
    "bedrock": [
        r"\bbedrock-runtime\b",
        r"\bbedrock-mantle\b",
        r"\bBedrockRuntime\b",
        r"\bclient\.converse\b",
        r"\binvoke_model\b",
        r"\bcachePoint\b",
        r"\bcacheDetails\b",
        r"\bCacheReadInputTokens\b",
        r"\bCacheWriteInputTokens\b",
    ],
    "openrouter": [
        r"\bopenrouter\b",
        r"\bopenrouter\.ai/api/v1\b",
        r"\bOPENROUTER_API_KEY\b",
        r"\bopenrouter/auto\b",
    ],
    "vllm": [
        r"\bvllm\b",
        r"(^|[^A-Za-z0-9_])--no-enable-prefix-caching($|[^A-Za-z0-9_-])",
        r"(^|[^A-Za-z0-9_])--enable-prefix-caching($|[^A-Za-z0-9_-])",
        r"(^|[^A-Za-z0-9_])--enable-kv-cache-events($|[^A-Za-z0-9_-])",
        r"(^|[^A-Za-z0-9_])--kv-events-config($|[^A-Za-z0-9_-])",
        r"(^|[^A-Za-z0-9_])--prefix-cache-retention-interval($|[^A-Za-z0-9_-])",
        r"\bprefix_cache_retention_interval\b",
        r"\bVLLM_PREFIX_CACHE_RETENTION_INTERVAL\b",
        r"(^|[^A-Za-z0-9_])--prefix-caching-hash-algo($|[^A-Za-z0-9_-])",
        r"\bprefix_caching_hash_algo\b",
        r"\benable_prefix_caching\b",
        r"\benable_kv_cache_events\b",
        r"\bkv_cache_events\b",
        r"\bkv_transfer_config\b",
        r"\bkv_connector\b",
        r"\bLMCacheConnector\b",
        r"\bAsyncLLMEngine\b",
    ],
    "sglang": [
        r"\bsglang\b",
        r"\bRadixAttention\b",
        r"(^|[^A-Za-z0-9_])--disable-radix-cache($|[^A-Za-z0-9_-])",
        r"\bHiCache\b",
        r"\benable_hierarchical_cache\b",
        r"\bhicache_storage_backend\b",
        r"\bdisaggregation_mode\b",
        r"\bpd_disaggregation\b",
    ],
    "gemini": [
        r"\bgoogle\.genai\b",
        r"\bgoogle\.generativeai\b",
        r"\bCachedContent\b",
    ],
    "deepseek": [
        r"\bdeepseek\b",
        r"\bapi\.deepseek\.com\b",
        r"\bprompt_cache_hit_tokens\b",
    ],
    "qwen": [
        r"\bdashscope\b",
        r"\bqwen\b",
        r"\bbailian\b",
    ],
    "moonshot": [
        r"\bmoonshot\b",
        r"\bmoonshotai\b",
        r"\bapi\.moonshot\.(?:ai|cn)\b",
        r"\bplatform\.kimi\.(?:ai|com)\b",
        r"\bkimi-k\d",
        r"\bMOONSHOT_API_KEY\b",
    ],
    "minimax": [
        r"\bminimax/",
        r"\bapi\.minimax\.(?:io|chat)\b",
        r"\bMiniMax-M\d",
        r"\bMINIMAX_API_KEY\b",
    ],
    "xai": [
        r"\bapi\.x\.ai\b",
        r"\bx-grok-conv-id\b",
        r"\bgrok-\d",
        r"\bXAI_API_KEY\b",
        r"\bcached_prompt_text_tokens\b",
    ],
    "mistral": [
        r"\bmistralai\b",
        r"\bapi\.mistral\.ai\b",
        r"\bmistral-(?:large|medium|small|tiny)\b",
        r"\bMISTRAL_API_KEY\b",
    ],
    "tencent": [
        r"\bhunyuan\b",
        r"\btokenhub(?:-intl)?\.tencentcloudmaas\.com\b",
        r"\b(?:tencent/hy\d|hy[34]-preview)\b",
        r"\bTENCENT_API_KEY\b",
    ],
    "xiaomi": [
        r"\bxiaomimimo\b",
        r"\bapi\.xiaomimimo\.com\b",
        r"\bmimo-v\d",
        r"\bMIMO_API_KEY\b",
    ],
}


SIGNAL_LABELS = {
    # OpenAI
    r"\bfrom\s+openai\s+import\b": "from_openai_import",
    r"\bimport\s+openai\b": "import_openai",
    r"\bresponses\.create\s*\(": "responses_create",
    r"\bchat\.completions\.create\s*\(": "chat_completions_create",
    r"\bprompt_cache_key\b": "prompt_cache_key",
    r"\bprompt_cache_retention\b": "prompt_cache_retention",
    r"\bprompt_cache_options\b": "prompt_cache_options",
    r"\bprompt_cache_breakpoint\b": "prompt_cache_breakpoint",
    r"\bconfiguration_update\b": "configuration_update",
    r"\badditional_tools\b": "additional_tools",
    # Anthropic
    r"\banthropic\b": "anthropic",
    r"\bAnthropic\s*\(": "Anthropic",
    r"\bmessages\.create\s*\(": "messages_create",
    r"\bcache_control\b": "cache_control",
    r"\boutput_config\b": "output_config",
    r"\bmid-conversation-output-config-\d{4}-\d{2}-\d{2}\b": "mid-conversation-output-config-beta",
    # Bedrock
    r"\bbedrock-runtime\b": "bedrock-runtime",
    r"\bbedrock-mantle\b": "bedrock-mantle",
    r"\bBedrockRuntime\b": "BedrockRuntime",
    r"\bclient\.converse\b": "client_converse",
    r"\binvoke_model\b": "invoke_model",
    r"\bcachePoint\b": "cachePoint",
    r"\bcacheDetails\b": "cacheDetails",
    r"\bCacheReadInputTokens\b": "CacheReadInputTokens",
    r"\bCacheWriteInputTokens\b": "CacheWriteInputTokens",
    # OpenRouter
    r"\bopenrouter\b": "openrouter",
    r"\bopenrouter\.ai/api/v1\b": "openrouter_api",
    r"\bOPENROUTER_API_KEY\b": "OPENROUTER_API_KEY",
    r"\bopenrouter/auto\b": "openrouter_auto",
    # vLLM
    r"\bvllm\b": "vllm",
    r"(^|[^A-Za-z0-9_])--no-enable-prefix-caching($|[^A-Za-z0-9_-])": "--no-enable-prefix-caching",
    r"(^|[^A-Za-z0-9_])--enable-prefix-caching($|[^A-Za-z0-9_-])": "--enable-prefix-caching",
    r"(^|[^A-Za-z0-9_])--enable-kv-cache-events($|[^A-Za-z0-9_-])": "--enable-kv-cache-events",
    r"(^|[^A-Za-z0-9_])--kv-events-config($|[^A-Za-z0-9_-])": "--kv-events-config",
    r"(^|[^A-Za-z0-9_])--prefix-cache-retention-interval($|[^A-Za-z0-9_-])": "--prefix-cache-retention-interval",
    r"\bprefix_cache_retention_interval\b": "prefix_cache_retention_interval",
    r"\bVLLM_PREFIX_CACHE_RETENTION_INTERVAL\b": "VLLM_PREFIX_CACHE_RETENTION_INTERVAL",
    r"(^|[^A-Za-z0-9_])--prefix-caching-hash-algo($|[^A-Za-z0-9_-])": "--prefix-caching-hash-algo",
    r"\bprefix_caching_hash_algo\b": "prefix_caching_hash_algo",
    r"\benable_prefix_caching\b": "enable_prefix_caching",
    r"\benable_kv_cache_events\b": "enable_kv_cache_events",
    r"\bkv_cache_events\b": "kv_cache_events",
    r"\bkv_transfer_config\b": "kv_transfer_config",
    r"\bkv_connector\b": "kv_connector",
    r"\bLMCacheConnector\b": "LMCacheConnector",
    r"\bAsyncLLMEngine\b": "AsyncLLMEngine",
    # SGLang
    r"\bsglang\b": "sglang",
    r"\bRadixAttention\b": "RadixAttention",
    r"(^|[^A-Za-z0-9_])--disable-radix-cache($|[^A-Za-z0-9_-])": "--disable-radix-cache",
    r"\bHiCache\b": "HiCache",
    r"\benable_hierarchical_cache\b": "enable_hierarchical_cache",
    r"\bhicache_storage_backend\b": "hicache_storage_backend",
    r"\bdisaggregation_mode\b": "disaggregation_mode",
    r"\bpd_disaggregation\b": "pd_disaggregation",
    # Gemini, DeepSeek, and Qwen
    r"\bgoogle\.genai\b": "google_genai",
    r"\bgoogle\.generativeai\b": "google_generativeai",
    r"\bCachedContent\b": "CachedContent",
    r"\bdeepseek\b": "deepseek",
    r"\bapi\.deepseek\.com\b": "deepseek_api",
    r"\bprompt_cache_hit_tokens\b": "prompt_cache_hit_tokens",
    r"\bdashscope\b": "dashscope",
    r"\bqwen\b": "qwen",
    r"\bbailian\b": "bailian",
    # Moonshot / Kimi
    r"\bmoonshot\b": "moonshot",
    r"\bmoonshotai\b": "moonshotai",
    r"\bapi\.moonshot\.(?:ai|cn)\b": "moonshot_api",
    r"\bplatform\.kimi\.(?:ai|com)\b": "kimi_platform",
    r"\bkimi-k\d": "kimi_model",
    r"\bMOONSHOT_API_KEY\b": "MOONSHOT_API_KEY",
    # MiniMax
    r"\bminimax/": "minimax_slug",
    r"\bapi\.minimax\.(?:io|chat)\b": "minimax_api",
    r"\bMiniMax-M\d": "minimax_model",
    r"\bMINIMAX_API_KEY\b": "MINIMAX_API_KEY",
    # xAI Grok
    r"\bapi\.x\.ai\b": "xai_api",
    r"\bx-grok-conv-id\b": "x-grok-conv-id",
    r"\bgrok-\d": "grok_model",
    r"\bXAI_API_KEY\b": "XAI_API_KEY",
    r"\bcached_prompt_text_tokens\b": "cached_prompt_text_tokens",
    # Mistral
    r"\bmistralai\b": "mistralai",
    r"\bapi\.mistral\.ai\b": "mistral_api",
    r"\bmistral-(?:large|medium|small|tiny)\b": "mistral_model",
    r"\bMISTRAL_API_KEY\b": "MISTRAL_API_KEY",
    # Tencent Hunyuan
    r"\bhunyuan\b": "hunyuan",
    r"\btokenhub(?:-intl)?\.tencentcloudmaas\.com\b": "tokenhub_api",
    r"\b(?:tencent/hy\d|hy[34]-preview)\b": "hunyuan_model",
    r"\bTENCENT_API_KEY\b": "TENCENT_API_KEY",
    # Xiaomi MiMo
    r"\bxiaomimimo\b": "xiaomimimo",
    r"\bapi\.xiaomimimo\.com\b": "mimo_api",
    r"\bmimo-v\d": "mimo_model",
    r"\bMIMO_API_KEY\b": "MIMO_API_KEY",
}

LEGACY_PATTERN_ALIASES = {
    r"\bCacheReadInputTokens\b": r"\bCache(Read|Write)InputTokens\b",
    r"\bCacheWriteInputTokens\b": r"\bCache(Read|Write)InputTokens\b",
    r"\benable_kv_cache_events\b": r"\b(enable_kv_cache_events|kv_cache_events)\b",
    r"\bkv_cache_events\b": r"\b(enable_kv_cache_events|kv_cache_events)\b",
    r"\bkv_transfer_config\b": r"\b(kv_transfer_config|kv_connector|LMCacheConnector)\b",
    r"\bkv_connector\b": r"\b(kv_transfer_config|kv_connector|LMCacheConnector)\b",
    r"\bLMCacheConnector\b": r"\b(kv_transfer_config|kv_connector|LMCacheConnector)\b",
    r"\benable_hierarchical_cache\b": r"\b(enable_hierarchical_cache|hicache_storage_backend)\b",
    r"\bhicache_storage_backend\b": r"\b(enable_hierarchical_cache|hicache_storage_backend)\b",
    r"\bdisaggregation_mode\b": r"\b(disaggregation_mode|pd_disaggregation)\b",
    r"\bpd_disaggregation\b": r"\b(disaggregation_mode|pd_disaggregation)\b",
}

SOURCE_SNIPPET_POLICY = "elided"
SOURCE_SNIPPET_TEXT = "[SOURCE_SNIPPET_ELIDED]"


def should_scan(path):
    if path.name.startswith(".env") or path.is_symlink():
        return False
    return path.is_file() and (
        path.suffix.lower() in SOURCE_SUFFIXES or path.name in SOURCE_FILENAMES
    )


def iter_files(root):
    root = Path(root)
    if root.name.startswith(".env") or root.name in SKIP_DIRS:
        return
    for current, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            dirname
            for dirname in dirnames
            if dirname not in SKIP_DIRS and not dirname.startswith(".env")
        )
        current_path = Path(current)
        for filename in sorted(filenames):
            path = current_path / filename
            if should_scan(path):
                yield path


def read_source_lines(root, path, root_fd):
    """Read a regular file without following a scanned path outside root."""
    if root_fd is not None:
        directory_fd = os.dup(root_fd)
        try:
            relative = path.relative_to(root)
            for component in relative.parts[:-1]:
                next_fd = os.open(
                    component,
                    os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                    dir_fd=directory_fd,
                )
                os.close(directory_fd)
                directory_fd = next_fd
            file_fd = os.open(
                relative.name,
                os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0),
                dir_fd=directory_fd,
            )
        finally:
            os.close(directory_fd)
    else:
        # Platforms without dir_fd/O_NOFOLLOW reject symlink aliases and check
        # file identity. These checks cannot fully close concurrent path races.
        if root.resolve() != root:
            return None
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode):
            return None
        if not path.resolve().is_relative_to(root.resolve()):
            return None
        file_fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))

    try:
        opened = os.fstat(file_fd)
        if not stat.S_ISREG(opened.st_mode):
            return None
        if root_fd is None and (
            (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
            or root.resolve() != root
            or not path.resolve().is_relative_to(root.resolve())
        ):
            return None
        source = os.fdopen(file_fd, "r", errors="replace")
        file_fd = None
        with source:
            return source.read().splitlines()
    finally:
        if file_fd is not None:
            os.close(file_fd)


def open_root_directory(root):
    """Anchor the resolved scan root without following swapped path components."""
    directory_fd = os.open(root.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in root.parts[1:]:
            next_fd = os.open(
                component,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=directory_fd,
            )
            os.close(directory_fd)
            directory_fd = next_fd
        return directory_fd
    except OSError:
        os.close(directory_fd)
        raise


def find_matches(root, summary=False):
    root = Path(root).resolve()
    findings = []
    locations = {}
    providers = {provider: 0 for provider in PROVIDER_PATTERNS}
    files_scanned = 0
    anchored = (
        hasattr(os, "O_DIRECTORY")
        and hasattr(os, "O_NOFOLLOW")
        and os.open in os.supports_dir_fd
    )
    root_fd = None
    if anchored:
        try:
            root_fd = open_root_directory(root)
        except OSError:
            paths = ()
        else:
            paths = iter_files(root)
    else:
        paths = iter_files(root)
    try:
        for path in paths:
            try:
                lines = read_source_lines(root, path, root_fd)
            except OSError:
                continue
            if lines is None:
                continue
            files_scanned += 1
            for lineno, line in enumerate(lines, 1):
                for provider, patterns in PROVIDER_PATTERNS.items():
                    matched_patterns = [
                        pattern
                        for pattern in patterns
                        if re.search(pattern, line, flags=re.IGNORECASE)
                    ]
                    if not matched_patterns:
                        continue
                    providers[provider] += 1
                    relative_path = str(path.relative_to(root))
                    if summary:
                        location = locations.setdefault((relative_path, provider), {
                            "path": relative_path, "provider": provider,
                            "first_line": lineno, "matches": 0,
                        })
                        location["matches"] += 1
                        continue
                    signals = list(
                        dict.fromkeys(SIGNAL_LABELS[pattern] for pattern in matched_patterns)
                    )
                    finding = {
                        "path": relative_path,
                        "line": lineno,
                        "provider": provider,
                        "pattern": LEGACY_PATTERN_ALIASES.get(
                            matched_patterns[0], matched_patterns[0]
                        ),
                        "text": SOURCE_SNIPPET_TEXT,
                        "signals": signals,
                    }
                    findings.append(finding)
    finally:
        if root_fd is not None:
            os.close(root_fd)
    providers = {name: count for name, count in providers.items() if count}
    return {
        "root": str(root),
        "files_scanned": files_scanned,
        "matches": sum(providers.values()),
        "providers": providers,
        **({"locations": list(locations.values())} if summary else {"findings": findings}),
        "source_snippet_policy": SOURCE_SNIPPET_POLICY,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Find likely LLM provider calls in a repository."
    )
    parser.add_argument("root", nargs="?", default=".")
    parser.add_argument("--summary", action="store_true",
                        help="Show counts and the first matching line for each file and provider.")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    print(json.dumps(find_matches(root, args.summary), ensure_ascii=False,
                     indent=None if args.summary else 2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

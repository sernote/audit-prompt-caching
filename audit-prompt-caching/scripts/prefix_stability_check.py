#!/usr/bin/env python3
"""Compare serialized prompts or request payloads and report prefix stability."""

import argparse
import difflib
import json
import re
import sys
from pathlib import Path


def load_payload(path, canonical_json=False):
    payload = Path(path).read_bytes()
    if not canonical_json:
        return payload
    try:
        data = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return payload
    return json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2).encode()


def first_difference(a, b):
    limit = min(len(a), len(b))
    for index in range(limit):
        if a[index] != b[index]:
            return index
    if len(a) != len(b):
        return limit
    return None


def nearby_json_key(payload, byte_index):
    """Find the nearest preceding key in the representation actually compared."""
    try:
        json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ""
    nearest = None
    for match in re.finditer(rb'"(?:[^"\\]|\\.)*"(\s*:)?', payload):
        if match.start() > byte_index:
            break
        if match.group(1):
            nearest = payload[match.start():match.start(1)]
    return json.loads(nearest) if nearest else ""


def difference_preview(payload, offset):
    if offset >= len(payload):
        return ""
    # A UTF-8 character can share one or more leading bytes with its replacement.
    start = offset
    while start > max(0, offset - 3) and payload[start] & 0xC0 == 0x80:
        start -= 1
    return payload[start:start + 160].decode(errors="replace")[:40]


def unified_context(a, b, names):
    return "\n".join(
        difflib.unified_diff(
            a.splitlines(),
            b.splitlines(),
            fromfile=names[0],
            tofile=names[1],
            n=3,
            lineterm="",
        )
    )


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Compare two rendered prompts or JSON request payloads."
    )
    parser.add_argument("first")
    parser.add_argument("second")
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON only. Default is a human-readable report.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--canonical-json",
        action="store_true",
        help="Parse JSON and compare sorted-key canonical form instead of raw bytes.",
    )
    mode.add_argument("--prefix-bytes", type=int, metavar="N",
                      help="Compare exactly the first N raw bytes of both rendered inputs.")
    args = parser.parse_args(argv)

    first = load_payload(args.first, args.canonical_json)
    second = load_payload(args.second, args.canonical_json)
    full_first = first
    if args.prefix_bytes is not None:
        if not 0 < args.prefix_bytes <= min(len(first), len(second)):
            parser.error("--prefix-bytes must be positive and fit both inputs")
        first = first[:args.prefix_bytes]
        second = second[:args.prefix_bytes]
    index = first_difference(first, second)

    if index is None:
        report = {
            "stable": True,
            "stable_prefix_bytes": len(first),
            "first_difference": None,
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    location = nearby_json_key(full_first, index)
    report = {
        "stable": False,
        "stable_prefix_bytes": index,
        "first_difference": {
            "byte_offset": index,
            "near": location,
            "first_char": difference_preview(first, index),
            "second_char": difference_preview(second, index),
        },
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        print()
        print(unified_context(
            first.decode(errors="replace"), second.decode(errors="replace"), (args.first, args.second)
        ))
    return 1


if __name__ == "__main__":
    sys.exit(main())

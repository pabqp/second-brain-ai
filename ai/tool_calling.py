"""OpenRouter tool-calling format normalization and parsing."""

from __future__ import annotations

import json
import re
from typing import Any


def parse_tool_arguments(raw_args: Any) -> dict[str, Any]:
    """Safely parses OpenAI/OpenRouter tool arguments into a dictionary."""
    if isinstance(raw_args, dict):
        return raw_args
    if not raw_args or not isinstance(raw_args, str):
        return {}
    cleaned = raw_args.strip()
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        # Attempt recovery if wrapped in markdown fences
        fenced = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if fenced:
            try:
                parsed = json.loads(fenced.group(0))
                return parsed if isinstance(parsed, dict) else {}
            except json.JSONDecodeError:
                return {}
        return {}


def normalize_tool_calls(raw_tool_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalizes OpenRouter tool_calls entries into uniform dicts."""
    normalized: list[dict[str, Any]] = []
    for idx, call in enumerate(raw_tool_calls):
        if not isinstance(call, dict):
            continue
        fn = call.get("function") or {}
        name = str(fn.get("name") or call.get("name") or "").strip()
        if not name:
            continue
        args = parse_tool_arguments(fn.get("arguments") if "arguments" in fn else call.get("arguments"))
        normalized.append(
            {
                "id": str(call.get("id") or f"call_{idx}"),
                "name": name,
                "arguments": args,
            }
        )
    return normalized

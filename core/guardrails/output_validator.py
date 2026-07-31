"""Blocks unsafe or ungrounded output (see docs/suraksha-architecture.md §7's
non-negotiable guardrail). Domain-agnostic: the caller supplies the allowlists
derived from its own hardcoded channel constants -- core never imports the
domain constants that define them.

Checks structurally rather than by regex-scanning every string in the response:
it walks the response tree for dict keys literally named "phone" or "url" and
verifies each value is allowlisted. A hallucinated helpline number in a fraud
app is not a bug -- it is the single worst thing this system could do, so this
runs on the assembled response before it's shown to anyone.
"""
from __future__ import annotations

from typing import Any


def _collect_by_keys(value: Any, keys: set[str]) -> list[Any]:
    found: list[Any] = []
    if isinstance(value, dict):
        for k, v in value.items():
            if k in keys and v is not None:
                found.append(v)
            found.extend(_collect_by_keys(v, keys))
    elif isinstance(value, list):
        for item in value:
            found.extend(_collect_by_keys(item, keys))
    return found


def validate(response: dict, allowed_urls: set[str], allowed_phones: set[str]) -> bool:
    """Return True iff every "url"/"phone" value anywhere in response is allowlisted."""
    for url in _collect_by_keys(response, {"url"}):
        if url not in allowed_urls:
            return False
    for phone in _collect_by_keys(response, {"phone"}):
        if phone not in allowed_phones:
            return False
    return True

"""Blocks unsafe or ungrounded output (see docs/suraksha-architecture.md §7's
non-negotiable guardrail). Domain-agnostic: the caller supplies the allowlists
derived from its own hardcoded constants -- core never imports the domain
constants that define them.

The invariant is "no unvalidated URL or phone number reaches a user", not
"check fields called url". It checks structurally rather than by
regex-scanning every string: it walks the response tree for dict keys
literally named "phone" or "url" and verifies each value is allowlisted. A
hallucinated helpline number in a fraud app is not a bug -- it is the single
worst thing this system could do, so this runs on the assembled response
before it's shown to anyone.

Two URL allowlists, deliberately kept apart:
- `allowed_urls`: reporting channels. Applies to every `url` EXCEPT those
  under the "citations" key. A corpus URL appearing as a reporting channel
  must fail.
- `citation_urls`: the set of urls actually present in the ingested corpus
  (supplied by the caller from its store). Applies ONLY to `url` values under
  "citations". Default: empty, i.e. fail closed -- a citation with a url and
  no corpus allowlist supplied is rejected.

Optionally `allowed_names` additionally asserts that every channel `name`
under `action_plan` is verbatim one of the allowed names (never translated).
"""
from __future__ import annotations

from typing import Any

CITATIONS_KEY = "citations"


def _collect_by_keys(value: Any, keys: set[str], *, skip_keys: frozenset[str] = frozenset()) -> list[Any]:
    found: list[Any] = []
    if isinstance(value, dict):
        for k, v in value.items():
            if k in skip_keys:
                continue
            if k in keys and v is not None:
                found.append(v)
            found.extend(_collect_by_keys(v, keys, skip_keys=skip_keys))
    elif isinstance(value, list):
        for item in value:
            found.extend(_collect_by_keys(item, keys, skip_keys=skip_keys))
    return found


def validate(
    response: dict,
    allowed_urls: set[str],
    allowed_phones: set[str],
    *,
    citation_urls: set[str] | None = None,
    allowed_names: set[str] | None = None,
) -> bool:
    """Return True iff every url/phone anywhere in response is allowlisted
    (and, if `allowed_names` is given, every action-plan channel name is verbatim
    an allowed one)."""
    skip = frozenset({CITATIONS_KEY})
    for url in _collect_by_keys(response, {"url"}, skip_keys=skip):
        if url not in allowed_urls:
            return False
    allowed_citation_urls = citation_urls or set()
    for url in _collect_by_keys(response.get(CITATIONS_KEY, []), {"url"}):
        if url not in allowed_citation_urls:
            return False
    for phone in _collect_by_keys(response, {"phone"}):
        if phone not in allowed_phones:
            return False
    if allowed_names is not None:
        for name in _collect_by_keys(response.get("action_plan", {}), {"name"}):
            if name not in allowed_names:
                return False
    return True

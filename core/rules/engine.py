"""YAML rulepack evaluator. No LLM calls; pure pattern matching over text."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import get_args
from urllib.parse import urlparse

import yaml

from core.agents.base import Signal

_URL_RE = re.compile(r"https?://\S+")

_LEAF_KEYS = {"text_matches", "text_contains_any", "url_domain_not_in"}
_VALID_SIGNALS = set(get_args(Signal))

# Matches a parenthesized, non-nested alternation group, capturing an optional
# literal \b immediately before/after it (the `\b(a|b|c)\b` anchoring idiom).
_GROUP_RE = re.compile(r"(\\b)?\(([^()]*)\)(\\b)?")
_MIN_UNANCHORED_BRANCH_LEN = 4


@dataclass
class FiredRule:
    id: str
    severity: str
    signal: Signal
    confidence: float
    message_key: str
    source_file: str


def _validate_condition(cond: dict, rule_id: str) -> None:
    if not isinstance(cond, dict) or len(cond) != 1:
        raise ValueError(f"{rule_id}: condition must be a single-key mapping, got {cond!r}")
    key, value = next(iter(cond.items()))
    if key in ("all", "any"):
        for sub in value:
            _validate_condition(sub, rule_id)
    elif key == "not":
        _validate_condition(value, rule_id)
    elif key in _LEAF_KEYS:
        return
    else:
        raise ValueError(f"{rule_id}: unsupported condition key {key!r}")


def _collect_text_matches(cond: dict) -> list[str]:
    key, value = next(iter(cond.items()))
    if key in ("all", "any"):
        patterns: list[str] = []
        for sub in value:
            patterns.extend(_collect_text_matches(sub))
        return patterns
    if key == "not":
        return _collect_text_matches(value)
    if key == "text_matches":
        return [value]
    return []


def _check_alternation_anchoring(rule_id: str, pattern: str) -> None:
    """Flag short alternation branches (e.g. bare acronyms) that aren't \\b-anchored.

    An unanchored short branch like "ed" matches as a substring of any longer word
    ("shipped", "confirmed") and is a recurring source of false positives -- see
    domains/suraksha/rulepacks/digital_arrest.yaml's R004 for the incident that
    motivated this check. Only the `\\b(...)\\b` group-level anchoring idiom used in
    this repo is recognised; per-branch anchors are not currently supported.
    """
    for group_match in _GROUP_RE.finditer(pattern):
        if group_match.group(1) and group_match.group(3):
            continue  # group-level \b...\b anchor covers every branch inside it
        body = group_match.group(2)
        if "|" not in body:
            continue
        for branch in body.split("|"):
            branch = branch.strip()
            if branch and len(branch) < _MIN_UNANCHORED_BRANCH_LEN:
                raise ValueError(
                    f"{rule_id}: text_matches alternation branch {branch!r} is shorter than "
                    f"{_MIN_UNANCHORED_BRANCH_LEN} chars and not \\b-anchored in pattern {pattern!r}"
                )


def load_rulepack(path: str | Path) -> list[dict]:
    path = Path(path)
    with open(path, encoding="utf-8") as f:
        rules = yaml.safe_load(f) or []
    for rule in rules:
        if rule["signal"] not in _VALID_SIGNALS:
            raise ValueError(
                f"{rule['id']}: signal {rule['signal']!r} is not one of {sorted(_VALID_SIGNALS)}"
            )
        _validate_condition(rule["when"], rule["id"])
        rule["_source_file"] = path.name
    return rules


def load_rulepacks(dir_path: str | Path) -> list[dict]:
    dir_path = Path(dir_path)
    rules: list[dict] = []
    for file_path in sorted(dir_path.glob("*.yaml")):
        rules.extend(load_rulepack(file_path))

    seen: set[str] = set()
    for rule in rules:
        rule_id = rule["id"]
        if rule_id in seen:
            raise ValueError(f"duplicate rule id {rule_id!r} in {dir_path}")
        seen.add(rule_id)
        for pattern in _collect_text_matches(rule["when"]):
            _check_alternation_anchoring(rule_id, pattern)
    return rules


def _extract_urls(text: str) -> list[str]:
    return _URL_RE.findall(text)


def _domain(url: str) -> str:
    return urlparse(url).netloc.lower()


def _eval_condition(cond: dict, text: str) -> bool:
    key, value = next(iter(cond.items()))
    if key == "all":
        return all(_eval_condition(c, text) for c in value)
    if key == "any":
        return any(_eval_condition(c, text) for c in value)
    if key == "not":
        return not _eval_condition(value, text)
    if key == "text_matches":
        return re.search(value, text, re.IGNORECASE) is not None
    if key == "text_contains_any":
        lowered = text.lower()
        return any(needle.lower() in lowered for needle in value)
    if key == "url_domain_not_in":
        allowlist = {d.lower() for d in value}
        urls = _extract_urls(text)
        return any(_domain(u) not in allowlist for u in urls)
    raise ValueError(f"unsupported condition key {key!r}")


def evaluate(rulepack: list[dict], text: str) -> list[FiredRule]:
    fired = []
    for rule in rulepack:
        if _eval_condition(rule["when"], text):
            fired.append(
                FiredRule(
                    id=rule["id"],
                    severity=rule["severity"],
                    signal=rule["signal"],
                    confidence=rule["confidence"],
                    message_key=rule["message_key"],
                    source_file=rule["_source_file"],
                )
            )
    return fired

"""YAML rulepack evaluator. No LLM calls; pure pattern matching over text.

Language-tagged variants (M7). A rule has a universal `when` condition, always
evaluated, and optionally `variants:` -- extra conditions keyed by language tag
(`ta`, `hi`, `roman`) that are OR-ed in for messages in that language:

    - id: R001_PIN_TO_RECEIVE
      when: {...}                 # universal (English + any Latin text)
      variants:
        hi: {...}                 # Devanagari
        ta: {...}                 # Tamil script
        roman: {...}              # romanised Hinglish / Tanglish

Which variants run for a detected language is `VARIANTS_FOR_LANGUAGE`: ta->ta,
hi->hi, en->roman (romanised text can be mis-detected as English), and
mixed/unknown->all of them (when unsure, check more, not less).

Word boundaries and Indic scripts -- a finding, not a workaround. Python's `\\b`
is defined in terms of `\\w`, and `\\w` is false for combining marks (Unicode
categories Mn/Mc): Tamil vowel signs and pulli/virama, Devanagari matras and
virama. So `\\b` after a word that ENDS in a mark never matches ("पैसे", "ओटीपी",
"பணம்", "வங்கி" all end in a mark): a rule anchored with a trailing `\\b` silently
never fires on exactly the words it was written for, and with no trailing anchor
it matches prefixes inside longer words. `\\b` is therefore wrong for these
scripts. Variant patterns use `\\<` and `\\>` instead, expanded before compiling to
lookarounds that treat letters AND combining marks as word characters:

    \\<  ->  (?<![\\w<Tamil><Devanagari>])      start of a word
    \\>  ->  (?![\\w<Tamil><Devanagari>])       end of a word

(see tests/test_rules_indic.py, which pins the `\\b` failure and the fix).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import get_args
from urllib.parse import urlparse

import yaml

from core.agents.base import Signal

_URL_RE = re.compile(r"https?://\S+")

_LEAF_KEYS = {"text_matches", "text_contains_any", "url_domain_not_in"}
_VALID_SIGNALS = set(get_args(Signal))

VARIANT_TAGS = ("ta", "hi", "roman")
# Detected language -> which rule variants to evaluate (besides the universal `when`).
VARIANTS_FOR_LANGUAGE: dict[str, tuple[str, ...]] = {
    "ta": ("ta",),
    "hi": ("hi",),
    "en": ("roman",),
    "mixed": VARIANT_TAGS,
}

# Word characters for Indic text: \w plus the full Tamil and Devanagari blocks
# (which include the combining marks \w excludes).
_WORD_CLASS = r"\wऀ-ॿ஀-௿"
_WORD_START = f"(?<![{_WORD_CLASS}])"
_WORD_END = f"(?![{_WORD_CLASS}])"

# Matches a parenthesized, non-nested alternation group, capturing an optional
# literal anchor immediately before/after it: `\b(a|b)\b` (Latin) or
# `\<(a|b)\>` (Indic-safe, see module docstring).
_GROUP_RE = re.compile(r"(\\b|\\<)?\(([^()]*)\)(\\b|\\>)?")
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
    """Flag short alternation branches (e.g. bare acronyms) that aren't anchored.

    An unanchored short branch like "ed" matches as a substring of any longer word
    ("shipped", "confirmed") and is a recurring source of false positives -- see
    domains/suraksha/rulepacks/digital_arrest.yaml's R004 for the incident that
    motivated this check. Only the group-level anchoring idiom used in this repo
    is recognised (`\\b(...)\\b`, or `\\<(...)\\>` for Indic scripts); per-branch
    anchors are not supported. Branch length counts code points.
    """
    for group_match in _GROUP_RE.finditer(pattern):
        if group_match.group(1) and group_match.group(3):
            continue  # group-level anchors cover every branch inside it
        body = group_match.group(2)
        if "|" not in body:
            continue
        for branch in body.split("|"):
            branch = branch.strip()
            if branch and len(branch) < _MIN_UNANCHORED_BRANCH_LEN:
                raise ValueError(
                    f"{rule_id}: text_matches alternation branch {branch!r} is shorter than "
                    f"{_MIN_UNANCHORED_BRANCH_LEN} chars and not word-anchored in pattern {pattern!r}"
                )


def _conditions_of(rule: dict) -> list[dict]:
    """The universal condition plus every variant condition."""
    return [rule["when"], *(rule.get("variants") or {}).values()]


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
        variants = rule.get("variants") or {}
        if not isinstance(variants, dict):
            # ValueError like every other rulepack config error (RulesAgent turns any of them into signal=unknown).
            raise ValueError(f"{rule['id']}: `variants` must be a mapping of language tag -> condition")  # noqa: TRY004
        for tag, cond in variants.items():
            if tag not in VARIANT_TAGS:
                raise ValueError(f"{rule['id']}: unknown variant tag {tag!r} (expected one of {list(VARIANT_TAGS)})")
            _validate_condition(cond, f"{rule['id']}[{tag}]")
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
        for cond in _conditions_of(rule):
            for pattern in _collect_text_matches(cond):
                _check_alternation_anchoring(rule_id, pattern)
                _compile(pattern)  # a bad regex should fail at load time, not on a user's message
    return rules


def _extract_urls(text: str) -> list[str]:
    return _URL_RE.findall(text)


def _domain(url: str) -> str:
    return urlparse(url).netloc.lower()


@lru_cache(maxsize=1024)
def _compile(pattern: str) -> re.Pattern[str]:
    """Expand the Indic word-boundary shorthand (`\\<`, `\\>`) and compile."""
    return re.compile(pattern.replace("\\<", _WORD_START).replace("\\>", _WORD_END), re.IGNORECASE)


def _eval_condition(cond: dict, text: str) -> bool:
    key, value = next(iter(cond.items()))
    if key == "all":
        return all(_eval_condition(c, text) for c in value)
    if key == "any":
        return any(_eval_condition(c, text) for c in value)
    if key == "not":
        return not _eval_condition(value, text)
    if key == "text_matches":
        return _compile(value).search(text) is not None
    if key == "text_contains_any":
        lowered = text.lower()
        return any(unicodedata.normalize("NFC", needle).lower() in lowered for needle in value)
    if key == "url_domain_not_in":
        allowlist = {d.lower() for d in value}
        urls = _extract_urls(text)
        return any(_domain(u) not in allowlist for u in urls)
    raise ValueError(f"unsupported condition key {key!r}")


def evaluate(rulepack: list[dict], text: str, language: str = "en") -> list[FiredRule]:
    """Rules that fire on `text`. `language` selects which variants run in
    addition to each rule's universal `when` (unknown values behave like "mixed":
    when unsure, check everything)."""
    # NFC: Tamil/Devanagari vowel signs can arrive precomposed or decomposed
    # (e.g. Tamil "கொ" as U+0BCA or U+0BC6+U+0BBE); patterns are authored in NFC.
    text = unicodedata.normalize("NFC", text)
    tags = VARIANTS_FOR_LANGUAGE.get(language, VARIANT_TAGS)
    fired = []
    for rule in rulepack:
        variants = rule.get("variants") or {}
        conds = [rule["when"], *(variants[t] for t in tags if t in variants)]
        if any(_eval_condition(c, text) for c in conds):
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

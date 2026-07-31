"""Rulepack loader validation: unknown condition keys and duplicate rule IDs fail loudly at load time."""
from __future__ import annotations

import pytest

from core.rules.engine import load_rulepack, load_rulepacks

_UNKNOWN_KEY_YAML = """
- id: R999_BAD
  severity: high
  signal: suspicious
  confidence: 0.5
  message_key: rule.bad
  when:
    entity_present: merchant_verified
"""

_DUPLICATE_ID_A = """
- id: R900_DUP
  severity: high
  signal: suspicious
  confidence: 0.5
  message_key: rule.dup
  when:
    text_matches: "foo"
"""

_DUPLICATE_ID_B = """
- id: R900_DUP
  severity: critical
  signal: malicious
  confidence: 0.9
  message_key: rule.dup2
  when:
    text_matches: "bar"
"""

_UNANCHORED_SHORT_BRANCH_YAML = """
- id: R901_SHORT_BRANCH
  severity: high
  signal: suspicious
  confidence: 0.5
  message_key: rule.short_branch
  when:
    text_matches: "(ed|foo)"
"""

_ANCHORED_SHORT_BRANCH_YAML = r"""
- id: R902_ANCHORED_BRANCH
  severity: high
  signal: suspicious
  confidence: 0.5
  message_key: rule.anchored_branch
  when:
    text_matches: "\\b(ed|foo)\\b"
"""

_INVALID_SIGNAL_YAML = """
- id: R903_BAD_SIGNAL
  severity: high
  signal: malicous
  confidence: 0.5
  message_key: rule.bad_signal
  when:
    text_matches: "foo"
"""


def test_unknown_condition_key_raises(tmp_path) -> None:
    bad_file = tmp_path / "bad.yaml"
    bad_file.write_text(_UNKNOWN_KEY_YAML, encoding="utf-8")
    with pytest.raises(ValueError, match="entity_present"):
        load_rulepack(bad_file)


def test_duplicate_rule_id_across_packs_raises(tmp_path) -> None:
    (tmp_path / "a.yaml").write_text(_DUPLICATE_ID_A, encoding="utf-8")
    (tmp_path / "b.yaml").write_text(_DUPLICATE_ID_B, encoding="utf-8")
    with pytest.raises(ValueError, match="R900_DUP"):
        load_rulepacks(tmp_path)


def test_unanchored_short_alternation_branch_raises(tmp_path) -> None:
    (tmp_path / "short.yaml").write_text(_UNANCHORED_SHORT_BRANCH_YAML, encoding="utf-8")
    with pytest.raises(ValueError, match="'ed'"):
        load_rulepacks(tmp_path)


def test_anchored_short_alternation_branch_is_allowed(tmp_path) -> None:
    (tmp_path / "anchored.yaml").write_text(_ANCHORED_SHORT_BRANCH_YAML, encoding="utf-8")
    load_rulepacks(tmp_path)  # must not raise


def test_invalid_signal_raises(tmp_path) -> None:
    bad_file = tmp_path / "bad_signal.yaml"
    bad_file.write_text(_INVALID_SIGNAL_YAML, encoding="utf-8")
    with pytest.raises(ValueError, match="malicous"):
        load_rulepack(bad_file)

"""M7 evals: results are reported per language as well as per category, and the
golden set's language tags are structurally sound. The point of per-language
rows is that an aggregate can hide a 0% recall in one language -- so the
reporting itself is tested, not just the arithmetic.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from pathlib import Path

import pytest

from core.evals.harness import load_golden_cases, run_case
from core.evals.metrics import (
    EvalResult,
    compute_language_metrics,
    compute_metrics,
    language_false_negative_rates,
)
from core.orchestrator.graph import build_graph
from domains.suraksha.agents.rules_agent import RulesAgent
from domains.suraksha.register import build_domain_config
from evals import run_evals

GOLDEN = Path(run_evals.__file__).resolve().parent / "golden" / "suraksha_v1.jsonl"
LANGS = {"en", "ta", "hi", "hinglish", "tanglish"}


def _r(lang: str, true_label: str, verdict: str, abstained: bool = False) -> EvalResult:
    return EvalResult(
        case_id="x", category="c", true_label=true_label, verdict_level=verdict, latency_ms=1, abstained=abstained, lang=lang
    )


def test_language_defaults_to_english_so_existing_callers_are_unaffected() -> None:
    assert EvalResult(case_id="x", category="c", true_label="scam", verdict_level="SCAM", latency_ms=1).lang == "en"


def test_metrics_are_grouped_by_language() -> None:
    results = [_r("en", "scam", "SCAM"), _r("en", "scam", "SCAM"), _r("ta", "scam", "SAFE"), _r("ta", "legit", "SAFE")]
    by_lang = compute_language_metrics(results)
    assert set(by_lang) == {"en", "ta"}
    assert by_lang["en"].recall == 1.0
    assert by_lang["ta"].recall == 0.0  # the 0% an aggregate would hide...
    assert compute_metrics("overall", results).recall == pytest.approx(2 / 3)  # ...is 0.67 overall


def test_a_zero_recall_language_is_visible_in_the_per_language_false_negative_rate() -> None:
    results = [_r("en", "scam", "SCAM")] * 9 + [_r("ta", "scam", "SAFE")]
    rates = language_false_negative_rates(results)
    assert rates["en"] == 0.0 and rates["ta"] == 1.0


def test_abstained_cases_are_excluded_per_language_too() -> None:
    results = [_r("ta", "scam", "CAUTION", abstained=True), _r("ta", "scam", "SCAM")]
    m = compute_language_metrics(results)["ta"]
    assert (m.n, m.abstained, m.recall) == (2, 1, 1.0)


def test_console_table_prints_a_per_language_section(capsys) -> None:
    results = [_r("en", "scam", "SCAM"), _r("ta", "scam", "SAFE")]
    by_lang = compute_language_metrics(results)
    run_evals._print_table(
        compute_metrics("overall", results),
        {"c": compute_metrics("c", results)},
        1.0,
        0.5,
        by_language=by_lang,
        language_fn_rates=language_false_negative_rates(results),
    )
    out = capsys.readouterr().out
    assert "per language" in out
    assert "false-negative rate by language: en 0.00, ta 1.00" in out  # English first


def test_console_table_omits_the_language_section_for_a_single_language(capsys) -> None:
    results = [_r("en", "scam", "SCAM")]
    run_evals._print_table(
        compute_metrics("overall", results),
        {"c": compute_metrics("c", results)},
        1.0,
        0.0,
        by_language=compute_language_metrics(results),
        language_fn_rates=language_false_negative_rates(results),
    )
    assert "per language" not in capsys.readouterr().out


def test_markdown_table_has_a_per_language_block() -> None:
    results = [_r("en", "scam", "SCAM"), _r("hi", "scam", "SAFE")]
    md = run_evals._markdown_table(
        compute_metrics("overall", results),
        {"c": compute_metrics("c", results)},
        1.0,
        0.5,
        "mock-llm",
        "abc1234",
        0.1,
        compute_language_metrics(results),
        language_false_negative_rates(results),
    )
    assert "| language | n | abstained | precision | recall | f1 | false-negative rate |" in md
    assert "| hi | 1 |" in md


def test_run_case_carries_the_golden_cases_language_tag() -> None:
    graph = build_graph([RulesAgent()], build_domain_config())
    case = {"id": "t1", "input": "रिफंड पाने के लिए अपना पिन डालें", "lang": "hi", "label": "scam", "category": "upi_pin"}
    result = asyncio.run(run_case(graph, case))
    assert result.lang == "hi"
    assert result.verdict_level == "SCAM"  # end to end: detection -> Hindi variant -> R001


# --- the golden set itself ---------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def cases() -> list[dict]:
    return load_golden_cases(GOLDEN)


def test_every_case_has_a_known_language_tag_and_the_old_mixed_tag_is_gone(cases: list[dict]) -> None:
    assert {c["lang"] for c in cases} == LANGS
    assert all(c["lang"] != "mixed" for c in cases)


def test_every_non_english_language_has_both_scam_and_legit_cases(cases: list[dict]) -> None:
    counts = Counter((c["lang"], c["label"]) for c in cases)
    for lang in LANGS - {"en"}:
        assert counts[(lang, "scam")] >= 5, lang
        assert counts[(lang, "legit")] >= 3, lang  # precision can't be measured without legit cases


def test_there_are_roughly_forty_new_multilingual_cases(cases: list[dict]) -> None:
    non_english = [c for c in cases if c["lang"] != "en"]
    assert 40 <= len(non_english) <= 50


def test_case_ids_are_unique_and_inputs_are_non_empty(cases: list[dict]) -> None:
    assert len({c["id"] for c in cases}) == len(cases)
    assert all(c["input"].strip() for c in cases)


def test_native_script_cases_really_are_in_their_declared_script(cases: list[dict]) -> None:
    import re

    for c in cases:
        if c["lang"] == "ta":
            assert re.search(r"[஀-௿]", c["input"]), c["id"]
        if c["lang"] == "hi":
            assert re.search(r"[ऀ-ॿ]", c["input"]), c["id"]
        if c["lang"] in ("hinglish", "tanglish", "en"):
            assert not re.search(r"[ऀ-ॿ஀-௿]", c["input"]), c["id"]

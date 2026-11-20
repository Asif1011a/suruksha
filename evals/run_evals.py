#!/usr/bin/env python
"""CLI entry point for the eval harness; used by the CI gate (see
docs/suraksha-architecture.md §10).

    python evals/run_evals.py                                    # mock-llm (default)
    python evals/run_evals.py --mock-error-rate 0.2                # noisier stub
    python evals/run_evals.py --live                              # real pattern agent, needs MODEL_API_KEY
    python evals/run_evals.py --live --delay 3.0                   # throttled, for tight quotas
    python evals/run_evals.py --live --delay 3 --limit 15           # 15 new calls today, spread across days
    python evals/run_evals.py --live --no-cache                    # force a fresh call for every case
    python evals/run_evals.py --baseline evals/results/baseline.json   # fail if FN rate rose

--mock-llm's pattern-agent stub is signal-aware (keyword markers for phishing/
urgency/impersonation) but is still a stub, not a model. It measures how the
rules engine, aggregator, and router behave when paired with an imperfect,
deterministic second opinion -- not the real pattern agent's judgment or
actual model quality. --mock-error-rate controls how imperfect: it
deterministically (hash-of-input, not randomized) flips that fraction of
cases to the wrong signal, so mocked evals still exercise agent disagreement
in the aggregator rather than quietly assuming a perfect stand-in. Only
--live, against the real model, measures real accuracy.

--live is expensive against free-tier quotas (as low as 20 requests/day for
some models) -- two things exist specifically to protect that budget:
  - A persistent on-disk cache (evals/results/.live_cache.json), keyed on a
    hash of each case's input + the active MODEL_NAME, so re-running --live
    after a code change doesn't re-spend quota on cases it already has an
    answer for. On by default; --no-cache forces every case fresh.
  - --delay adds a fixed pause between live calls (opt-in, default 0). A
    reactive exponential backoff on rate-limit errors (429/RESOURCE_EXHAUSTED)
    is always on for --live regardless of --delay -- it only ever fires when
    a call is actually rate-limited, so there's no cost to leaving it on. It
    cannot help a genuinely exhausted *daily* quota (that needs a day, not a
    few seconds of backoff); it exists for transient/per-minute limits.
  - --limit N caps how many *new* (uncached) calls a single run makes.
    Cached cases are free and don't count against it. Meant to be re-run
    daily under a small daily cap (e.g. --limit 15 against a 20/day quota,
    leaving headroom) until the cache covers the whole golden set -- at that
    point a plain --live run reports the full table from cache alone, no
    quota spent.
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

# evals/ isn't a package, so `python evals/run_evals.py` doesn't put the repo
# root on sys.path the way `python -m suraksha` or pytest's pythonpath do.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import (
    config as _dotenv,  # noqa: F401 -- loads .env before anything below reads os.environ
)
from core.agents.base import Agent, is_failed
from core.evals.harness import (
    load_golden_cases,
    raw_input_for,
    run_eval,
)
from core.evals.metrics import (
    EvalResult,
    Metrics,
    compute_category_metrics,
    compute_language_metrics,
    compute_metrics,
    false_negative_rate,
    language_false_negative_rates,
    p95_latency_ms,
)
from core.orchestrator.graph import build_graph
from core.vision.extract import PNG_MAGIC
from domains.suraksha.agents.pattern_agent import DEFAULT_MODEL_NAME, PatternAgent
from domains.suraksha.agents.rules_agent import RulesAgent
from domains.suraksha.register import build_domain_config

_ROOT = Path(__file__).resolve().parent
_DEFAULT_GOLDEN = _ROOT / "golden" / "suraksha_v1.jsonl"
_RESULTS_DIR = _ROOT / "results"
_README_PATH = _ROOT.parent / "README.md"
_README_MARKER_START = "<!-- EVAL_TABLE_START -->"
_README_MARKER_END = "<!-- EVAL_TABLE_END -->"

# Persistent --live results cache -- not committed (see .gitignore), purely a
# local quota-saving device. Not the same thing as PatternAgent's in-process
# LRU cache (domains/suraksha/agents/pattern_agent.py): that one only survives
# a single process; this one survives across separate `python
# evals/run_evals.py --live` invocations.
_LIVE_CACHE_PATH = _RESULTS_DIR / ".live_cache.json"

# Substrings looked for in an agent's AgentFinding.error to decide whether an
# abstention is worth retrying with backoff, rather than accepted as a
# genuine, non-transient failure. Deliberately loose (substring match, not a
# parsed status code) -- google-genai's ClientError message text is the only
# thing available here, and matching too narrowly risks silently not
# retrying a rate limit phrased slightly differently by a future SDK version.
#
# "TimeoutError" is in this list too, not just the explicit rate-limit
# markers: domains/suraksha/agents/pattern_agent.py's own
# _MODEL_TIMEOUT_SECONDS (4.0s) applies to a single model call, but a server
# that's rate-limiting or congested can take longer than that to actually
# return its 429 -- the client-side asyncio.wait_for cancels first, and the
# resulting AgentFinding.error is a bare "TimeoutError: " (see
# tests/test_pattern_agent.py::test_timeout_yields_unknown), never the 429
# text at all. Without treating that as retryable, exactly the cases this
# retry loop exists for -- rate-limited ones -- never matched the markers
# below and abstained permanently after one attempt.
# 503/UNAVAILABLE ("This model is currently experiencing high demand") is a
# server-side overload, transient by definition -- observed live against the
# Gemini API; it is not a quota error and previously matched none of these, so
# it abstained permanently after one attempt.
_RETRYABLE_ERROR_MARKERS = (
    "429",
    "RESOURCE_EXHAUSTED",
    "rate limit",
    "quota",
    "TimeoutError",
    "503",
    "UNAVAILABLE",
    "high demand",
)


# A signal-aware stand-in for the real pattern agent: keyword markers grouped by
# the same phishing/urgency/impersonation themes the real prompt (see
# domains/suraksha/prompts/pattern.md) asks the model to look for. This is a
# stub, not a classifier worth trusting -- it exists so --mock-llm evals
# exercise real agent disagreement in the aggregator instead of simulating a
# model that is wrong on literally every positive case (which the old
# always-benign stub did).
_MOCK_PHISHING_MARKERS = ["http://", "https://", "kyc", "verify", "click here", "suspended", "expired", "reactivate"]
_MOCK_URGENCY_MARKERS = ["immediately", "urgent", "within 24 hours", "within 1 hour", "within 2 hours", "final notice", "act now"]
_MOCK_IMPERSONATION_MARKERS = [
    "police",
    "cbi",
    "customs",
    "court",
    "enforcement directorate",
    "income tax department",
    "cyber cell",
    "cyber crime",
    "narcotics",
]


def _stable_unit_fraction(text: str) -> float:
    """A deterministic pseudo-random value in [0, 1) derived from a stable hash of
    text. Deliberately NOT Python's builtin hash() -- string hashing is
    randomized per-process (PYTHONHASHSEED) unless explicitly disabled, which
    would make the error-rate flip below different on every CI run instead of
    reproducible.
    """
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return int(digest[:8], 16) / 0xFFFFFFFF


def _mock_classify(text: str) -> tuple[str, list[str]]:
    lowered = text.lower()
    codes = []
    if any(marker in lowered for marker in _MOCK_PHISHING_MARKERS):
        codes.append("P005_SUSPICIOUS_LINK_OR_CONTACT")
    if any(marker in lowered for marker in _MOCK_URGENCY_MARKERS):
        codes.append("P001_URGENCY_PRESSURE")
    if any(marker in lowered for marker in _MOCK_IMPERSONATION_MARKERS):
        codes.append("P002_IMPERSONATES_AUTHORITY")
    signal = "suspicious" if codes else "benign"
    return signal, codes


def _make_mock_pattern_caller(error_rate: float):
    async def caller(system_prompt: str, text: str) -> str:
        signal, codes = _mock_classify(text)
        if _stable_unit_fraction(text) < error_rate:
            # Simulate the stub being wrong on this fraction of cases --
            # deterministic per input, not randomized per run. A flipped
            # answer wouldn't coherently justify itself, so drop the codes too.
            signal = "benign" if signal == "suspicious" else "suspicious"
            codes = []
        confidence = 0.6 if signal == "suspicious" else 0.1
        return json.dumps({"signal": signal, "confidence": confidence, "reason_codes": codes})

    return caller


def _git_sha() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], text=True, stderr=subprocess.DEVNULL
        ).strip()
    except Exception:  # noqa: BLE001 -- git sha is cosmetic; never worth failing an eval run over
        return "unknown"


async def _mock_vision_caller(system_prompt: str, image_bytes: bytes, mime_type: str) -> str:
    # Golden image cases carry their stand-in "extracted text" as PNG_MAGIC +
    # UTF-8-encoded fake image bytes (see core/evals/harness.py::raw_input_for
    # for why the real magic-byte prefix is required) -- strip the prefix and
    # decode the rest, simulating a perfect OCR pass. Deterministic and
    # dependency-free, same reasoning as the mock pattern caller: this measures
    # the normalize-node wiring and downstream fusion, not real vision quality.
    text = image_bytes[len(PNG_MAGIC) :].decode("utf-8")
    return json.dumps({"extracted_text": text, "entities": {}})


def _build_eval_graph(live: bool, mock_error_rate: float) -> Any:
    agents: list[Agent] = [RulesAgent()]
    config = build_domain_config()
    vision_caller = None

    if live:
        if not os.environ.get("MODEL_API_KEY"):
            raise SystemExit("--live requires MODEL_API_KEY to be set")
        agents.append(PatternAgent())
    else:
        agents.append(PatternAgent(model_caller=_make_mock_pattern_caller(mock_error_rate)))
        vision_caller = _mock_vision_caller
        if config.vision_system_prompt is None:
            # Force vision "available" for mock evals even without a real
            # MODEL_API_KEY in this environment -- the mock vision_caller never
            # actually calls out, so there's nothing to be unavailable.
            config = dataclasses.replace(config, vision_system_prompt="mock vision prompt -- never sent anywhere")

    return build_graph(agents, config, vision_caller=vision_caller)


def _case_cache_key(case: dict, model_name: str) -> str:
    # model_name is part of the key so switching MODEL_NAME naturally
    # invalidates -- a cache hit from a different model would be a silent,
    # misleading mix of two models' answers in one table.
    basis = json.dumps(
        {"input": case.get("input"), "kind": case.get("kind", "text"), "model_name": model_name},
        sort_keys=True,
    )
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def _load_live_cache(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _save_live_cache(path: Path, cache: dict[str, dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, indent=2, sort_keys=True), encoding="utf-8")


_NO_ERROR_RECORDED = "(error not recorded -- cache entry predates error recording)"


def _failure_summary(findings: list) -> str | None:
    """"agent: error" for every agent that genuinely failed (not merely
    not-applicable), or None if none did."""
    parts = [f"{f.agent}: {f.error or 'no error string'}" for f in findings if is_failed(f)]
    return "; ".join(parts) if parts else None


def _looks_like_retryable_failure(findings: list) -> bool:
    return any(
        f.signal == "unknown" and f.error and any(marker in f.error for marker in _RETRYABLE_ERROR_MARKERS)
        for f in findings
    )


async def _run_case_live(graph: Any, case: dict, *, max_retries: int, base_backoff: float) -> EvalResult:
    """Like core/evals/harness.py::run_case, but retries with exponential
    backoff when a finding's error looks retryable (see
    _RETRYABLE_ERROR_MARKERS). harness.run_case only returns the final
    EvalResult, not the raw findings a retry decision needs, so this
    reimplements its small amount of graph-invocation glue rather than
    threading a retry policy through the domain-agnostic harness for one
    caller's use.

    latency_ms times only the model call itself (each attempt's own
    graph.ainvoke(), individually -- never the retry loop as a whole);
    backoff_ms accumulates the sleeps between attempts separately, so a p95
    computed from latency_ms alone measures the model, not how long this
    case sat waiting on backoff.
    """
    attempt = 0
    backoff_ms = 0
    while True:
        start = time.perf_counter()
        result = await graph.ainvoke({"raw_input": raw_input_for(case), "money_already_lost": False})
        latency_ms = int((time.perf_counter() - start) * 1000)
        findings = result["findings"]
        if attempt < max_retries and _looks_like_retryable_failure(findings):
            backoff = base_backoff * (2**attempt)
            print(
                f"  retryable failure on case {case['id']!r}, retrying in {backoff:.0f}s "
                f"(attempt {attempt + 1}/{max_retries})",
                file=sys.stderr,
            )
            await asyncio.sleep(backoff)
            backoff_ms += int(backoff * 1000)
            attempt += 1
            continue
        abstained = any(is_failed(f) for f in findings)
        return EvalResult(
            case_id=case["id"],
            category=case["category"],
            true_label=case["label"],
            verdict_level=result["response"]["verdict"]["level"],
            latency_ms=latency_ms,
            abstained=abstained,
            backoff_ms=backoff_ms,
            error=_failure_summary(findings),
            lang=case.get("lang", "en"),
        )


async def _run_live_eval(
    graph: Any,
    cases: list[dict],
    *,
    model_name: str,
    use_cache: bool,
    cache_path: Path,
    delay: float,
    limit: int | None = None,
    max_retries: int = 3,
    base_backoff: float = 5.0,
    retry_abstained: bool = False,
) -> list[EvalResult]:
    """limit caps how many *uncached* cases actually make a live call in this
    invocation -- cached cases are free (already answered) and don't count
    against it. Once the limit is hit, remaining cases are left unprocessed
    entirely rather than included as some kind of placeholder result, so a
    run spread across several days (each with its own --limit under a daily
    quota) can be repeated until the cache covers the full golden set.
    """
    cache = _load_live_cache(cache_path) if use_cache else {}
    results: list[EvalResult] = []
    cache_hits = 0
    live_calls = 0
    for case in cases:
        key = _case_cache_key(case, model_name)
        # A cached *abstention* is a recorded failure, not an answer: with
        # --retry-abstained it is re-called (use once the cause -- bad model
        # name, outage -- is fixed); otherwise it is reported, with its recorded
        # error, rather than silently re-spending quota on the same failure.
        if use_cache and key in cache and not (retry_abstained and cache[key]["abstained"]):
            cached = cache[key]
            results.append(
                EvalResult(
                    case_id=case["id"],
                    category=case["category"],
                    true_label=case["label"],
                    verdict_level=cached["verdict_level"],
                    latency_ms=cached["latency_ms"],
                    abstained=cached["abstained"],
                    error=(cached.get("error") or _NO_ERROR_RECORDED) if cached["abstained"] else None,
                    lang=case.get("lang", "en"),
                )
            )
            cache_hits += 1
            continue

        if limit is not None and live_calls >= limit:
            break

        result = await _run_case_live(graph, case, max_retries=max_retries, base_backoff=base_backoff)
        results.append(result)
        live_calls += 1
        if use_cache:
            cache[key] = {
                "verdict_level": result.verdict_level,
                "latency_ms": result.latency_ms,
                "abstained": result.abstained,
                "error": result.error,
            }
            # Saved after every case, not just at the end -- quota already
            # spent on a case survives a crash or Ctrl-C partway through.
            _save_live_cache(cache_path, cache)
        if delay > 0:
            await asyncio.sleep(delay)

    if use_cache and cache_hits:
        print(f"live cache: {cache_hits}/{len(cases)} case(s) served from {cache_path}, not re-called")
    if limit is not None and len(results) < len(cases):
        remaining = len(cases) - len(results)
        print(
            f"live limit: stopped after {live_calls} new call(s) (--limit {limit}); "
            f"{remaining} case(s) not yet attempted -- re-run (same MODEL_NAME) to continue filling the cache"
        )
    return results


def _to_jsonable(m: Metrics) -> dict:
    return {
        "n": m.n,
        "tp": m.tp,
        "fp": m.fp,
        "fn": m.fn,
        "tn": m.tn,
        "abstained": m.abstained,
        "abstain_rate": m.abstain_rate,
        "precision": m.precision,
        "recall": m.recall,
        "f1": m.f1,
        "weighted_cost": m.weighted_cost,
    }


def _fmt(v: float | None) -> str:
    return f"{v:.2f}" if isinstance(v, float) else "n/a"


def _abstention_causes(results: list[EvalResult]) -> dict[str, int]:
    """Distinct abstention errors -> how many cases hit each, most common first."""
    counts: dict[str, int] = {}
    for r in results:
        if r.abstained:
            key = (r.error or _NO_ERROR_RECORDED)[:300]
            counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def _print_abstention_causes(causes: dict[str, int]) -> None:
    if not causes:
        return
    print("\nabstention causes (distinct errors, grouped and counted):")
    for error, n in causes.items():
        print(f"  {n}x  {error}")


_WIDTHS = [22, 5, 6, 8, 10, 8, 6, 7]


def _print_group_table(first_column: str, groups: dict[str, Metrics], overall: Metrics, order: list[str]) -> None:
    columns = [first_column, "n", "abst", "abst%", "precision", "recall", "f1", "cost"]
    header = "".join(c.ljust(w) for c, w in zip(columns, _WIDTHS))
    print(header)
    print("-" * len(header))
    for name in order:
        m = groups[name]
        row = [
            name,
            str(m.n),
            str(m.abstained),
            _fmt(m.abstain_rate),
            _fmt(m.precision),
            _fmt(m.recall),
            _fmt(m.f1),
            f"{m.weighted_cost:.1f}",
        ]
        print("".join(str(v).ljust(w) for v, w in zip(row, _WIDTHS)))
    print("-" * len(header))
    row = [
        "overall",
        str(overall.n),
        str(overall.abstained),
        _fmt(overall.abstain_rate),
        _fmt(overall.precision),
        _fmt(overall.recall),
        _fmt(overall.f1),
        f"{overall.weighted_cost:.1f}",
    ]
    print("".join(str(v).ljust(w) for v, w in zip(row, _WIDTHS)))


# English first, then the rest alphabetically, so the baseline row is always on top.
def _language_order(by_language: dict[str, Metrics]) -> list[str]:
    return sorted(by_language, key=lambda lang: (lang != "en", lang))


def _print_table(
    overall: Metrics,
    by_category: dict[str, Metrics],
    p95: float,
    fn_rate: float | None,
    *,
    total_backoff_ms: int = 0,
    cases_retried: int = 0,
    by_language: dict[str, Metrics] | None = None,
    language_fn_rates: dict[str, float | None] | None = None,
) -> None:
    _print_group_table("category", by_category, overall, sorted(by_category))
    if by_language and len(by_language) > 1:
        print("\nper language (an aggregate can hide a 0% recall in one of these):")
        _print_group_table("language", by_language, overall, _language_order(by_language))
        if language_fn_rates:
            rates = ", ".join(f"{lang} {_fmt(language_fn_rates[lang])}" for lang in _language_order(by_language))
            print(f"false-negative rate by language: {rates}")
    print()
    print(f"false-negative rate: {_fmt(fn_rate)}  (excludes abstained cases)")
    print(f"p95 latency: {p95:.0f}ms  (model call time only -- excludes retry backoff, see below)")
    if cases_retried:
        print(f"backoff wait: {total_backoff_ms / 1000:.0f}s total across {cases_retried} retried case(s)")
    if overall.abstained:
        print(
            f"\n{overall.abstained}/{overall.n} case(s) abstained (an agent returned signal=\"unknown\") -- "
            "excluded from precision/recall/cost above. A high abstain rate means this run mostly measures "
            "availability, not accuracy -- see column 'abst%' per category before trusting the numbers."
        )


def _markdown_table(
    overall: Metrics,
    by_category: dict[str, Metrics],
    p95: float,
    fn_rate: float | None,
    mode_label: str,
    git_sha: str,
    mock_error_rate: float | None,
    by_language: dict[str, Metrics] | None = None,
    language_fn_rates: dict[str, float | None] | None = None,
) -> str:
    rate_note = f" (error rate {mock_error_rate:.2f})" if mock_error_rate is not None else ""
    summary = (
        f"_Generated by `python evals/run_evals.py --{mode_label}`{rate_note} at commit `{git_sha}`. "
        f"{overall.n} cases, {sum(1 for m in by_category.values())} categories._"
    )
    lines = [
        summary,
        "",
        "| category | n | abstained | precision | recall | f1 | cost |",
        "|---|---|---|---|---|---|---|",
    ]
    for name in sorted(by_category):
        m = by_category[name]
        lines.append(
            f"| {name} | {m.n} | {m.abstained} ({_fmt(m.abstain_rate)}) | {_fmt(m.precision)} | "
            f"{_fmt(m.recall)} | {_fmt(m.f1)} | {m.weighted_cost:.1f} |"
        )
    lines.append(
        f"| **overall** | {overall.n} | {overall.abstained} ({_fmt(overall.abstain_rate)}) | "
        f"{_fmt(overall.precision)} | {_fmt(overall.recall)} | {_fmt(overall.f1)} | {overall.weighted_cost:.1f} |"
    )
    lines.append("")
    lines.append(
        f"False-negative rate: **{_fmt(fn_rate)}** (excludes abstained cases). p95 latency: **{p95:.0f}ms**."
    )
    if by_language and len(by_language) > 1:
        lines += [
            "",
            "Per language (same 175 cases, grouped by the language tag instead of the category):",
            "",
            "| language | n | abstained | precision | recall | f1 | false-negative rate |",
            "|---|---|---|---|---|---|---|",
        ]
        for lang in _language_order(by_language):
            m = by_language[lang]
            fnr = _fmt((language_fn_rates or {}).get(lang))
            lines.append(
                f"| {lang} | {m.n} | {m.abstained} ({_fmt(m.abstain_rate)}) | {_fmt(m.precision)} | "
                f"{_fmt(m.recall)} | {_fmt(m.f1)} | {fnr} |"
            )
    if overall.abstained:
        lines.append(
            f"\n**{overall.abstained}/{overall.n} case(s) abstained** (an agent returned `signal=\"unknown\"` -- "
            "unavailable, timed out, or rate-limited) and are excluded from precision/recall/cost above, not "
            "scored as either a hit or a miss."
        )
    return "\n".join(lines)


def _update_readme(table_markdown: str) -> None:
    if not _README_PATH.exists():
        return
    content = _README_PATH.read_text(encoding="utf-8")
    if _README_MARKER_START not in content or _README_MARKER_END not in content:
        return
    before, rest = content.split(_README_MARKER_START, 1)
    _, after = rest.split(_README_MARKER_END, 1)
    new_content = f"{before}{_README_MARKER_START}\n{table_markdown}\n{_README_MARKER_END}{after}"
    _README_PATH.write_text(new_content, encoding="utf-8")
    print(f"updated {_README_PATH}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Suraksha golden eval set")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--mock-llm", action="store_true", help="deterministic pattern-agent stub (default)")
    mode.add_argument("--live", action="store_true", help="real pattern agent; needs MODEL_API_KEY")
    parser.add_argument("--golden", type=Path, default=_DEFAULT_GOLDEN, help="path to the golden JSONL file")
    parser.add_argument(
        "--baseline", type=Path, default=None, help="fail (exit 1) if false-negative rate rose vs this results JSON"
    )
    parser.add_argument(
        "--out", type=Path, default=None, help="where to write results JSON (default: evals/results/<git-sha>[-live].json)"
    )
    parser.add_argument(
        "--update-readme", action="store_true", help="rewrite the table between the EVAL_TABLE markers in README.md"
    )
    parser.add_argument(
        "--mock-error-rate",
        type=float,
        default=0.1,
        help="fraction of --mock-llm cases the stub deterministically gets wrong, so the eval still "
        "exercises agent disagreement instead of assuming a perfect stand-in (default 0.1; ignored under --live)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.0,
        help="opt-in pause in seconds between --live calls, e.g. to spread a run under a tight rate limit "
        "(default 0, ignored under --mock-llm). Independent of the always-on backoff-on-429 retry.",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="force a fresh --live call for every case instead of reusing evals/results/.live_cache.json "
        "(ignored under --mock-llm)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="only make live calls for the first N uncached cases; cases already in the cache don't count "
        "against N and are still included. Cases beyond the limit are left unattempted this run, not scored "
        "as anything -- re-run (same MODEL_NAME) daily to keep filling the cache under a tight quota "
        "(ignored under --mock-llm)",
    )
    parser.add_argument(
        "--retry-abstained",
        action="store_true",
        help="re-call cached cases that previously abstained (a recorded failure, not an answer) instead of "
        "reporting them from the cache -- use after fixing the cause (ignored under --mock-llm)",
    )
    args = parser.parse_args(argv)
    if not 0.0 <= args.mock_error_rate <= 1.0:
        raise SystemExit("--mock-error-rate must be between 0.0 and 1.0")
    if args.delay < 0.0:
        raise SystemExit("--delay must be >= 0.0")
    if args.limit is not None and args.limit < 1:
        raise SystemExit("--limit must be >= 1")

    cases = load_golden_cases(args.golden)
    graph = _build_eval_graph(live=args.live, mock_error_rate=args.mock_error_rate)
    if args.live:
        model_name = os.environ.get("MODEL_NAME") or DEFAULT_MODEL_NAME  # `or`: blank .env value (bug 9)
        results = asyncio.run(
            _run_live_eval(
                graph,
                cases,
                model_name=model_name,
                use_cache=not args.no_cache,
                cache_path=_LIVE_CACHE_PATH,
                delay=args.delay,
                limit=args.limit,
                retry_abstained=args.retry_abstained,
            )
        )
    else:
        results = asyncio.run(run_eval(graph, cases))

    overall = compute_metrics("overall", results)
    by_category = compute_category_metrics(results)
    by_language = compute_language_metrics(results)
    language_fn_rates = language_false_negative_rates(results)
    p95 = p95_latency_ms(results)
    fn_rate = false_negative_rate(results)
    total_backoff_ms = sum(r.backoff_ms for r in results)
    cases_retried = sum(1 for r in results if r.backoff_ms > 0)

    _print_table(
        overall,
        by_category,
        p95,
        fn_rate,
        total_backoff_ms=total_backoff_ms,
        cases_retried=cases_retried,
        by_language=by_language,
        language_fn_rates=language_fn_rates,
    )
    abstention_causes = _abstention_causes(results)
    _print_abstention_causes(abstention_causes)

    mode_label = "live" if args.live else "mock-llm"
    git_sha = _git_sha()

    if args.update_readme:
        mock_error_rate = None if args.live else args.mock_error_rate
        _update_readme(
            _markdown_table(
                overall, by_category, p95, fn_rate, mode_label, git_sha, mock_error_rate, by_language, language_fn_rates
            )
        )

    payload = {
        "git_sha": git_sha,
        "mode": mode_label,
        "mock_error_rate": None if args.live else args.mock_error_rate,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "n_cases": len(results),
        "overall": _to_jsonable(overall),
        "categories": {name: _to_jsonable(m) for name, m in by_category.items()},
        "languages": {
            lang: {**_to_jsonable(m), "false_negative_rate": language_fn_rates[lang]}
            for lang, m in by_language.items()
        },
        "p95_latency_ms": p95,
        "false_negative_rate": fn_rate,
        # 0 for --mock-llm (no retries there at all). Excluded from
        # p95_latency_ms above by construction -- see EvalResult.backoff_ms.
        "total_backoff_ms": total_backoff_ms,
        "cases_retried": cases_retried,
        # {error string: number of cases}; empty when nothing abstained.
        "abstention_errors": abstention_causes,
    }

    out_path = args.out
    if out_path is None:
        _RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        suffix = "-live" if args.live else ""
        out_path = _RESULTS_DIR / f"{payload['git_sha']}{suffix}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"\nwrote {out_path}")

    if args.baseline is not None:
        baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        baseline_fn_rate = baseline.get("false_negative_rate")
        if baseline_fn_rate is not None and fn_rate is not None and fn_rate > baseline_fn_rate:
            print(
                f"\nFAIL: false-negative rate {fn_rate:.3f} is worse than baseline "
                f"{baseline_fn_rate:.3f} ({args.baseline})"
            )
            return 1
        print(f"\nOK: false-negative rate {_fmt(fn_rate)} did not regress vs baseline {_fmt(baseline_fn_rate)}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

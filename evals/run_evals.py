#!/usr/bin/env python
"""CLI entry point for the eval harness; used by the CI gate (see
docs/suraksha-architecture.md §10).

    python evals/run_evals.py                                    # mock-llm (default)
    python evals/run_evals.py --mock-error-rate 0.2                # noisier stub
    python evals/run_evals.py --live                              # real pattern agent, needs MODEL_API_KEY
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

from core.agents.base import Agent
from core.evals.harness import (
    load_golden_cases,
    run_eval,
)
from core.evals.metrics import (
    Metrics,
    compute_category_metrics,
    compute_metrics,
    false_negative_rate,
    p95_latency_ms,
)
from core.orchestrator.graph import build_graph
from core.vision.extract import PNG_MAGIC
from domains.suraksha.agents.pattern_agent import PatternAgent
from domains.suraksha.agents.rules_agent import RulesAgent
from domains.suraksha.register import build_domain_config

_ROOT = Path(__file__).resolve().parent
_DEFAULT_GOLDEN = _ROOT / "golden" / "suraksha_v1.jsonl"
_RESULTS_DIR = _ROOT / "results"
_README_PATH = _ROOT.parent / "README.md"
_README_MARKER_START = "<!-- EVAL_TABLE_START -->"
_README_MARKER_END = "<!-- EVAL_TABLE_END -->"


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
    # UTF-8-encoded fake image bytes (see core/evals/harness.py::_raw_input_for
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


def _to_jsonable(m: Metrics) -> dict:
    return {
        "n": m.n,
        "tp": m.tp,
        "fp": m.fp,
        "fn": m.fn,
        "tn": m.tn,
        "precision": m.precision,
        "recall": m.recall,
        "f1": m.f1,
        "weighted_cost": m.weighted_cost,
    }


def _fmt(v: float | None) -> str:
    return f"{v:.2f}" if isinstance(v, float) else "n/a"


def _print_table(overall: Metrics, by_category: dict[str, Metrics], p95: float, fn_rate: float | None) -> None:
    widths = [22, 5, 10, 8, 6, 7]
    header = "".join(c.ljust(w) for c, w in zip(["category", "n", "precision", "recall", "f1", "cost"], widths))
    print(header)
    print("-" * len(header))
    for name in sorted(by_category):
        m = by_category[name]
        row = [name, str(m.n), _fmt(m.precision), _fmt(m.recall), _fmt(m.f1), f"{m.weighted_cost:.1f}"]
        print("".join(str(v).ljust(w) for v, w in zip(row, widths)))
    print("-" * len(header))
    row = ["overall", str(overall.n), _fmt(overall.precision), _fmt(overall.recall), _fmt(overall.f1), f"{overall.weighted_cost:.1f}"]
    print("".join(str(v).ljust(w) for v, w in zip(row, widths)))
    print()
    print(f"false-negative rate: {_fmt(fn_rate)}")
    print(f"p95 latency: {p95:.0f}ms")


def _markdown_table(
    overall: Metrics,
    by_category: dict[str, Metrics],
    p95: float,
    fn_rate: float | None,
    mode_label: str,
    git_sha: str,
    mock_error_rate: float | None,
) -> str:
    rate_note = f" (error rate {mock_error_rate:.2f})" if mock_error_rate is not None else ""
    summary = (
        f"_Generated by `python evals/run_evals.py --{mode_label}`{rate_note} at commit `{git_sha}`. "
        f"{overall.n} cases, {sum(1 for m in by_category.values())} categories._"
    )
    lines = [
        summary,
        "",
        "| category | n | precision | recall | f1 | cost |",
        "|---|---|---|---|---|---|",
    ]
    for name in sorted(by_category):
        m = by_category[name]
        lines.append(f"| {name} | {m.n} | {_fmt(m.precision)} | {_fmt(m.recall)} | {_fmt(m.f1)} | {m.weighted_cost:.1f} |")
    lines.append(
        f"| **overall** | {overall.n} | {_fmt(overall.precision)} | {_fmt(overall.recall)} | "
        f"{_fmt(overall.f1)} | {overall.weighted_cost:.1f} |"
    )
    lines.append("")
    lines.append(f"False-negative rate: **{_fmt(fn_rate)}**. p95 latency: **{p95:.0f}ms**.")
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
    args = parser.parse_args(argv)
    if not 0.0 <= args.mock_error_rate <= 1.0:
        raise SystemExit("--mock-error-rate must be between 0.0 and 1.0")

    cases = load_golden_cases(args.golden)
    graph = _build_eval_graph(live=args.live, mock_error_rate=args.mock_error_rate)
    results = asyncio.run(run_eval(graph, cases))

    overall = compute_metrics("overall", results)
    by_category = compute_category_metrics(results)
    p95 = p95_latency_ms(results)
    fn_rate = false_negative_rate(results)

    _print_table(overall, by_category, p95, fn_rate)

    mode_label = "live" if args.live else "mock-llm"
    git_sha = _git_sha()

    if args.update_readme:
        mock_error_rate = None if args.live else args.mock_error_rate
        _update_readme(_markdown_table(overall, by_category, p95, fn_rate, mode_label, git_sha, mock_error_rate))

    payload = {
        "git_sha": git_sha,
        "mode": mode_label,
        "mock_error_rate": None if args.live else args.mock_error_rate,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "n_cases": len(results),
        "overall": _to_jsonable(overall),
        "categories": {name: _to_jsonable(m) for name, m in by_category.items()},
        "p95_latency_ms": p95,
        "false_negative_rate": fn_rate,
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

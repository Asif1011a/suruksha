"""Unit tests for evals/run_evals.py's --live quota-protection additions:
the on-disk cache, the rate-limit sniffing, and the retry/backoff wrapper.
No real graph, no network -- a fake graph object stands in. Backoff/delay
values are kept tiny (real, not mocked) rather than monkeypatching
asyncio.sleep, which would patch the actual shared asyncio module for the
whole process, not just this file.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.agents.base import AgentFinding, Signal
from core.evals.metrics import EvalResult
from evals import run_evals

_TINY_BACKOFF = 0.01

CASE = {"id": "c1", "input": "hello", "kind": "text", "label": "legit", "category": "bank_alert_legit"}


def _finding(agent: str, signal: Signal, error: str | None = None) -> AgentFinding:
    return AgentFinding(agent=agent, signal=signal, confidence=0.0, reasons=[], evidence=[], latency_ms=5, error=error)


def _response(verdict_level: str, findings: list[AgentFinding]) -> dict:
    return {"response": {"verdict": {"level": verdict_level}}, "findings": findings}


def test_case_cache_key_is_deterministic() -> None:
    a = run_evals._case_cache_key(CASE, "gemini-flash-latest")
    b = run_evals._case_cache_key(CASE, "gemini-flash-latest")
    assert a == b


def test_case_cache_key_differs_by_model_name() -> None:
    a = run_evals._case_cache_key(CASE, "gemini-flash-latest")
    b = run_evals._case_cache_key(CASE, "gemini-1.5-flash")
    assert a != b


def test_case_cache_key_differs_by_input() -> None:
    other = {**CASE, "input": "goodbye"}
    assert run_evals._case_cache_key(CASE, "m") != run_evals._case_cache_key(other, "m")


def test_live_cache_round_trips(tmp_path) -> None:
    path = tmp_path / ".live_cache.json"
    assert run_evals._load_live_cache(path) == {}
    run_evals._save_live_cache(path, {"k": {"verdict_level": "SAFE", "latency_ms": 10, "abstained": False}})
    assert run_evals._load_live_cache(path) == {"k": {"verdict_level": "SAFE", "latency_ms": 10, "abstained": False}}


def test_live_cache_load_survives_corrupt_file(tmp_path) -> None:
    path = tmp_path / ".live_cache.json"
    path.write_text("not json", encoding="utf-8")
    assert run_evals._load_live_cache(path) == {}


def test_looks_like_retryable_failure_true_on_429_marker() -> None:
    findings = [_finding("pattern", "unknown", error="ClientError: 429 RESOURCE_EXHAUSTED. Quota exceeded")]
    assert run_evals._looks_like_retryable_failure(findings) is True


def test_looks_like_retryable_failure_true_on_timeout() -> None:
    # A client-side timeout is retryable too: pattern_agent.py's own
    # _MODEL_TIMEOUT_SECONDS applies to a single call, but a rate-limited or
    # congested server can take longer than that to actually return its 429
    # -- the client cancels first, and the resulting error is a bare
    # "TimeoutError: ", never the 429 text. Without this, exactly the cases
    # this retry loop exists for never matched and abstained permanently.
    findings = [_finding("pattern", "unknown", error="TimeoutError: ")]
    assert run_evals._looks_like_retryable_failure(findings) is True


def test_looks_like_retryable_failure_false_on_genuine_parse_failure() -> None:
    findings = [_finding("pattern", "unknown", error="malformed JSON: Expecting value")]
    assert run_evals._looks_like_retryable_failure(findings) is False


def test_looks_like_retryable_failure_false_when_nothing_unknown() -> None:
    findings = [_finding("pattern", "benign")]
    assert run_evals._looks_like_retryable_failure(findings) is False


class _FakeGraph:
    """Returns each element of `responses` in turn from ainvoke(), regardless
    of input -- enough to drive _run_case_live's retry loop deterministically.
    """

    def __init__(self, responses: list[dict]) -> None:
        self._responses = list(responses)
        self.call_count = 0

    async def ainvoke(self, state: dict) -> dict:
        self.call_count += 1
        return self._responses.pop(0)


@pytest.mark.asyncio
async def test_run_case_live_retries_on_rate_limit_then_succeeds() -> None:
    rate_limited = _response("CAUTION", [_finding("pattern", "unknown", error="429 RESOURCE_EXHAUSTED")])
    success = _response("SAFE", [_finding("pattern", "benign")])
    graph = _FakeGraph([rate_limited, success])

    result = await run_evals._run_case_live(graph, CASE, max_retries=3, base_backoff=_TINY_BACKOFF)

    assert graph.call_count == 2
    assert result.verdict_level == "SAFE"
    assert result.abstained is False
    assert result.backoff_ms == int(_TINY_BACKOFF * 1000)  # one retry -> one backoff sleep counted


@pytest.mark.asyncio
async def test_run_case_live_retries_on_timeout_then_succeeds() -> None:
    # The scenario this whole fix is for: pattern_agent.py's own
    # _MODEL_TIMEOUT_SECONDS fired before a rate-limited/congested server
    # returned its 429, so the error is a bare timeout -- previously not
    # retried at all (see test_looks_like_retryable_failure_true_on_timeout).
    timed_out = _response("CAUTION", [_finding("pattern", "unknown", error="TimeoutError: ")])
    success = _response("SAFE", [_finding("pattern", "benign")])
    graph = _FakeGraph([timed_out, success])

    result = await run_evals._run_case_live(graph, CASE, max_retries=3, base_backoff=_TINY_BACKOFF)

    assert graph.call_count == 2
    assert result.verdict_level == "SAFE"
    assert result.abstained is False


@pytest.mark.asyncio
async def test_run_case_live_stops_retrying_at_max_retries() -> None:
    rate_limited = _response("CAUTION", [_finding("pattern", "unknown", error="429 RESOURCE_EXHAUSTED")])
    graph = _FakeGraph([rate_limited, rate_limited, rate_limited])  # max_retries=2 -> 1 initial + 2 retries = 3 calls

    result = await run_evals._run_case_live(graph, CASE, max_retries=2, base_backoff=_TINY_BACKOFF)

    assert graph.call_count == 3
    assert result.abstained is True
    # Two retries -> two backoff sleeps: base*2**0 + base*2**1 = 3*base.
    assert result.backoff_ms == int(_TINY_BACKOFF * 1000) + int(_TINY_BACKOFF * 2 * 1000)


@pytest.mark.asyncio
async def test_run_case_live_no_retry_means_zero_backoff() -> None:
    success = _response("SAFE", [_finding("pattern", "benign")])
    graph = _FakeGraph([success])

    result = await run_evals._run_case_live(graph, CASE, max_retries=3, base_backoff=_TINY_BACKOFF)

    assert result.backoff_ms == 0


@pytest.mark.asyncio
async def test_run_case_live_does_not_retry_genuine_parse_failure() -> None:
    malformed = _response("CAUTION", [_finding("pattern", "unknown", error="malformed JSON: Expecting value")])
    graph = _FakeGraph([malformed])

    result = await run_evals._run_case_live(graph, CASE, max_retries=3, base_backoff=_TINY_BACKOFF)

    assert graph.call_count == 1  # no retry -- not a retryable-shaped error
    assert result.abstained is True
    assert result.backoff_ms == 0


@pytest.mark.asyncio
async def test_run_live_eval_uses_cache_on_second_call(tmp_path) -> None:
    cache_path = tmp_path / ".live_cache.json"
    success = _response("SAFE", [_finding("pattern", "benign")])

    graph = _FakeGraph([success])
    results1 = await run_evals._run_live_eval(
        graph, [CASE], model_name="m", use_cache=True, cache_path=cache_path, delay=0.0
    )
    assert graph.call_count == 1
    assert results1[0].verdict_level == "SAFE"
    assert json.loads(cache_path.read_text(encoding="utf-8"))

    # Second run: a graph with no queued responses at all -- if the cache
    # weren't hit, ainvoke() would raise IndexError popping an empty list.
    graph2 = _FakeGraph([])
    results2 = await run_evals._run_live_eval(
        graph2, [CASE], model_name="m", use_cache=True, cache_path=cache_path, delay=0.0
    )
    assert graph2.call_count == 0
    assert results2[0].verdict_level == "SAFE"


@pytest.mark.asyncio
async def test_run_live_eval_no_cache_forces_fresh_call(tmp_path) -> None:
    cache_path = tmp_path / ".live_cache.json"
    success = _response("SAFE", [_finding("pattern", "benign")])

    graph = _FakeGraph([success])
    await run_evals._run_live_eval(graph, [CASE], model_name="m", use_cache=True, cache_path=cache_path, delay=0.0)

    graph2 = _FakeGraph([success])
    results = await run_evals._run_live_eval(
        graph2, [CASE], model_name="m", use_cache=False, cache_path=cache_path, delay=0.0
    )
    assert graph2.call_count == 1
    assert results[0].verdict_level == "SAFE"


@pytest.mark.asyncio
async def test_run_live_eval_different_model_name_is_a_cache_miss(tmp_path) -> None:
    cache_path = tmp_path / ".live_cache.json"
    success = _response("SAFE", [_finding("pattern", "benign")])

    graph = _FakeGraph([success])
    await run_evals._run_live_eval(graph, [CASE], model_name="model-a", use_cache=True, cache_path=cache_path, delay=0.0)

    graph2 = _FakeGraph([success])
    results = await run_evals._run_live_eval(
        graph2, [CASE], model_name="model-b", use_cache=True, cache_path=cache_path, delay=0.0
    )
    assert graph2.call_count == 1  # different model -- must not reuse model-a's cached answer
    assert results[0].verdict_level == "SAFE"


def _case(case_id: str) -> dict:
    # input must differ per case too -- _case_cache_key hashes on input, not
    # id, so same-input cases would collide into one cache entry.
    return {**CASE, "id": case_id, "input": f"hello {case_id}"}


@pytest.mark.asyncio
async def test_run_live_eval_limit_caps_new_calls(tmp_path) -> None:
    cache_path = tmp_path / ".live_cache.json"
    cases = [_case("c1"), _case("c2"), _case("c3")]
    success = _response("SAFE", [_finding("pattern", "benign")])
    graph = _FakeGraph([success])  # only one queued response -- a second call would raise

    results = await run_evals._run_live_eval(
        graph, cases, model_name="m", use_cache=True, cache_path=cache_path, delay=0.0, limit=1
    )

    assert graph.call_count == 1
    assert [r.case_id for r in results] == ["c1"]  # c2, c3 left unattempted this run


@pytest.mark.asyncio
async def test_run_live_eval_limit_does_not_count_cache_hits(tmp_path) -> None:
    cache_path = tmp_path / ".live_cache.json"
    cases = [_case("c1"), _case("c2"), _case("c3")]
    success = _response("SAFE", [_finding("pattern", "benign")])

    # Prime the cache for c1 only.
    graph1 = _FakeGraph([success])
    await run_evals._run_live_eval(graph1, [_case("c1")], model_name="m", use_cache=True, cache_path=cache_path, delay=0.0)

    # limit=1 with c1 already cached: c1 is free (cache hit), c2 is the one
    # new call allowed, c3 stays unattempted.
    graph2 = _FakeGraph([success])
    results = await run_evals._run_live_eval(
        graph2, cases, model_name="m", use_cache=True, cache_path=cache_path, delay=0.0, limit=1
    )

    assert graph2.call_count == 1
    assert [r.case_id for r in results] == ["c1", "c2"]


@pytest.mark.asyncio
async def test_run_live_eval_no_limit_processes_everything(tmp_path) -> None:
    cache_path = tmp_path / ".live_cache.json"
    cases = [_case("c1"), _case("c2")]
    success = _response("SAFE", [_finding("pattern", "benign")])
    graph = _FakeGraph([success, success])

    results = await run_evals._run_live_eval(
        graph, cases, model_name="m", use_cache=True, cache_path=cache_path, delay=0.0, limit=None
    )

    assert graph.call_count == 2
    assert [r.case_id for r in results] == ["c1", "c2"]


# --- abstention errors are recorded, cached, grouped and counted -------------

_404 = "ClientError: 404 NOT_FOUND. models/gemini-1.5-flash is not found"


def test_looks_like_retryable_failure_true_on_503_overload() -> None:
    # Observed live: "503 UNAVAILABLE ... experiencing high demand" -- transient
    # server overload, not quota; it matched no marker and abstained permanently.
    findings = [_finding("pattern", "unknown", error="ServerError 503 UNAVAILABLE. high demand")]
    assert run_evals._looks_like_retryable_failure(findings) is True


@pytest.mark.asyncio
async def test_run_case_live_records_the_error_on_abstention() -> None:
    graph = _FakeGraph([_response("CAUTION", [_finding("pattern", "unknown", error=_404)])])
    result = await run_evals._run_case_live(graph, CASE, max_retries=3, base_backoff=_TINY_BACKOFF)
    assert graph.call_count == 1  # a 404 is permanent: not retried
    assert result.abstained is True
    assert result.error == f"pattern: {_404}"


@pytest.mark.asyncio
async def test_run_case_live_answered_case_has_no_error() -> None:
    graph = _FakeGraph([_response("SAFE", [_finding("pattern", "benign")])])
    result = await run_evals._run_case_live(graph, CASE, max_retries=3, base_backoff=_TINY_BACKOFF)
    assert result.error is None


@pytest.mark.asyncio
async def test_not_applicable_finding_is_not_an_abstention() -> None:
    # The RAG verification agent declaring itself not-applicable is not a failure.
    na = _finding("verification", "unknown", error="not_applicable:no_grounding")
    graph = _FakeGraph([_response("SAFE", [_finding("pattern", "benign"), na])])
    result = await run_evals._run_case_live(graph, CASE, max_retries=3, base_backoff=_TINY_BACKOFF)
    assert result.abstained is False
    assert result.error is None


@pytest.mark.asyncio
async def test_cache_entry_records_error_and_it_survives_a_rerun(tmp_path) -> None:
    cache_path = tmp_path / ".live_cache.json"
    graph = _FakeGraph([_response("CAUTION", [_finding("pattern", "unknown", error=_404)])])
    await run_evals._run_live_eval(graph, [CASE], model_name="m", use_cache=True, cache_path=cache_path, delay=0.0)

    entry = next(iter(json.loads(cache_path.read_text(encoding="utf-8")).values()))
    assert entry["abstained"] is True
    assert entry["error"] == f"pattern: {_404}"

    # Re-run with a graph that would raise if called: served from cache, error intact.
    results = await run_evals._run_live_eval(
        _FakeGraph([]), [CASE], model_name="m", use_cache=True, cache_path=cache_path, delay=0.0
    )
    assert results[0].abstained is True
    assert results[0].error == f"pattern: {_404}"


@pytest.mark.asyncio
async def test_old_cache_entry_without_an_error_is_reported_as_such(tmp_path) -> None:
    cache_path = tmp_path / ".live_cache.json"
    key = run_evals._case_cache_key(CASE, "m")
    run_evals._save_live_cache(
        cache_path, {key: {"verdict_level": "CAUTION", "latency_ms": 4010, "abstained": True}}  # pre-fix format
    )
    results = await run_evals._run_live_eval(
        _FakeGraph([]), [CASE], model_name="m", use_cache=True, cache_path=cache_path, delay=0.0
    )
    assert results[0].error == run_evals._NO_ERROR_RECORDED


@pytest.mark.asyncio
async def test_retry_abstained_recalls_a_cached_failure_but_not_a_cached_answer(tmp_path) -> None:
    cache_path = tmp_path / ".live_cache.json"
    cases = [_case("fail"), _case("ok")]
    first = _FakeGraph(
        [
            _response("CAUTION", [_finding("pattern", "unknown", error=_404)]),
            _response("SAFE", [_finding("pattern", "benign")]),
        ]
    )
    await run_evals._run_live_eval(first, cases, model_name="m", use_cache=True, cache_path=cache_path, delay=0.0)

    # The cause is fixed: only the abstained case is re-called (one queued response).
    second = _FakeGraph([_response("SCAM", [_finding("pattern", "malicious")])])
    results = await run_evals._run_live_eval(
        second, cases, model_name="m", use_cache=True, cache_path=cache_path, delay=0.0, retry_abstained=True
    )
    assert second.call_count == 1
    assert [r.verdict_level for r in results] == ["SCAM", "SAFE"]
    assert results[0].abstained is False


def test_abstention_causes_are_grouped_and_counted_most_common_first() -> None:
    def res(cid: str, abstained: bool, error: str | None) -> EvalResult:
        return EvalResult(case_id=cid, category="c", true_label="scam", verdict_level="CAUTION",
                          latency_ms=1, abstained=abstained, error=error)

    causes = run_evals._abstention_causes(
        [res("1", True, "pattern: A"), res("2", True, "pattern: B"), res("3", True, "pattern: A"),
         res("4", False, None), res("5", True, None)]
    )
    # most common first; ties alphabetical
    assert list(causes.items()) == [("pattern: A", 2), (run_evals._NO_ERROR_RECORDED, 1), ("pattern: B", 1)]


def test_abstention_causes_print_after_the_table(capsys) -> None:
    run_evals._print_abstention_causes({"pattern: ClientError: 404": 10})
    out = capsys.readouterr().out
    assert "abstention causes" in out
    assert "10x  pattern: ClientError: 404" in out
    run_evals._print_abstention_causes({})
    assert capsys.readouterr().out == ""

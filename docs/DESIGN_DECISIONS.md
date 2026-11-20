# Design decisions

Nineteen decisions that shaped this system, each with what was chosen, what the
alternatives were, and why the alternative was rejected. Every reference below is to
real code, a real commit, or a real number produced by running this repo — nothing
here is a general principle stated in the abstract.

---

## 1. Deterministic rules engine before any LLM, and why the rules agent stays LLM-free

**Chosen:** `core/rules/engine.py` evaluates a YAML rulepack
(`domains/suraksha/rulepacks/*.yaml`) with zero LLM calls — `RulesAgent`
(`domains/suraksha/agents/rules_agent.py`) is the first agent in the system (commit
`1a2fc27`, M0) and remains model-free through every later milestone.

**Alternative:** classify everything with an LLM from the start, or have an LLM
generate/evaluate the rules.

**Why rejected:** the highest-confidence scam patterns in this domain — "enter your
PIN to receive a refund" (`R001_PIN_TO_RECEIVE`), a request to install AnyDesk/
TeamViewer (`R002_SCREEN_SHARE`), a caller claiming to be police/CBI/customs
(`R004_DIGITAL_ARREST`) — are structurally regular enough that a regex can catch
them with zero hallucination risk, zero latency variance, and zero marginal cost.
These three rules run at `severity: critical`, `confidence: 1.0/0.97/0.98`, and feed
directly into the aggregator's critical-rule override (decision 3) — a guarantee
that would be meaningless if the "rule" were itself an LLM call with its own failure
modes. `docs/CLAUDE.md`'s working-style rule ("prefer deterministic code over an LLM
call wherever it is possible — speed, cost, explainability, and zero hallucination
all favour it") isn't aspirational here; the mock-llm eval's p95 latency across all
135 golden cases is 63ms, and every rules-only path in that number is near-instant.

---

## 2. Aggregation as arithmetic rather than an LLM judging other agents' findings

**Chosen:** `core/orchestrator/aggregator.py::aggregate()` fuses findings with fixed
arithmetic — per-agent weights (`rules: 0.5, pattern: 0.3, verification: 0.2`),
`signal_value × confidence × weight`, normalized by the summed weight of agents that
actually participated.

**Alternative:** feed all agents' findings to an LLM and ask it to decide the final
verdict.

**Why rejected:** an LLM-judge step would make the *final* verdict — the one thing
users act on — non-reproducible: the same set of findings could fuse differently on
a different call, with no way to audit why. The aggregator's own docstring names this
directly as one of three defensible decisions kept "exactly as specified." Concretely,
this is also what made two real bugs debuggable with a clean mathematical argument
instead of prompt archaeology: `d9e39d3` (a lone rules finding could never
mathematically cross the CAUTION threshold before normalizing by participating
weight — `0.5 × 0.5 × 0.75 = 0.1875` for a real R007 case, provably below `0.35`) and
`064b83c` (`BENIGN_WEIGHT_MULTIPLIER`, decision 6). Neither fix would have been
provable, only "seemed to help," if fusion were itself a model call.

---

## 3. Critical-rule override — the LLM can raise suspicion but never clear it

**Chosen:** `aggregate()`'s first check: if any `rules` finding is `signal="malicious"`
at `confidence >= 0.95`, the verdict is `SCAM`/`1.0` immediately — no weighted fusion
runs, no other agent's finding is consulted at all.

**Alternative:** let critical rules contribute a large weight into the same fusion
as everything else, rather than short-circuiting.

**Why rejected:** R001/R002/R004 are deliberately narrow, `\b`-anchored, high-precision
patterns (decision 11 covers how narrow). If a confidently-benign pattern-agent read
could dilute a fired critical rule through weighted averaging, an adversarially-phrased
message that trips R001 but *also* reads as benign to an LLM could slip below the
SCAM threshold — exactly the failure mode a fraud-protection tool cannot afford.
`docs/CLAUDE.md`'s rule 4 states this as absolute: "a fired critical rule cannot be
overruled by any model." The result is a bounded worst case (decision 13c): for this
narrow but high-stakes set of patterns, the system's answer is never worse than what
the rule alone determines, regardless of what any LLM in the pipeline thinks.

---

## 4. Failure biasing toward CAUTION, and the asymmetry-of-harm reasoning

**Chosen:** if any agent returns `signal="unknown"`, the verdict floors at `CAUTION`,
never `SAFE` — independent of what the other agents' scores would otherwise produce.

**Alternative:** treat a failed/unavailable agent as simply absent from fusion, i.e.
fall back to whatever the remaining agents say (potentially `SAFE`, if rules alone
says so).

**Why rejected:** the entire reason to run multiple agents is that a rules-only pass
misses cases the pattern agent catches — before the unanimous-suspicion floor
(decision 5), `kyc_phishing` scored **0% recall** under mock evaluation precisely
because rules alone weren't enough. If the pattern agent silently fails and the system
quietly falls back to "whatever rules alone says," a user gets a false sense that the
full pipeline ran when it didn't. A `CAUTION` floor means "I couldn't fully check
this" instead of a possibly-wrong `SAFE`. The same asymmetry is encoded numerically
in `core/evals/metrics.py::FN_WEIGHT = 5.0` — a missed scam is scored five times worse
than a false alarm, because a missed scam costs someone their savings and a false
alarm costs a moment of annoyance. Commit `b0711be` closed the one honesty gap this
left: a `CAUTION`-via-unknown-floor used to render the same "some red flags were
found" copy as a genuine detection; it now says "couldn't fully check this" instead,
so the floor doesn't read as an unexplained accusation.

---

## 5. Unanimous-suspicion floor as a safety property rather than a tuned threshold

**Chosen:** a second floor, checked after the unknown-floor and before weighted
fusion: if every participating (non-`unknown`) agent independently returns
`suspicious` or `malicious`, the verdict floors at `CAUTION` regardless of what the
weighted score computes to.

**Alternative:** lower the global `CAUTION_SCORE_THRESHOLD` (`0.35`) until the
under-scoring cases cross it.

**Why rejected:** commit `678d54b` has the exact numbers that make this concrete.
`kyc_phishing`'s typical case — rules `suspicious/0.75` + pattern `suspicious/0.6`,
both agents independently agreeing something is wrong — scored `0.346875`, missing
the `0.35` cutoff by `0.003125`. Nudging the global threshold down by `0.02` would
have "fixed" this one category, but that's curve-fitting to a specific eval failure:
the same nudge lowers the bar for every other case in the system too, including ones
where a genuinely borderline score should stay `SAFE`. The unanimous floor is instead
a structural claim, not a number: two independent agents agreeing on suspicion is
itself evidence, regardless of the raw arithmetic. It's verified as a property, not a
threshold match — a test asserts two *low-confidence* suspicious findings (weighted
score `0.025`) still floor at `CAUTION`, while one suspicious + one benign (not
unanimous) correctly falls through to normal fusion and stays `SAFE`. The real-world
effect: `kyc_phishing` recall `0.00 → 0.96`, overall false-negative rate `0.51 → 0.06`,
with zero new false positives across all 48 legit cases.

---

## 6. Benign findings at reduced weight so they moderate but cannot suppress

**Chosen:** `BENIGN_WEIGHT_MULTIPLIER = 0.3` discounts a benign finding's *weight*
(not its confidence) before it enters either side of the weighted-fusion fraction.

**Alternative:** leave benign findings at full weight — what the system did before
commit `064b83c`.

**Why rejected:** a benign finding's numerator contribution is already `0`
(`signal_value("benign") == 0`), but before this fix its *full weight still counted
toward the denominator* — so a confidently-benign pattern-agent read could dilute a
genuinely suspicious rules finding down past the `CAUTION` floor. That's backwards
given the same asymmetry behind `FN_WEIGHT=5.0`: a false "all clear" is worse than an
over-cautious flag. The fix doesn't zero benign findings out entirely — an agent that
actively disagrees is still informative, so it keeps 30% of its weight and still
moderates the score. It just can no longer single-handedly cancel out suspicion
another agent raised. Tests confirm both directions: one suspicious(`0.9`) + one
benign now correctly yields `CAUTION` where it previously diluted to `SAFE`; an
all-benign case is unchanged (the multiplier moderates *other* signal, it doesn't
manufacture suspicion from nothing).

---

## 7. Reporting channels hardcoded and never model-generated

**Chosen:** `domains/suraksha/constants.py::OFFICIAL_CHANNELS` is the only source for
any phone number or URL in any output. `core/guardrails/output_validator.py` checks
every `phone`/`url` value in the assembled response *structurally* — by key against
the allowlist, not by regexing the text — and if anything fails, the entire response
is discarded for a hand-written `STATIC_FALLBACK_RESPONSE` that cannot itself fail
validation.

**Alternative:** instruct the model, via its prompt, to cite the correct helpline
(e.g. "always recommend calling 1930"), or template a response string with an
agent-supplied number.

**Why rejected:** this is the one failure mode this project treats as zero-tolerance.
Every LLM hallucinates at some non-zero rate; a hallucinated phone number in a
fraud-reporting tool could send a victim toward a scammer's own number, which is the
single worst possible outcome this project could produce. A prompt instruction is
*advisory* — the model can still deviate under adversarial pressure or a bad day, and
nothing downstream would catch it. Checking structurally after generation makes this
a *guarantee*, not a probability: it does not matter what the model outputs, only
what's actually present in `OFFICIAL_CHANNELS` can reach the user. Commit `fa98f5a`'s
tests confirm this concretely — an injected phone number and an injected URL are both
caught and trigger the fallback, not a warning.

---

## 8. `core/` vs `domains/` boundary, enforced by a test rather than by discipline

**Chosen:** `tests/test_architecture_boundary.py` walks the AST of every file under
`core/` and asserts none of them import anything from `domains`, parametrized per
file so a violation names the exact file that broke it, not just "something in
`core/`."

**Alternative:** document the rule in `docs/CLAUDE.md` (which it also is) and rely on
code review to catch violations.

**Why rejected:** a documented convention doesn't fail CI and doesn't scale across
sessions — it's only as good as whoever happens to notice during review. This project
is built almost entirely through iterative AI-assisted sessions with no persistent
human reviewer checking every diff; a rule that depends on someone remembering it is
exactly the kind of rule that erodes first. An automated, per-file test means a
`core/`→`domains/` import breaks the build immediately, with the exact offending file
in the pytest output, not a debugging session later. `core/`'s domain-agnosticism is
the whole basis for reusing this architecture on a future non-fraud vertical
(`docs/CLAUDE.md`'s own sanity check: "could a legal-assistant or medical-triage
vertical be built by adding only a new folder under `domains/`?") — a boundary that
can silently erode isn't actually a boundary.

---

## 9. Registration-time agent selection distinguishing "not configured" from "failed at runtime"

**Chosen:** `domains/suraksha/register.py::select_agents()` checks `MODEL_API_KEY`/
`SURAKSHA_OFFLINE` *before* the graph is built. If unavailable, `PatternAgent` is
never added to the agent list — never registered, never run, never contributes an
`unknown` finding at all. A later *runtime* failure of an agent that *was* registered
(timeout, malformed response) is unchanged and still floors at `CAUTION`.

**Alternative:** always register every agent regardless of configuration, and let an
unconfigured one fail into `unknown` the same way a runtime failure would.

**Why rejected:** commit `1125dd9` names the exact problem this conflates: "this
system isn't fully configured" and "this system is configured but something just
broke" are very different situations that both looked identical under the old
behavior — every single check on an unconfigured system silently degraded to
`CAUTION`, including for obviously benign messages, because the agent was registered
and then failed on every call. The distinction is made observable at every layer, not
just internally consistent: `select_agents()` logs at `WARNING` (visible with no
logging config), `GET /healthz` reports `active_agents` and `degraded_reason`, and
every response carries `checks_run` so a rules-only verdict is never presented as if
the full pipeline ran. Commit `f8cd78d` later extended the same principle one level
deeper: a *present* `MODEL_API_KEY` pointing at a retired/misspelled `MODEL_NAME`
(exactly what happened when `gemini-1.5-flash` was retired out from under this
project) is now caught by a live startup check too, rather than registering an agent
that would 404 on every request forever.

---

## 10. Vision as an input adapter rather than an agent

**Chosen:** `core/vision/extract.py::extract()` runs inside the `normalize` node,
*before* the agent fan-out, converting image bytes to `extracted_text` that then
flows through the existing text-based agents unchanged. It has no `run(state)`, is
never registered in `core/agents/registry.py`, and is not an `Agent` subclass.

**Alternative:** a `VisionAgent` implementing the `Agent` interface, contributing its
own `AgentFinding` for the aggregator to fuse alongside rules/pattern.

**Why rejected:** vision's job is categorically different from what an agent does —
it produces *input* for the components that judge fraud risk, not a fraud-risk
judgment itself. Making it a peer agent would force it to either fabricate a
suspicion signal it has no real basis for (an OCR-style module reading a screenshot
isn't judging fraud, it's transcribing), or use its "signal" as a proxy for whether
extraction succeeded — conflating two orthogonal concerns (image readability vs.
message fraud-risk) into one `AgentFinding`. Instead, a vision failure reuses the
*existing* failure-biases-toward-caution mechanism (decision 4) with a
domain-specific reason code (`V001_IMAGE_UNREADABLE`), floored at `CAUTION` exactly
like any other failed agent — no new aggregator special-case needed. The module's own
docstring states this directly: "This is an input adapter... not an Agent — it has no
`run(state)` and is never registered."

---

## 11. Why `text_contains_any` has no anchoring validator (deliberate non-decision)

**Chosen:** `core/rules/engine.py`'s load-time validator (`_check_alternation_anchoring`)
rejects short (<4 char), unanchored regex alternation branches for `text_matches`
rules — the exact bug class that caused `R004_DIGITAL_ARREST`'s original false
positives on ordinary delivery/payment SMS (an unanchored `"ed"` matched inside
"shipped", "confirmed"). `text_contains_any` gets **no equivalent validator**.

**Alternative:** build a matching structural validator for `text_contains_any` too.

**Why not built — genuinely not an oversight:** `text_contains_any` is a flat list of
literal substrings with no regex/alternation syntax to parse in the first place —
there is no structural "anchor" concept for a validator to check, unlike
`text_matches`'s `\b(...)\b` idiom, which is a parseable pattern. `R002_SCREEN_SHARE`
is the live example of the actual mitigation: `["anydesk", "teamviewer",
"quicksupport", "screen share"]` — every entry is either a proper-noun brand name or
a two-word phrase, chosen specifically to have near-zero collision risk with ordinary
English, rather than relying on any anchor. `docs/CLAUDE.md` documents this
explicitly rather than leaving it implicit: safety here comes from picking
distinctive multi-word strings and from `tests/test_hard_negatives.py`, which is the
actual backstop against any `text_contains_any` collision — an empirical check, not
a structural one, because a structural one doesn't exist to write.

---

## 12. Abstention as a separate eval bucket rather than counted as a classification

**Chosen:** `core/evals/metrics.py::EvalResult.abstained` (`True` iff any agent
returned `signal="unknown"` for that case) excludes the case entirely from
precision/recall/f1/weighted-cost, reporting abstained count and rate separately per
category instead.

**Alternative:** the scoring in place before this — count a `CAUTION`-via-floor
verdict as a "flagged"/positive prediction, the same as a genuine `SCAM`/`CAUTION`
classification.

**Why rejected:** this is the bug that motivated the fix, not a hypothetical. A live
eval run against a rate-limited free-tier API key (`evals/results/bb2793a-live.json`)
produced **p95 latency 4020ms and a 100% false-positive rate on all three legit
categories**, while showing a **perfect 1.00/1.00 on all three scam categories in the
same run**. Root cause: the pattern agent was hitting client-side timeouts before the
model ever classified anything, floored to `CAUTION` by the aggregator's fail-safe —
which happened to *coincidentally match* scam ground truth (making a completely dead
classifier look perfect) while being *genuinely wrong* on every legit case (same
floor, opposite ground truth). Scoring an abstention as a real prediction meant the
eval literally could not distinguish "the model is excellent" from "the model never
ran at all." Commit `b9472c9` fixed the scoring; the cache from that exact incident
(4 of 15 cached entries abstained, latencies clustered at `4008–4020ms`, the client
timeout wall) is still sitting in the repo as direct forensic evidence.

---

## 13. Why this system exists when a general-purpose chatbot can classify a scam message

**Said plainly first:** a frontier general-purpose model is very likely *better* than
this system's own pattern agent at recognizing a genuinely novel scam phrasing it has
never seen a rule or a fine-tuned pattern for. That is not a weakness of this design
— it is exactly *why* the pattern agent (an LLM) exists in this pipeline at all,
rather than shipping rules alone. This project is not claiming to out-classify a
frontier model. It is claiming something a bare chatbot session structurally cannot
provide, no matter how capable the underlying model is:

**(a) The channel allowlist is an architectural guarantee, not a prompt instruction.**
Ask a general chatbot "what number should I call," and even a prompt that says
"always cite 1930" is advisory — the model can still deviate, and nothing downstream
checks its output. Here, `core/guardrails/output_validator.py` structurally verifies
every phone/URL against `OFFICIAL_CHANNELS` *after* generation and discards the whole
response if anything doesn't match (decision 7). The difference is "I asked it to
always cite 1930" versus "the number in front of the user is provably from an
allowlist, checked every single time" — one is a hope, the other is code.

**(b) A bounded worst case from rules overriding models, not the reverse.** In a bare
chatbot session, if the model has an off day — temperature variance, an adversarial
phrasing, a genuine capability gap — and calls a real PIN-harvesting scam "probably
fine," that verdict *is* the answer; there's no floor under it. Here, the critical-rule
override (decision 3) means the highest-confidence, narrowest patterns (R001/R002/R004)
can never be softened by any model in the pipeline, only ever have *more* suspicion
added on top. The system's worst case for those patterns is bounded by code, not by
how a model happened to respond that day.

**(c) Honest degradation instead of a confident wrong answer.** A bare chatbot query
either answers or the request just fails — there's no structured signal
distinguishing "I checked this and it's fine" from "I couldn't actually check this."
Here, the unavailable-at-startup/failed-at-runtime distinction (decision 9) plus
failure-biases-toward-caution (decision 4) mean a degraded system *says so*:
`checks_run`, `/healthz`'s `degraded_reason`, and `CAUTION` verdicts that explain
*why* ("couldn't fully check this," not an unexplained accusation) rather than either
a silent `SAFE` or a raw error.

**(d) Measurable per-category accuracy instead of a vibe.** A chatbot's accuracy on
*your specific* fraud patterns — UPI PIN harvesting, digital-arrest scams, KYC
phishing against Indian banking conventions — is never measured anywhere; you'd be
trusting general capability with no number behind it. Here, `R001`'s recall on the
`upi_pin` category is a tracked, improvable number (`0.50 → 0.90` after commit
`3cec25d` expanded its verb coverage, with the three remaining misses individually
identified — two exceed the 40-character action-word window, one is Hindi-only
phrasing with no matched verb), against a 135-case golden set with zero false
positives across all three legit categories in the current mock baseline. That's a
number you can point to, defend, and improve — not an anecdote about a model
"seeming pretty good" at this.

**Net:** the parts of this system that must never fail — channel routing, the
worst-case bound on high-confidence scams, honest failure — are code, not prompt.
The parts that genuinely benefit from real intelligence — novel phrasing, and
(once M6 lands) checking a specific claim against retrieved regulatory guidance — are
delegated to the best available model, with its mistakes bounded by the rules layer
above it and measured by the eval harness below it, rather than trusted blindly.

---

## 14. A non-rules-agent suspicion floor, because `BENIGN_WEIGHT_MULTIPLIER` alone can't guarantee what it claims to

**Chosen:** a third floor in `aggregate()`, checked after the unanimous-suspicion
floor and before weighted fusion: if any non-`rules` agent (`pattern`, and later
`verification`) reports `suspicious` or `malicious` at confidence `>= 0.75`, the
verdict floors at `CAUTION` — even if the `rules` agent disagrees with `benign`.

**The gap:** a live message (a subscription-renewal message with a suspicious link
and manipulative framing) was classified `suspicious`/`0.85` by the pattern agent,
`benign`/`1.0` by the rules agent (no known pattern matched — correctly; nothing
here resembles `R001`/`R002`/`R004`/`R007`), and the fused verdict was `SAFE`. Working
the arithmetic showed this isn't a borderline miss the way decision 5's `kyc_phishing`
case was — it's structural. `rules: benign` costs `0.5 × BENIGN_WEIGHT_MULTIPLIER`
(`0.15`) of weight but still counts toward the denominator; `pattern`'s weight is
`0.3`. At `pattern` confidence `1.0` — the mathematical maximum — the score is
`(0.3 × 0.5 × 1.0) / (0.3 + 0.15) = 0.333`, still under the `0.35 CAUTION` threshold.
**No confidence value the pattern agent could ever report crosses this line if rules
disagrees.** That directly contradicts decision 6's own stated intent for
`BENIGN_WEIGHT_MULTIPLIER` — "it just can no longer single-handedly cancel out
suspicion another agent raised" — which the arithmetic doesn't actually deliver for
the `suspicious` signal value (`0.5`); it does hold for `malicious` (`1.0`), which is
why this had gone unnoticed.

**Alternatives, and why rejected:**
- *Lower `_CAUTION_SCORE_THRESHOLD` globally* — decision 5 already rejected this move
  once, for an analogous problem, as curve-fitting to a single case rather than fixing
  the underlying property. Doing it again here would repeat exactly that mistake, and
  would also loosen the bar for every other case in the system, not just this pairing.
- *Lower `BENIGN_WEIGHT_MULTIPLIER` further* — worked the algebra: even at
  `BENIGN_WEIGHT_MULTIPLIER = 0` (discarding rules' `benign` finding's weight
  entirely), the score at `pattern` confidence `0.75` is exactly `0.35` — the boundary,
  not a margin — and still fails to cover any real confidence below that. A smaller
  multiplier shrinks the gap; it doesn't close it.
- *Reweight agents (raise `pattern`'s `0.3`, lower `rules`' `0.5`)* — contradicts
  decisions 1 and 2: rules is deterministic and auditable and is deliberately weighted
  to dominate the LLM, which is exactly the property that makes the critical-rule
  override (decision 3) meaningful in the first place.

**Why this shape instead:** the unanimous-suspicion floor (decision 5) already
established the precedent that some safety properties are structural claims, not
threshold-tuning exercises — two agents agreeing is evidence regardless of the raw
score. This is the same move for a narrower case: `rules: benign` means "matched none
of the known hardcoded patterns" (`docs/CLAUDE.md`), not "verified safe" — the pattern
agent's entire reason for existing (decision 13) is to catch exactly the cases rules
structurally cannot. A confident non-rules finding therefore shouldn't be erasable by
a rules agent whose `benign` signal was never a positive safety claim to begin with.
Scoped specifically to non-`rules` agents: `rules`' own `suspicious` findings already
cross the weighted-fusion threshold on their own weight (`test_r007_alone_yields_caution`
pins this at score `0.375` for a lone `suspicious/0.75` rules finding), so this floor
adds nothing there and would be redundant.

The `0.75` confidence bar reuses `R007`'s own real confidence value, already a
reference point elsewhere in this codebase for "a moderately strong signal, not
noise." It is comfortably above the mock-eval harness's fixed stub confidence
(`0.6`, `evals/run_evals.py::_make_mock_pattern_caller`), so this change is provably
invisible to the committed CI baseline (`evals/results/baseline.json`) — verified by
re-running `python evals/run_evals.py` and diffing the output table against the one
committed in `README.md`: byte-identical. Its real effect is only measurable against
`--live` runs or manual testing, the same limitation decision 12 already documents for
this system's actual accuracy numbers.

---

## 15. "Not applicable" is not a failure: the RAG agent must not turn every ordinary message into CAUTION

**Chosen:** `core/agents/base.py::NOT_APPLICABLE_PREFIX` (`"not_applicable:"`). A
finding with `signal="unknown"` and an error starting with that prefix means "my
job does not apply to this input" — nothing in the corpus is relevant, the model
said the excerpts don't address the message, or the message was empty. The
aggregator's CAUTION floor (`is_failed`), the "couldn't fully check" message, the
eval abstention count and `checks_run` all ignore it. Real failures (timeout, API
error, malformed output) keep a plain error and keep every one of those
consequences.

**The trap this avoids:** the completion plan said the verification agent should
"return `signal="unknown"` with a distinct error" when nothing clears the
relevance floor. Taken literally with decision 4 (any `unknown` floors at
`CAUTION`), that means every message about something the corpus doesn't cover —
which, with a small corpus, is most legitimate messages — would be reported as
CAUTION, and every legit-category eval case would be a false positive. The plan
was right that an ungrounded answer is worse than none, and wrong about how "none"
must be encoded.

**Alternative rejected:** not registering the agent per request. Whether the corpus
is relevant is a property of the message, known only after retrieval, so it can't
be decided at registration time (decision 9's startup split covers "no corpus at
all", which does keep the agent unregistered).

**Calibration, measured live (not assumed):** the relevance floor defaults to `0.65`
(`RAG_MIN_SCORE`). Against the 11-chunk placeholder corpus embedded with
`gemini-embedding-001`, scam messages' best chunk scored 0.69–0.76 — English, Hindi,
Tamil and Hinglish alike, so retrieval works cross-lingually (a Hindi message
retrieved the right *English* document) — ordinary legitimate messages 0.58–0.62,
and a legitimate OTP warning, topically on point, 0.68. The original 0.6 let
borderline legitimate messages through to a model call; 0.65 separates this sample
and saves quota. It is **11 messages against a placeholder corpus**: retune against
the real corpus before trusting the margin.

Consequences worth knowing: the graph's per-agent timeout moved 5.0s → 8.0s because
the agent makes two sequential network calls (embed, then generate) inside its own
6.5s budget; the pattern agent's inner 4.0s is unchanged and the nesting rule (inner
< outer, so the agent's own error surfaces) is pinned by a test.

---

## 16. Citations keep the field name `url`, validated against a second allowlist

**Chosen:** the verification agent's sources reach the response as
`citations: [{source, url}]`. The output validator's invariant is "no unvalidated
URL reaches a user", not "check fields called `url`", so it gained a second
allowlist: the set of URLs actually present in `corpus_chunks`, applied only to
URLs under `citations` and **failing closed** (a citation with a URL and no corpus
allowlist supplied is rejected; a corpus URL can never pass as a reporting channel,
and a reporting-channel URL is not a valid citation). Ingest vets each document's
header URL (https only, a real host, no credentials, no whitespace).

**Alternative rejected:** renaming the field (`link`) so the existing validator
ignores it. That would have let corpus URLs reach users with no validation at all —
dodging a guardrail instead of extending it. It was proposed in the first draft of
the plan and caught in review.

**What this does and doesn't guarantee:** provenance — a cited URL is one that was
ingested, not invented by a model or smuggled in by an injected message. It does not
guarantee the document's author chose an honest link: whoever populates the corpus
is the trust root (`domains/suraksha/corpus/README.md` says so).

---

## 17. Streaming: show an early verdict only when it cannot be contradicted

**Chosen:** `POST /v1/check/stream` emits NDJSON events while the graph runs. A
`provisional` result is sent **only** when a critical rule fired (a rules-only graph
runs first, in milliseconds): decision 3 makes that `SCAM` unsoftenable by any
model, so the final result can never contradict it. A non-critical rules result is
never shown early.

**Why:** the rules agent returns in tens of milliseconds while a model call can take
seconds (and the graph allows up to 8s per agent). Seconds of blank waiting, for
someone who may be panicking, is a worse failure than a slightly less polished
answer. But showing "SAFE" early and flipping to "CAUTION" a few seconds later is
worse than waiting, so the early slot is reserved for the one verdict that is
provably final; everything else gets per-check progress ("rule-based detection:
done; AI pattern analysis: checking...") written out in words, not just colour.

**Alternative rejected:** streaming every provisional verdict and refining. Rejected
for the reason above. The plain `/v1/check` is unchanged for the CLI, evals and
scripts.

---

## 18. Language detection that says "mixed" when unsure, and an override that only adds

**Chosen:** `core/language/detect.py` — native Tamil/Devanagari by letter share,
romanised Tanglish/Hinglish only by a small vocabulary of marker words, and
`mixed` whenever it can't tell. `mixed` means "try every rule variant, answer in
English". The user can override the **output** language (`lang` = `en`/`ta`/`hi`).

**The bug that shaped it:** the first version let the override also pick which rule
variants ran. Driving the UI, a Hindi PIN-harvesting scam with "Tamil" selected came
back `SAFE`: a wrong choice silently removed detection. The rules agent now
evaluates under the chosen language **and** the detected one and merges what fires,
so an override can only add coverage (`docs/BUGS_FOUND.md` bug 12).

**Alternatives rejected:** a statistical language-ID model (a new dependency and a
confident-but-wrong failure mode, for a question that only selects rule variants); a
larger romanised lexicon tuned until the sample set passes (that would hide the real
limitation, which the evals report per language instead).

---

## 19. Rule variants per language, Indic-safe word boundaries, and no "never share" guard

**Chosen:** a rule keeps its universal condition (always evaluated) and may carry
`variants: {ta, hi, roman}` OR-ed in for that language (`ta`→`ta`, `hi`→`hi`,
`en`→`roman`, `mixed`/unknown→all). R001, R002 and R004 have Tamil, Hindi and
romanised variants.

**Word boundaries:** Python's `\b` is built on `\w`, which is false for Unicode
combining marks (Tamil vowel signs and pulli, Devanagari matras and virama), so a
trailing `\b` after "பணம்" or "पैसे" silently never matches, and without it a
pattern matches inside longer words (Tamil "பின்" PIN inside "பின்னர்" = "later").
Indic variants use `\<` / `\>` — expanded before compiling to lookarounds that treat
letters *and* marks as word characters — which the alternation-anchoring validator
accepts. Input is NFC-normalised because Tamil/Devanagari vowel signs can arrive
precomposed or decomposed. `tests/test_rules_indic.py` pins the `\b` failure so it is
a documented fact, not folklore.

**No negation guard:** variants deliberately have no "never share your PIN"
exclusion. A guard would also suppress scams that add "don't tell anyone" (a common
secrecy tactic), proximity can't tell the two apart, and this project weights a
missed critical scam far above a false alarm (decision 4, `FN_WEIGHT=5`). The cost —
a legitimate warning that puts "PIN" near "refund" fires the critical rule, in every
language, original English rule included — is pinned as a known limitation
(`docs/BUGS_FOUND.md` bug 11).

**Caveat that matters:** variants and translations were written by an AI assistant
and have not been reviewed by native speakers.

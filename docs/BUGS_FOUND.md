# Bugs found

A short log of real bugs the tooling caught during this build — each with the
symptom, the root cause, and how it was actually found. Ordered roughly
chronologically. Commit hashes and file paths are exact; nothing here is
reconstructed from memory of what "probably" happened.

---

### 1. R004 substring match firing on ordinary delivery/payment SMS

**Symptom:** `R004_DIGITAL_ARREST` fired on ordinary messages like "your order has
shipped" and "payment confirmed" during hard-negative testing, well before the
milestone that introduced it was even committed.

**Root cause:** an unanchored short regex alternation branch (e.g. `"ed"`) matched
as a bare substring inside unrelated words — "shipped", "confirmed" — instead of as
a whole word, because the pattern had no `\b` word-boundary anchor.

**How found:** caught during pre-commit review of the hard-negative corpus, before
the M0 commit (`1a2fc27`) ever landed. Rather than patching R004 alone, this led to
building `core/rules/engine.py::_check_alternation_anchoring()`, a load-time
validator that now rejects any short (<4 char) unanchored alternation branch across
*every* `text_matches` rule, so the same class of bug can't reappear silently in a
future rule.

---

### 2. Aggregator weight normalization hiding real suspicion

**Symptom:** with only the rules agent live (M2, before the pattern agent existed),
a genuine `R007_LOOKALIKE_DOMAIN` finding (`suspicious`, confidence `0.75`) scored
only `0.1875` — nowhere near the `0.35` `CAUTION` threshold — so every non-critical
rule fire silently resolved to `SAFE`.

**Root cause:** the weighted-fusion score divided by the *full* three-agent weight
total (`1.0`) even when only one agent (weight `0.5`) had actually participated,
instead of normalizing by the summed weight of agents that participated that run.

**How found:** the math didn't reconcile against the documented thresholds while
directly testing the aggregator against a known R007 case during M2 development.
Fixed in `d9e39d3`: normalize by participating agents' summed weight, with the
unknown-floor kept as a fully independent check unaffected by the normalization.

---

### 3. The always-benign mock invalidating a previous fix

**Symptom:** the original `--mock-llm` pattern-agent stub always returned `"benign"`
regardless of input. When commit `064b83c` (`BENIGN_WEIGHT_MULTIPLIER`) needed to be
verified against mocked evals, its own test scenario — one suspicious agent plus one
genuinely benign one — was unreachable through the mock harness, because the mock
could never disagree with anything.

**Root cause:** the stub was built early (M3) purely to unblock pipeline wiring and
was never upgraded once later fixes started depending on the mock being able to
produce a realistic, signal-bearing disagreement.

**How found:** discovered while trying to confirm the benign-weight fix's effect
through `--mock-llm` — the stub structurally could not exercise the scenario the fix
was written for. Fixed in `d272297`: a deterministic, signal-aware keyword
classifier (phishing/urgency/impersonation markers) plus a stable-hash
`--mock-error-rate` flip, so mocked evals now genuinely exercise agent disagreement
in the aggregator instead of assuming a perfect (or perfectly useless) stand-in.

---

### 4. Fake image bytes failing magic-byte validation silently

**Symptom:** immediately after M5's 9 image golden cases were added, all of them
floored at `CAUTION` regardless of category or content — including legit cases,
which briefly registered as false positives.

**Root cause:** golden-set image cases have no real image files; their `"input"`
field carries the text a screenshot would OCR to, encoded as UTF-8 bytes. That
encoding has no valid image magic-byte signature, so `validate_image()` rejected
every image case as an unsupported type *before the mock vision caller ever ran* —
one layer earlier than anything the mock caller itself could see or report, so the
failure was invisible from where anyone would naturally look for it.

**How found:** caught by hand while validating M5's image cases mid-build — every
image case showing `CAUTION` regardless of its labeled category was the tell. Fixed
in `be3b067`: fake image bytes are now prefixed with the real `PNG_MAGIC` signature
(exported as a public constant from `core/vision/extract.py` specifically for this),
which `validate_image()` accepts and the mock vision caller strips back off.

---

### 5. The 404'ing model name degrading every call to CAUTION

**Symptom:** after `gemini-1.5-flash` was retired by the provider, every live call to
the pattern agent and vision extraction silently 404'd, flooring every single check
to `CAUTION` regardless of message content — with nothing anywhere in logs, the API
response, or `/healthz` distinguishing "the system is being cautious" from "the
system is broken."

**Root cause:** `MODEL_NAME` was pinned to a specific dated model snapshot with no
check that the model still existed at request time. `llm_available()` only verified
that a `MODEL_API_KEY` was *present*, never that the specific configured model was
actually *reachable*.

**How found:** while investigating a live-testing report that a legitimate bank SMS
was returning `CAUTION` with "no red flags matched" under the live pattern agent —
traced through to a direct probe of the model endpoint, which returned an explicit
404. Fixed in two parts: `2203f1b` switched the default to a floating alias
(`gemini-flash-latest`) instead of a pinned snapshot, and `f8cd78d` added a one-time
startup check (`core/llm_provider.py`) that verifies the configured model is
reachable *before* registering the pattern agent, reporting the specific reason via
`/healthz`'s `degraded_reason` instead of silently degrading every request forever.

---

### 6. Quota exhaustion making a dead classifier look perfect

**Symptom:** a live eval run against a rate-limited free-tier API key produced a
**perfect 1.00/1.00 precision/recall on all three scam categories** and a **100%
false-positive rate on all three legit categories** — in the same run.

**Root cause:** the pattern agent was hitting a 429/timeout on nearly every call
after the daily free-tier quota (as low as 20 requests/day) was exhausted, flooring
every case to `CAUTION` via the aggregator's fail-safe. That floor *coincidentally
matched* scam ground truth (any flagged verdict looks correct for a scam-labeled
case) while being *genuinely wrong* on every legit-labeled case, and the eval's own
scoring at the time counted that floor as a real classification either way — nothing
distinguished "the model is excellent" from "the model never actually ran."

**How found:** the suspiciously bimodal per-category split (perfect on one side,
completely wrong on the other, within a single run) was the first tell. Confirmed by
re-probing the exact same legit-case texts individually outside the eval harness
(which returned correct `"benign"` classifications), then reproducing the specific
429/timeout error through the full pipeline directly. Fixed in `b9472c9`: abstention
scored as a separate bucket entirely excluded from precision/recall (see
`docs/DESIGN_DECISIONS.md` decision 12), plus real quota protection added to the
harness (on-disk cache, `--delay`, `--limit`, backoff-on-429) so the underlying cause
doesn't recur on every re-run.

---

### 7. `mypy .` had never once completed in this repo's history

**Symptom:** running `mypy .` (the whole repo, not files passed explicitly on the
command line) aborted immediately with a fatal `Source file found twice under
different module names` error — meaning every prior "mypy clean" claim in this
project's own commit messages had been scoped to whatever files were passed
explicitly, never a genuine full-repo pass. An unknown number of real findings
elsewhere in the tree could have been silently going undiscovered the entire time.

**Root cause:** `evals/run_evals.py` has no `__init__.py` making `evals/` a formal
package, so mypy resolved it as the top-level module `run_evals` — until
`tests/test_run_evals.py` started importing it as `evals.run_evals` (to test the
`--live` retry logic added alongside it), at which point mypy discovered the *same
file* under two different module identities with no `explicit_package_bases` setting
telling it which one was authoritative, and refused to proceed past that point at
all — not just for that file, for the entire run.

**How found:** running `mypy .` for the first time, unscoped, as part of a
housekeeping pass explicitly asking to "run the full suite plus ruff and mypy" — it
hit the fatal error before reaching a single real finding. Fixed in `7b54f07`:
`explicit_package_bases = true` and `mypy_path = [".", "tests"]` in `pyproject.toml`,
which also incidentally fixed two unrelated `from conftest import ...` resolution
errors in test files (`tests/test_pattern_agent.py`, `tests/test_hard_negatives_live.py`)
that had been invisible under mypy for the same underlying reason — they worked at
runtime under pytest's own path injection, but mypy could never see that resolution.

---

### 8. `evals/run_evals.py` never loaded `.env` — a third (then fourth) entry point silently skipping it

**Symptom:** even after `a7afd0d` fixed `api/main.py` and `migrations/env.py` to
load `.env` at startup, `python evals/run_evals.py --live` still read
`MODEL_API_KEY`/`MODEL_NAME` from the raw process environment, not `.env`. A
correctly-configured `.env` appeared to work everywhere *except* the eval harness,
which either failed outright (`--live requires MODEL_API_KEY to be set`) or, if the
shell happened to have a stale value exported some other way, silently used that
instead — with no indication anything was wrong.

**Root cause:** `core/config.py` (the single `load_dotenv()` call site,
deliberately built as *one* module every entry point imports rather than
duplicating the call) was wired into exactly the two entry points known to need it
at the time it was built — `api/main.py` and `migrations/env.py`. `evals/run_evals.py`
is a third, independent entry point (a standalone script neither of the other two
imports) that was never added to that list, so the "single config module" pattern
had a real, unnoticed gap in its own coverage from the moment it was introduced.

**How found:** noticed while re-reading `evals/run_evals.py`'s environment-variable
handling line by line during a documentation pass — every `os.environ.get(...)`
call in the file had no accompanying `from core import config` import anywhere,
unlike `api/main.py` and `migrations/env.py`.

**Fixed:** `evals/run_evals.py` now imports `core.config` as its first local import,
matching the other two. Writing the fix surfaced a **fourth** entry point with the
identical gap that hadn't been noticed yet: `suraksha/cli.py` (the
`python -m suraksha check` command) also read `MODEL_API_KEY` indirectly, via
`domains/suraksha/register.py::build_suraksha_graph()`, with no `core.config`
import anywhere in its own call chain — fixed the same way, found only because
writing `tests/test_env_loading.py` (below) forced enumerating every real entry
point by hand rather than fixing the one already known about and stopping there.

`tests/test_env_loading.py::test_entry_point_loads_dotenv` now parametrizes over a
hand-maintained list of all four entry points (`api/main.py`, `migrations/env.py`,
`evals/run_evals.py`, `suraksha/cli.py`) and AST-checks each one imports
`core.config`, so a fifth one introduced later fails CI immediately instead of
silently repeating this exact bug a third time. "Entry point" isn't something
derivable from a file's own AST the way `core/`'s domain boundary is (decision 8)
— the list is maintained by hand, with a comment saying so, rather than pretending
it can be discovered automatically.

---

### 9. A present-but-blank `MODEL_NAME`/`MODEL_PROVIDER` reaching the Gemini API as `""`

**Symptom:** following `.env.example`'s own documented instructions literally — copy
it to `.env`, leave `MODEL_NAME` blank to "use the code default" — produced a live
`degraded_reason: "model '' is not available: ValueError: model is required."` at
`/healthz`, instead of the intended `gemini-flash-latest` default. Every check
degraded to rules-only, silently contradicting what the comment in `.env.example`
promised would happen.

**Root cause:** every read of `MODEL_NAME`/`MODEL_PROVIDER` used
`os.environ.get(key, default)`. `python-dotenv`'s `load_dotenv()` sets
`os.environ[key] = ""` for a line like `MODEL_NAME=` with nothing after the `=` —
present in the environment, just empty — which is a different state from the key
being absent entirely. `.get(key, default)` only substitutes `default` when the key
is missing outright; a present-but-empty string is returned as-is, so the empty
string silently overrode the documented default at all four call sites across
`domains/suraksha/agents/pattern_agent.py`, `domains/suraksha/register.py`, and
`core/vision/extract.py`.

**How found:** cloning the repo into a fresh directory and setting it up using only
`README.md` and `.env.example`, with no other project knowledge — the standard
"leave it blank" path anyone would take on a first setup ran straight into this.

**Fixed in `83cf67c`:** every affected read switched from `os.environ.get(key,
default)` to `os.environ.get(key) or default`, which falls back on blank as well as
on absent. Verified the fix resolves `/healthz` to `"status":"ok"` against both a
fresh SQLite-backed and a fresh Postgres-backed setup.

---

### 10. A confident pattern-agent `suspicious` finding that a benign rules disagreement could never surface, at any confidence

**Symptom:** a live message (a subscription-renewal scam with a suspicious link and
manipulative framing) was classified `suspicious`/`0.85` by the pattern agent, but
the rules agent found no match (`benign`/`1.0`, correctly — nothing in the message
resembles any of the four existing rules) — and the fused verdict was `SAFE`.

**Root cause:** not a borderline miscalibration but a structural gap in
`core/orchestrator/aggregator.py::aggregate()`'s weighted-fusion arithmetic. A
`rules: benign` finding's weight is discounted by `BENIGN_WEIGHT_MULTIPLIER` (`0.3`)
but still counts toward the score's denominator (`0.5 × 0.3 = 0.15`); `pattern`'s
weight is `0.3`. Worked out algebraically: even at `pattern` confidence `1.0` — the
maximum possible — the score tops out at `(0.3 × 0.5 × 1.0) / (0.3 + 0.15) = 0.333`,
still under the `0.35 CAUTION` threshold. **No confidence value the pattern agent
could ever report crosses this line if the rules agent disagrees with `benign`.**
This directly contradicted `BENIGN_WEIGHT_MULTIPLIER`'s own documented intent
(`core/orchestrator/aggregator.py:30-38`, decision 6 in `DESIGN_DECISIONS.md`): "it
just can no longer single-handedly cancel out suspicion another agent raised" — true
for a `malicious` finding (signal value `1.0`), silently false for a `suspicious` one
(signal value `0.5`), since nobody had worked the arithmetic through for that case.

**How found:** live manual testing of the running app, together with the user —
traced by hand once the observed `SAFE` verdict didn't match the pattern agent's own
`0.85`-confidence classification of the same message. No existing test in
`tests/test_aggregator.py` covered this exact agent-pairing shape (a solo non-rules
suspicious finding against a confidently-benign rules finding), so nothing caught it
automatically before this.

**Fixed:** a new floor added to `aggregate()` — any non-`rules` agent (`pattern`,
later `verification`) reporting `suspicious`/`malicious` at confidence `≥ 0.75`
floors the verdict at `CAUTION`, mirroring the existing unanimous-suspicion floor
(decision 5) rather than tuning `_CAUTION_SCORE_THRESHOLD` or
`BENIGN_WEIGHT_MULTIPLIER` further — both alternatives were checked algebraically and
either repeat a curve-fitting mistake decision 5 already rejected once, or don't
actually close the gap at realistic confidence values. See `docs/DESIGN_DECISIONS.md`
decision 14 for the full reasoning and the three rejected alternatives. Verified
against the real observed findings for this exact message (`rules: benign/1.0`,
`pattern: suspicious/0.85`) fed directly through the fixed `aggregate()`: now
`CAUTION`, score `0.283`. The mock-eval baseline (`evals/results/baseline.json`) is
unaffected — its stub always reports `suspicious` at a fixed confidence of `0.6`,
below the new `0.75` floor — confirmed by re-running `python evals/run_evals.py` and
diffing the table against the one committed in `README.md`: unchanged.

---

### 11. A legitimate "never share your PIN" warning fires the critical R001 rule

**Symptom:** found while writing the Tamil/Hindi/romanised R001 variants and trying
to give them a guard for the warning form: "Never share your PIN with anyone. Your
refund has been processed." fires `R001_PIN_TO_RECEIVE` — a critical, unsoftenable
`SCAM` — in English, and the same shape fires in every language.

**Root cause:** R001 matches a PIN word within 40–50 characters of a receive/refund
word, in either order, with no notion of negation. A bank's own warning is
lexically identical to the scam it warns about. This predates M7: the English rule
always did it.

**How found:** a hard-negative test I wrote for the Hinglish variant failed — and the
failure was not in the variant but in the *universal English* clause that runs for
every language.

**Not fixed, deliberately:** a negation guard was built and then removed. It also
suppresses scams that add "don't tell anyone", proximity can't distinguish the two,
and a missed critical scam costs far more than a false alarm on a rare warning that
happens to sit next to "refund". Pinned in `tests/test_rules_indic.py`
(`test_known_limitation_...`, plus `test_a_scam_with_a_secrecy_tactic_still_fires`
as the reason) so any future change has to be a conscious one. See
`docs/DESIGN_DECISIONS.md` decision 19.

---

### 12. A language override could silently disable detection — a Hindi scam came back SAFE

**Symptom:** with the new language selector set to "Tamil", pasting a Hindi
PIN-harvesting scam returned `SAFE` ("no red flags found") in Tamil.

**Root cause:** the user's choice set `CaseState["language"]`, and the rules agent
used that one value to decide which per-language rule variants to run. A wrong
choice (or a misdetection in the other direction) therefore removed exactly the
rules that would have fired.

**How found:** manual testing in the browser, by driving the selector with a
mismatched language — not by an automated test; the first version of the tests even
asserted the buggy behaviour ("override means override").

**Fixed in `210b72b`:** the rules agent evaluates under the chosen/state language
**and** the language detected from the text and merges what fires, so an override
can add rule variants but never subtract them. Tests now assert, for every wrong
choice at graph and API level, that the scam is still `SCAM` and is rendered in the
language the user asked for.

---

### 13. Python's `\b` never matches after a Tamil or Devanagari word that ends in a combining mark

**Symptom:** nothing visible — that is the problem. A `\b`-anchored pattern for
"பணம்" (money) or "पैसे" (money) is valid, loads cleanly, passes the alternation
validator and simply never fires on the word it was written for.

**Root cause:** `\b` is defined via `\w`, and `\w` is false for Unicode categories
Mn/Mc — Tamil vowel signs and pulli, Devanagari matras and virama — which end most
Tamil and many Hindi words. Dropping the trailing `\b` instead matches inside longer
words (Tamil "பின்" PIN inside "பின்னர்" = "later").

**How found:** the completion plan asked to "note whether `\b` behaves correctly for
Tamil and Devanagari"; testing it showed it does not. Recorded as a finding, not
worked around silently.

**Fixed:** Indic variants use `\<`/`\>` (lookarounds over letters *and* marks), the
anchoring validator accepts them, text is NFC-normalised. `tests/test_rules_indic.py`
pins both the failure and the fix.

---

### 14. The live-eval cache stored failures as answers, with no error and no retry for a 503

**Symptom:** a `--live` run abstained 10/10 and could not be diagnosed without
re-spending quota — the cache entries held only `{verdict_level, latency_ms,
abstained}`.

**Root causes (three):** (1) no error string recorded; (2) a cached *abstention* was
served as if it were an answer, forever, even after the cause was fixed; (3) the
retry list covered `429`/quota/timeout but not `503 UNAVAILABLE` ("this model is
currently experiencing high demand"), observed live, so a transient server overload
abstained permanently after one attempt. A fourth, found alongside: `evals/run_evals.py`
and `scripts/warm_demo_cache.py` still read `MODEL_NAME` with
`os.environ.get(k, default)`, the blank-value bug of bug 9, so a blank `.env` value
produced an empty model name in the cache key.

**How found:** the user's own failed run, then reading the harness. The `cases_retried:
0` in its JSON (no case ever entered the retry path) pointed away from rate limiting
toward a non-retryable error — which was `.env` still pinning the retired
`gemini-1.5-flash`.

**Fixed in `cf859d3`:** `EvalResult.error` and the cache record the underlying
`AgentFinding.error`; distinct causes are printed grouped and counted and saved as
`abstention_errors`; cached abstentions are reported, not re-called, unless
`--retry-abstained`; `503`/`UNAVAILABLE`/"high demand" are retryable; both `MODEL_NAME`
reads use `or default`.

---

### 15. The completion plan's M6 premises were wrong in three ways

Not a bug the tooling caught — a planning error found by reading the code before
building, recorded because each would have shipped broken: (1) the plan said the
`corpus_chunks` table "already exists in the schema"; it did not (no model, no
migration, no pgvector extension), so migration `0002` and a dependency-free
pgvector column type were needed; (2) it said the agent should return `unknown` when
nothing is relevant, which with decision 4 would have floored most ordinary messages
at CAUTION (decision 15 — "not applicable" is not a failure); (3) it assumed agents
could reach the database, but `build_suraksha_graph()` took no engine, so it now
takes the app's sessionmaker. Citations also initially used a renamed field to slip
past the output validator; review rejected that (decision 16).

---

### 16. `checks_run` listed checks that had timed out

**Symptom:** a live request where both the pattern agent (4.0s limit) and the
verification agent (6.5s budget) timed out still returned
`checks_run=["pattern","rules","verification"]`, so the UI's "Checks run:" line told the
user an AI analysis and a guidance check had happened when neither had.

**Root cause:** `checks_run` was built from every agent that produced a finding,
failed or not (it already excluded not-applicable agents after M6). The same
semantics let a failed screenshot extraction count as "screenshot reading" having run,
and a test (`test_image_extraction_failure_floors_at_caution...`) asserted exactly that.

**How found:** driving the real stack with live models. The mocked tests never
produced a failed agent next to a successful verdict, so nothing exercised it.

**Fixed:** `checks_run` now lists only checks that produced a real result (anything with
`signal="unknown"` — failed or not-applicable — is absent); the failed-vision test and
the agent-timeout graph test now assert that.

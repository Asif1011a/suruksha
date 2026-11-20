# SurakshaAgent — Project Instructions

Multi-agent fraud protection assistant for India. A user pastes a suspicious message,
screenshot, or call description and gets: a verdict, a plain-language reason, and the
correct official reporting channel.

Full design: `docs/ARCHITECTURE.md`. Read it before any structural change.

---

## Current milestone

**M0-M7 all built — rules engine, API+DB, aggregator+router+UI, pattern agent (LLM),
evals+CI gate, vision (screenshot input), the RAG verification agent (M6) and
Tamil/Hindi/code-mixed support (M7). What remains is not a milestone: replace the
placeholder RAG corpus with real RBI/NPCI/DoT documents, get the Tamil/Hindi
translations and rule variants reviewed by native speakers, and run the `--live`
evals (free-tier quota). See `docs/suraksha-completion-prompts.md` Phases 5-6.**

Build order: M0 rules → M1 API+DB → M2 aggregator+router+UI → M3 pattern agent (first LLM)
→ M4 evals+CI → M5 vision → M6 RAG → M7 multilingual.

See [`README.md`](../README.md)'s Status table for the authoritative per-milestone
list -- update both when a milestone lands.

---

## Hard architectural rules

**1. `core/` must never import from `domains/`.**
The Core is domain-agnostic and reused across future projects. Domain packs register
themselves into the Core via `core/agents/registry.py`. If you find yourself adding a
fraud-specific concept to `core/`, it belongs in `domains/suraksha/` instead.

Sanity test: could a legal-assistant or medical-triage vertical be built by adding only
a new folder under `domains/`? If not, the boundary has been broken.

**2. Agents return `AgentFinding`. Never prose.**
User-facing text is generated only at the `respond` node, from `Reason` codes via i18n
keys. No agent ever returns an English sentence.

**3. Agents never raise.**
Catch everything. Return `signal="unknown"` with `error` populated. The system degrades;
it does not crash.

**4. The aggregator is deterministic arithmetic.**
Never ask an LLM to fuse other agents' findings. A fired critical rule cannot be
overruled by any model.

**5. Failure biases toward caution.**
If any agent returns `unknown`, the verdict floor is `CAUTION`, never `SAFE`.

---

## Safety-critical rules — do not violate

**Reporting channels are hardcoded.**
Every phone number and URL in any user-facing output must come from
`domains/suraksha/constants.py::OFFICIAL_CHANNELS`. Never model-generated, never
string-interpolated from user input. The output validator asserts this; do not weaken
or bypass that assertion.

**Never emit "100% safe" or any guarantee.**
`SAFE` means "no red flags found". UI copy and i18n strings must reflect that.

**Never request PIN, OTP, CVV, full card number, or account number** from the user,
in any prompt, form field, or placeholder text. The app must model the behaviour it
teaches.

**No PII in logs or traces.**
Run `core/guardrails/input_filters.py` redaction before anything reaches logging or
LangSmith. Store `user_hash` (salted) only — never raw phone numbers or contacts.

---

## Conventions

- Python 3.10+, `async` throughout, full type hints
- Pydantic for all API boundaries; dataclasses for internal contracts
- `ruff` + `mypy` clean before any commit
- pytest; every rule in a rulepack needs at least one positive and one negative test
- Rule IDs are stable and permanent (`R001_PIN_TO_RECEIVE`). Never renumber — they
  appear in traces, evals, and stored case history.
- `text_matches` patterns are checked at rulepack load time for short (<4 char)
  alternation branches without a `\b(...)\b` anchor — an unanchored short branch like
  "ed" matches as a bare substring of ordinary words ("shipped", "confirmed") and was
  the cause of R004's original false positives. `text_contains_any` gets no equivalent
  validator: it's a plain case-insensitive substring check with no regex/alternation
  syntax to parse, so there's no structural anchor to verify. Its safety instead comes
  from picking distinctive multi-word strings (`"anydesk"`, `"screen share"`) and from
  `tests/test_hard_negatives.py`, which is the actual backstop against any
  `text_contains_any` keyword collision on ordinary text.
- Conventional commits (`feat:`, `fix:`, `test:`)
- Secrets via `.env` only. Never commit keys. Keep `.claudeignore` current.
- `MODEL_NAME`'s default (`domains/suraksha/agents/pattern_agent.py::DEFAULT_MODEL_NAME`,
  `core/vision/extract.py::_DEFAULT_MODEL_NAME`) is a **floating alias**
  (`gemini-flash-latest`), not a pinned dated snapshot (`gemini-2.5-flash`,
  `gemini-1.5-flash-002`, etc). This is a deliberate trade-off, not an
  oversight: a pinned model eventually gets retired by the provider and every
  live call starts 404ing until someone notices and bumps the constant --
  which is exactly what happened to the previous default
  (`gemini-1.5-flash`, retired out from under this project with no code
  change on our end). A floating alias avoids that failure mode, at the cost
  of the model's actual behaviour being able to change under us with no
  commit to point to -- eval numbers and prompt tuning both implicitly assume
  today's alias target. `core/llm_provider.py`'s startup check (see
  `domains/suraksha/register.py::build_suraksha_graph`) is the mitigation for
  the pinned-model failure mode either way: a misconfigured or retired
  `MODEL_NAME` degrades loudly, once, at startup, instead of silently
  404ing into `signal="unknown"` (CAUTION floor) on every request forever.
  If eval reproducibility ever matters more than staying current, switch to a
  pinned snapshot and accept owning the periodic bump.

---

## Working style

- Use plan mode for anything touching `core/`. Show the plan before editing.
- Small commits, one milestone concern each.
- Prefer deterministic code over an LLM call wherever it is possible. Speed, cost,
  explainability, and zero hallucination all favour it.
- When a design decision is ambiguous, ask rather than guess — the author needs to be
  able to defend every architectural choice in this repo.

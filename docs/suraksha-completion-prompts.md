# SurakshaAgent — Completion prompts

Everything remaining, in order. Paste each phase into Claude Code as a single message.
Do not skip ahead — each phase assumes the previous one is committed and verified.

**Standing constraints for every phase** (already in `CLAUDE.md`, repeated here because they
are the things most likely to erode late in a build):

- `core/` never imports from `domains/`
- Agents return `AgentFinding`, never prose; never raise
- Reporting channels come only from `OFFICIAL_CHANNELS`
- Deterministic code wherever an LLM isn't strictly needed
- Every new capability needs golden-set cases before it counts as done

---

## Phase 0 — Housekeeping

Do this first. It is small and it unblocks everything else.

> Review the uncommitted `.env`-loading changeset still sitting in the working tree from
> earlier. Confirm it is complete and consistent with the four commits that followed it,
> then commit it as `fix: load .env at startup via single config module`.
>
> Then run the full suite plus `ruff` and `mypy`, and report anything failing. Do not fix
> pre-existing mypy findings (PyYAML stubs, the `_do_run_migrations` typing quirk) — just
> confirm nothing new was introduced.
>
> Finally, add a `--limit N` flag to `evals/run_evals.py` that runs only the first N
> uncached cases, so live runs can be spread under a daily quota.

**Gate:** working tree clean, suite green, `--limit` works.

---

## Phase 1 — M6: RAG verification agent

The third specialist. Grounds specific claims against real regulatory guidance rather than
model memory.

> **M6 — verification agent with RAG.**
>
> **Corpus ingestion**
> - `core/rag/ingest.py`: chunk and embed documents into `corpus_chunks` (the table already
>   exists in the schema). Chunk on semantic boundaries with overlap, not fixed character
>   counts. Store `source` and `url` on every chunk so citations are traceable.
> - Domain-agnostic: the ingester takes a corpus directory path and knows nothing about fraud.
> - CLI: `python -m suraksha ingest <dir>` with progress output and idempotent re-runs
>   (re-ingesting the same document should replace, not duplicate).
> - Embedding model configured via env alongside the existing model settings. If unset,
>   ingestion fails loudly rather than silently producing an empty index.
>
> **Retrieval**
> - `core/rag/retrieve.py`: similarity search over `corpus_chunks`. Note that SQLite has no
>   pgvector — implement a working fallback (brute-force cosine over stored vectors is fine
>   at this corpus size) so local dev works without Docker, and use pgvector when the
>   dialect is Postgres. Document the difference.
> - Return chunks with scores. Apply a relevance floor — retrieving the least-bad chunk from
>   an irrelevant corpus is worse than retrieving nothing.
>
> **Verification agent**
> - `domains/suraksha/agents/verification_agent.py`: `name="verification"`, `handles={"text"}`.
> - Extracts the checkable claim from the message ("your KYC will expire", "your account is
>   blocked"), retrieves relevant chunks, and asks the model whether the claim is consistent
>   with the retrieved guidance.
> - **Structured JSON only**, closed reason-code enum, same discipline as the pattern agent.
> - **If nothing clears the relevance floor, return `signal="unknown"` with a distinct error.**
>   An ungrounded answer from this agent is worse than no answer — its entire value is that
>   it is grounded.
> - Every finding must populate `evidence` with the `source` and `url` of the chunks used.
>   This is the agent that can actually cite, so it must.
> - Registered only when both the model key and a non-empty corpus are available, following
>   the existing `select_agents()` pattern.
>
> **Corpus**
> - Do not fabricate regulatory content. Create `domains/suraksha/corpus/README.md` listing
>   which public RBI, NPCI, and DoT documents belong there and where they come from, so I can
>   populate it myself.
> - Ship 2–3 short hand-written summary documents clearly marked as placeholders so the
>   pipeline is testable end to end before the real corpus lands.
>
> **Tests**
> - Ingestion idempotency, retrieval relevance floor, agent failure paths (empty corpus,
>   no chunks above floor, malformed model output, timeout), and evidence population.
> - Mocked embeddings so CI needs no key.
>
> Do not run live evals. Report what you built and anything you had to decide.

**Gate:** suite green; `python -m suraksha ingest` works on the placeholder corpus;
verification agent appears in `/healthz` when configured and is absent when not.

---

## Phase 2 — M7: multilingual

The genuinely hard part, and the piece with real research value. Expect this to be the
messiest phase.

> **M7 — Tamil, Hindi, and code-mixed support.**
>
> **Language detection**
> - In the `normalize` node, populate `CaseState["language"]` properly: `ta`, `hi`, `en`, or
>   `mixed`. Script detection handles native Tamil and Devanagari; romanised code-mixed
>   (Tanglish, Hinglish) is the hard case and needs more than script inspection.
> - Do not over-engineer this. A pragmatic classifier that is honest about its uncertainty
>   beats a clever one that is confidently wrong. When unsure, return `mixed`.
>
> **Rules**
> - Rulepacks currently assume English. Add language-tagged patterns so a rule can carry
>   variants per language, evaluated against the detected language plus a universal fallback.
> - Add Tamil, Hindi, and romanised variants for the highest-value rules: R001 (PIN to
>   receive), R002 (screen share), R004 (digital arrest).
> - The existing word-boundary validator must still apply. Note in code whether `\b` behaves
>   correctly for Tamil and Devanagari — if it does not, that is a finding worth documenting,
>   not silently working around.
>
> **Model agents**
> - Pass the detected language to the pattern and verification agents' prompts.
> - Reason codes stay language-independent — they are already i18n keys, which is why this
>   works without touching the contract.
>
> **Output**
> - Add `ta.json` and `hi.json` alongside `en.json`. Translate every existing key.
> - The `respond` node selects the file by detected language, falling back to English.
> - **Reporting channel names, numbers, and URLs are never translated.** They come from
>   `OFFICIAL_CHANNELS` verbatim. Assert this in the output validator.
> - UI: language selector that overrides detection, since detection will sometimes be wrong
>   and the user knows better than the classifier.
>
> **Evals — this is the part that matters**
> - Add ~40 golden cases: Tamil script, Hindi script, Tanglish, Hinglish, across the existing
>   scam categories plus legitimate messages in each language.
> - Report metrics **per language as well as per category**. An aggregate number that hides a
>   0% Tamil recall is worse than useless.
> - Expect worse performance on code-mixed than on English. Do not tune to hide that —
>   measure it and report it.
>
> **Tests:** detection accuracy on known samples, language-tagged rule firing, i18n fallback,
> and an assertion that channel data is never translated.
>
> Do not run live evals. Report per-language results from the mocked run and flag anything
> that looks structurally wrong rather than merely worse.

**Gate:** suite green; mocked evals show per-language rows; Tamil and Hindi UI render correctly.

---

## Phase 3 — Documentation

This phase is worth more for placement than either of the two above. Do not skip it.

> **Write the project documentation.**
>
> **`docs/DESIGN_DECISIONS.md`** — the most important file in the repo for my purposes.
> For each decision below, write: what was chosen, what the alternatives were, and why the
> alternative was rejected. Keep it factual and specific — reference actual rule IDs, commits,
> and eval numbers from this repo, not general principles.
>
> 1. Deterministic rules engine before any LLM, and why the rules agent stays LLM-free
> 2. Aggregation as arithmetic rather than an LLM judging other agents' findings
> 3. Critical-rule override — the LLM can raise suspicion but never clear it
> 4. Failure biasing toward CAUTION, and the asymmetry-of-harm reasoning behind it
> 5. Unanimous-suspicion floor as a safety property rather than a tuned threshold
> 6. Benign findings at reduced weight so they moderate but cannot suppress
> 7. Reporting channels hardcoded and never model-generated
> 8. `core/` vs `domains/` boundary, enforced by a test rather than by discipline
> 9. Registration-time agent selection distinguishing "not configured" from "failed at runtime"
> 10. Vision as an input adapter rather than an agent
> 11. Why `text_contains_any` has no anchoring validator (deliberate non-decision)
> 12. Abstention as a separate eval bucket rather than counted as a classification
>
> **`docs/BUGS_FOUND.md`** — a short log of bugs the tooling caught, each with the symptom,
> the root cause, and how it was found. Include at minimum: the R004 substring match firing
> on "shipped"/"confirmed"; the aggregator weight normalisation hiding real suspicion; the
> always-benign mock invalidating a previous fix; the fake image bytes failing magic-byte
> validation silently; the 404'ing model name degrading every call to CAUTION; and the
> quota exhaustion making a dead classifier look perfect.
>
> **`README.md`** — rewrite properly:
> - What the problem is and who it is for, in three sentences
> - Architecture diagram (mermaid) and the request lifecycle
> - Setup from a fresh clone: SQLite path and Postgres path, both verified
> - How to run the evals, and an explicit statement that mocked numbers measure pipeline
>   behaviour under a stub, not model quality
> - Current metrics table with the abstention columns
> - Known limitations, stated plainly: code-mixed detection quality, synthetic-plus-collected
>   eval set, adversarial drift, no number-reputation database, and that SAFE means "no red
>   flags found" rather than a guarantee
>
> **`docs/DEMO.md`** — a runbook: exact commands, the demo message sequence, what to say at
> each step, and the offline-mode fallback if wifi or quota fails.

**Gate:** read `DESIGN_DECISIONS.md` yourself, end to end. If any entry is one you could not
defend out loud in an interview, rewrite it until you can. That is the actual test.

---

## Phase 4 — Demo readiness

> **Make the project demo-proof.**
>
> - Verify `SURAKSHA_OFFLINE=1` gives a complete, honest rules-only experience: fast verdicts,
>   correct reporting routing, and a clear `checks_run` line. This is the wifi-died fallback
>   and it must be genuinely good, not merely functional.
> - Add a `scripts/warm_demo_cache.py` that runs a fixed list of demo inputs live once and
>   populates the eval cache, so a demo makes no live API calls.
> - Frontend production build check: `npm run build` succeeds and the built bundle works.
> - Add a `docker-compose.yml` path that actually runs end to end, for anyone cloning fresh.
> - Accessibility pass on the UI: verdict never conveyed by colour alone, sufficient contrast,
>   keyboard navigation works, and text scales.
> - Error states: what the user sees when the backend is unreachable, when a request times
>   out, and when an image fails to process. None should be a blank screen or a raw stack trace.
> - Add a `LICENSE` file (MIT is the usual choice for a portfolio project).

**Gate:** run the full demo yourself, start to finish, twice — once online, once with
`SURAKSHA_OFFLINE=1`. Time it. If it takes more than four minutes, cut something.

---

## Phase 5 — Live evaluation, spread over days

Do not attempt this in one sitting. The free-tier quota will not allow it, and a
quota-poisoned run produces numbers that look real and are not.

> Run `python evals/run_evals.py --live --delay 3 --limit 15`.
>
> Report the table with abstention columns. If the abstention rate is above ~10%, stop and
> tell me rather than continuing — that means quota or timeouts are contaminating the run
> and the numbers are not measuring the model.

Repeat daily until the cache covers the full golden set. Then:

> Run `python evals/run_evals.py --live` against the fully populated cache. Report the
> complete table, per category and per language. If abstention is near zero, update
> `evals/results/baseline.json` and regenerate the README metrics table.

**Gate:** a live table with near-zero abstention. That number is your project's actual
accuracy — the first one you can defend without qualification.

---

## What "done" means

Done is not M7 shipped. Done is:

- A live eval table you trust, with honest per-language numbers
- `DESIGN_DECISIONS.md` you can talk from without notes
- A four-minute demo that survives dead wifi
- A public repo someone else can clone and run

If time runs short, cut **M7 before Phase 3**. A five-milestone project with excellent
documentation and a defensible eval story beats a seven-milestone project you cannot explain.

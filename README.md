# SurakshaAgent

Fraud scams targeting Indian phone/UPI users follow a small number of well-known
scripts — a fake refund that asks for a UPI PIN, a "digital arrest" call
impersonating police, a KYC-expiry link to a lookalike bank domain — but victims
have to recognize the pattern themselves, in the moment, under pressure, with
nowhere to check. SurakshaAgent is a multi-agent assistant for that moment: paste a
suspicious message, screenshot, or call description and get a plain-language
verdict, the specific reasons behind it, and the correct official channel to
report it to — never a fabricated one.

Full design: [`docs/suraksha-architecture.md`](docs/suraksha-architecture.md).
Project conventions and hard rules: [`docs/CLAUDE.md`](docs/CLAUDE.md).
Why it's built this way, decision by decision: [`docs/DESIGN_DECISIONS.md`](docs/DESIGN_DECISIONS.md).
Bugs the tooling caught, and how: [`docs/BUGS_FOUND.md`](docs/BUGS_FOUND.md).

## Status

Building in milestone order — a working, honest product at every step rather than
a big-bang integration at the end.

| Milestone | What it adds | Status |
|---|---|---|
| M0 | Deterministic rules engine + CLI, zero LLM | done |
| M1 | FastAPI + async Postgres persistence, still zero LLM | done |
| M2 | LangGraph orchestrator, aggregator, reporting router, i18n, web UI | done |
| M3 | Pattern agent — the first LLM, structured JSON output only | done |
| M4 | Eval harness + CI gate | done |
| M5 | Vision (screenshot input), size/type validation | done |
| M6 | RAG verification agent — grounds claims against a corpus and cites its sources | done (placeholder corpus; see below) |
| M7 | Multilingual — Tamil, Hindi, Tanglish, Hinglish: detection, rule variants, translated output, per-language evals | done (not native-reviewed; see below) |

## Architecture

Every request runs through one LangGraph pipeline, whether it arrives via the CLI,
the API, or the web UI. `core/` is entirely domain-agnostic (enforced by
[`tests/test_architecture_boundary.py`](tests/test_architecture_boundary.py), not
just convention) — everything specific to fraud, India, or UPI is injected by
`domains/suraksha/register.py` via a `DomainConfig`, never imported directly.

```mermaid
flowchart TD
    U["User — CLI / web UI / POST /v1/check"] --> ING[ingest]
    ING --> NORM[normalize]
    NORM -->|image input| VIS["vision extract<br/>(input adapter, not an agent)"]
    VIS --> NORM
    NORM -->|"language: ta / hi / en / mixed"| RULES["rules agent<br/>(deterministic, zero LLM,<br/>per-language variants)"]
    NORM --> PATTERN["pattern agent<br/>(LLM, structured JSON only)"]
    NORM --> VERIF["verification agent<br/>(RAG over a corpus, cites sources;<br/>optional)"]
    RULES --> AGG[aggregate]
    PATTERN --> AGG
    VERIF --> AGG
    AGG -->|"critical rule fired?"| VERDICT{"verdict"}
    VERDICT -->|"SCAM / CAUTION / SAFE"| ROUTE[reporting_router]
    ROUTE --> RESP[respond]
    RESP --> VALID["output_validator<br/>(channels must be in OFFICIAL_CHANNELS)"]
    VALID -->|pass| OUT["CheckResponse"]
    VALID -->|fail| FALLBACK["STATIC_FALLBACK_RESPONSE"]
```

**Request lifecycle:**
1. `ingest` assigns a `case_id`/`trace_id` and initializes the shared `CaseState`.
2. `normalize` either passes text straight through, or — for an image — runs
   `core/vision/extract.py` first (an input adapter inside this node, not a
   registered agent; see [design decision 10](docs/DESIGN_DECISIONS.md)) to turn
   the screenshot into `extracted_text` before anything downstream ever sees it.
   It also sets the message's language: the user's explicit choice if they made
   one, else `core/language/detect.py` (`ta` / `hi` / `en`, or `mixed` whenever it
   is unsure).
3. The rules agent, the pattern agent (when a model is configured) and the
   verification agent (when an embedding model is configured *and* a corpus has
   been ingested) run in parallel against the same `extracted_text`, each
   producing an `AgentFinding` — never prose, never a verdict of their own. The
   verification agent's findings carry the `source`/`url` of the corpus chunks they
   relied on; an agent whose job simply doesn't apply (nothing relevant in the
   corpus) is "not applicable", which is deliberately *not* treated as a failure.
4. `aggregate` fuses both findings with fixed arithmetic: a critical rule fires,
   or it doesn't; failures floor at `CAUTION`; otherwise a weighted score decides
   `SCAM`/`CAUTION`/`SAFE` (the full reasoning is decisions 2–6 in
   `DESIGN_DECISIONS.md`).
5. `reporting_router` maps the verdict (and `money_already_lost`, if set) to an
   entry in `OFFICIAL_CHANNELS` — never anything model-generated.
6. `respond` resolves i18n keys into the final message, and
   `output_validator` structurally re-checks every phone/URL against
   `OFFICIAL_CHANNELS` before the response leaves the system — if that check ever
   fails, the entire response is replaced with a hand-written static fallback,
   not patched.

`POST /v1/check/stream` is the same pipeline as `/v1/check` but streams
newline-delimited JSON events as it runs (which checks exist, each one finishing,
then the final result), so a slow model is a visible progress list rather than a
blank screen. A critical-rule `SCAM` is also sent immediately — it can't be
softened by any model, so it can never be contradicted by the final result;
a non-critical result is never shown early.

`GET /healthz` reports which agents are actually active
(`active_agents`), whether vision is available, and — if degraded — the specific
reason (`degraded_reason`), so a missing `MODEL_API_KEY` and a genuinely broken
model are never presented the same way. Every `/v1/check` response carries
`checks_run`, so a rules-only answer is never mistaken for the full pipeline.

## Setup from a fresh clone

Want the pattern agent (LLM classification) and vision (screenshot input) online
from the start, not just the rules-only path? Configure [`.env`](#env) *before*
starting `uvicorn` below — a running server only reads it once, at startup, and
does not pick up changes without a restart (see the `.env` section for why).

### SQLite (fastest — no Docker)

Verified end-to-end against this exact repo state, not just written from memory
of how it should work.

```bash
pip install -e ".[dev]"
DATABASE_URL="sqlite+aiosqlite:///./dev.db" uvicorn api.main:app --reload
```

```bash
curl -s http://127.0.0.1:8000/healthz
curl -s -X POST http://127.0.0.1:8000/v1/check \
  -F "text=Enter your UPI PIN to receive the refund of Rs 500"
```
Verified: tables auto-create on startup (`core/memory/repo.py::init_models`), the
API comes up, and a UPI-PIN message correctly returns `SCAM` with
`R001_PIN_TO_RECEIVE` and the Chakshu reporting channel — with no `MODEL_API_KEY`
set at all, i.e. the rules-only path with nothing else configured.

### Postgres (`docker-compose.yml`)

```bash
docker compose up -d
DATABASE_URL="postgresql+asyncpg://suraksha:suraksha@localhost:5432/suraksha" \
  alembic upgrade head
DATABASE_URL="postgresql+asyncpg://suraksha:suraksha@localhost:5432/suraksha" \
  uvicorn api.main:app --reload
```
The compose file pulls `pgvector/pgvector:pg16` specifically (not plain
`postgres`) — pgvector is unused until M6's `corpus_chunks` table exists, but the
image is adopted now so switching later never means a data migration.

Verified end-to-end once Docker's daemon actually came up (it had not, across
many earlier attempts in the sandbox this was first written in — `docker info`
hung indefinitely rather than erroring cleanly, so this took persistence, not
just a retry): `docker compose up -d`, `alembic upgrade head`, and `uvicorn`
all exactly as documented above, against the real container. Confirmed the
`reasons`/`evidence` columns resolve to genuine `jsonb` on Postgres (not the
plain `JSON` SQLite falls back to — `core/memory/models.py::JSONType`'s
`.with_variant(JSONB(), "postgresql")` doing its job), and that a `SCAM`
verdict for a UPI-PIN message actually persisted — queried the `cases` and
`rules_fired` rows back out of Postgres directly, not just trusted a 200
response. One environment-specific wrinkle, not a project bug: this machine
already had an unrelated project's Postgres container bound to host port
5432, so verification used a temporary, uncommitted port override
(`docker-compose.override.yml`, `5433:5432`) rather than touching that
container — `docker-compose.yml` itself is unchanged and correct for a real
fresh clone with no such conflict.

That verification predates M6. For M6, Docker Desktop would not start on the machine
this was built on (a stale `dockerInference` socket file), so the pgvector path was
verified against a **real PostgreSQL 16.2 with pgvector 0.6.2** (the binaries bundled
in the `pgserver` wheel, run in WSL, connected over TCP with asyncpg) instead of the
`pgvector/pgvector:pg16` image: 17/17 checks — the `vector` extension enabled by
`init_models`, a `vector(768)` column via both `create_all` and migration `0002`, the
hnsw cosine index, ingest of real `gemini-embedding-001` vectors through asyncpg,
re-ingest replacing not duplicating, `<=>` retrieval scores matching brute-force
cosine over the same stored vectors to within 5e-8, the relevance floor, and
`alembic downgrade`/`upgrade` round-tripping. What that does **not** cover is
`docker-compose.yml` itself and the exact image build (a different Postgres/pgvector
patch version); run `docker compose up -d && alembic upgrade head` once Docker works
to close that last gap.

Either path also works with `python -m suraksha check "<message>"` directly, with
no server running at all.

### `.env`

Copy [`.env.example`](.env.example) to `.env` and fill in `MODEL_API_KEY` (Gemini)
to bring the pattern agent and vision extraction online — both stay honestly
unavailable, not silently degraded, without it (`SURAKSHA_OFFLINE=1` forces the
same rules-only mode even with a key present). Get a free Gemini API key at
[aistudio.google.com/apikey](https://aistudio.google.com/apikey); leave
`MODEL_NAME` blank in `.env` to use the code default (`gemini-flash-latest`, a
floating alias — see `docs/CLAUDE.md`).

`.env` is loaded once, at import time, by `core/config.py`, imported first by
every entry point (`api/main.py`, `migrations/env.py`, `evals/run_evals.py`,
`suraksha/cli.py`, `scripts/warm_demo_cache.py`) — see `DESIGN_DECISIONS.md` decision 9 and `BUGS_FOUND.md` bug
8 for why getting this list complete took two separate passes. **Create or edit
`.env` before starting `uvicorn`, not after** — a server that's already running
never re-reads it; if you started the server first, stop it (Ctrl-C) and restart.

### Verification agent / RAG corpus (optional)

The verification agent checks a message's claims against documents you ingest,
and cites them. It is **off until you opt in**, and honestly absent (never a
registered-but-always-"unknown" agent) until all of these hold: a healthy
`MODEL_API_KEY`, `EMBEDDING_MODEL_NAME` set in `.env` (e.g. `gemini-embedding-001`
— deliberately no default, so it can't silently build an empty index), and a
non-empty corpus.

```bash
python -m suraksha ingest domains/suraksha/corpus   # idempotent: re-running replaces, never duplicates
```

Then restart `uvicorn`; `GET /healthz` lists `verification` in `active_agents`.
**What ships in `domains/suraksha/corpus/` is three clearly marked PLACEHOLDER
summaries, not regulator text** — replace them with the real RBI / NPCI / DoT
documents listed in [`domains/suraksha/corpus/README.md`](domains/suraksha/corpus/README.md)
before trusting a citation. On SQLite retrieval is brute-force cosine in Python;
on Postgres it uses pgvector (`<=>`, hnsw index from migration `0002`).

Quota: ingestion makes one batched embedding request per document, and each
*uncached* check makes one embedding request plus, when the message is relevant to
the corpus, one extra model call. Google's docs say limits are per model and per
project but don't say whether embedding requests share the free-tier daily quota with
text generation. Observed on this project's key: with the **generation** quota fully
exhausted (a 429 naming `generate_content_free_tier_requests`, limit 20/day, per
model), embedding requests kept succeeding — so they are metered separately, though
that is an observation, not a documented guarantee.

### Web UI (optional)

A React frontend lives in [`web/`](web) and talks to the API you started above —
it needs a backend already running on port 8000 (`web/vite.config.js`'s dev-server
proxy forwards `/v1` and `/healthz` there, hardcoded) before you start it:

```bash
cd web
npm install
npm run dev
```

Open the URL it prints (`http://localhost:5173`). The form calls
`POST /v1/check/stream`, so you see each check's progress as it runs, and a
language selector (**Auto-detect / English / தமிழ் / हिन्दी**) controls the
language the page and the answer are shown in. Auto-detect is usually right; the
selector exists because detection is sometimes wrong and the user knows better.
Choosing a language changes the *output* language and can only **add** rule
coverage, never remove it — a Hindi scam with "Tamil" selected is still caught
(this was a real bug, found by driving the UI: `docs/BUGS_FOUND.md` bug 12).
Reporting-channel names, phone numbers and URLs are never translated.

Verified live (real `gemini-embedding-001` embeddings and a real model, a throwaway
database): the verification agent registers and appears in `/healthz`; a Hindi PIN
scam was grounded against the *English* placeholder guidance, produced
`V010_CONTRADICTS_OFFICIAL_GUIDANCE`, cited the document and answered in Hindi; an
ordinary message scored below the relevance floor and the agent reported itself
"not applicable" instead of flooring the verdict; the ambiguous subscription-renewal
message that exposed the aggregator gap (pattern `suspicious`, rules `benign`, fused
score 0.283) now comes back `CAUTION`; and a critical-rule `SCAM` appeared as a
provisional verdict 0.04s into the request. One caveat — the model used was
`gemini-3.5-flash-lite`, because the default model's daily free quota was already
spent, so the *plumbing* is verified live but this is not a measurement of the default
model.

Verified in a browser against a running backend: a Hindi scam auto-detected and
rendered entirely in Hindi; the same text with Tamil forced rendered in Tamil and
was still `SCAM`; the progress list appeared mid-request; an unreachable backend
produced a plain-language message in the selected language (no stack trace, no
blank page); no horizontal overflow at 375px.

`npm run build && npm run preview` (port 4173 by default) exercises the same
proxy against the production bundle instead of the dev server — useful for
confirming a production build actually works, not just that it compiles; see
the comment on `proxy` in `web/vite.config.js` for why `preview.proxy` needed
its own config separate from `server.proxy` for this to work at all.

## Tests

```bash
pytest                      # unit + integration, no network, ~20s
pytest -m live               # needs MODEL_API_KEY: hits the real model API,
                              # consuming live quota -- see Evals below for
                              # the free-tier limits this can run into
ruff check .
mypy .
```

## Evals

```bash
python evals/run_evals.py                        # mock-llm, deterministic, no key needed
python evals/run_evals.py --mock-error-rate 0.2   # noisier stub (default 0.1)
python evals/run_evals.py --live                  # real pattern agent, needs MODEL_API_KEY
python evals/run_evals.py --live --delay 10 --limit 10  # throttled, for a tight daily quota
python evals/run_evals.py --live --retry-abstained      # re-call cached failures once the cause is fixed
```

A fully-abstained `--live` run is diagnosable without re-spending quota: each
cached case records the underlying error, and the distinct errors are printed
grouped and counted after the table (and saved as `abstention_errors` in the
results JSON) — so "10/10 abstained" reads as, say, `10x pattern: ClientError: 404
NOT_FOUND ...` rather than a mystery. A cached *abstention* is a recorded failure,
not an answer: it is reported, not silently re-called, unless you pass
`--retry-abstained`.

**`--mock-llm` measures pipeline behaviour under a stub, not model quality.** Its
pattern-agent stand-in (`evals/run_evals.py::_make_mock_pattern_caller`) is a
deterministic keyword classifier — phishing/urgency/impersonation markers →
`suspicious`, otherwise `benign` — not a model, and `--mock-error-rate` (default
0.1) deterministically flips that fraction of cases to the wrong signal (keyed on
a stable hash of the input, not `random`, so results stay reproducible in CI) so
the eval still exercises agent disagreement in the aggregator rather than quietly
assuming a perfect stand-in. What `--mock-llm` numbers actually measure is the
rules engine, aggregator, and router working together with a synthetic, imperfect
second opinion. **They say nothing about whether the real pattern agent is any
good. Only `--live`, against the real model, measures actual accuracy** — and a
live table isn't in this README yet; see
[Known limitations](#known-limitations) and
`docs/suraksha-completion-prompts.md`'s Phase 5 for why that number has to be
earned a few requests at a time against a free-tier quota, not generated in one
sitting.

The golden set ([`evals/golden/suraksha_v1.jsonl`](evals/golden/suraksha_v1.jsonl))
has 175 labelled cases — 105 scam (`upi_pin`, `kyc_phishing`, `digital_arrest`) and
70 legitimate (`bank_alert_legit`, `delivery_legit`, `marketing_legit`), including
9 image-input cases with mocked OCR extraction, and tagged by language: English
(129) plus Tamil (11), Hindi (11), Tanglish (10) and Hinglish (14). Results are
reported **per language as well as per category**, because an aggregate can hide a
0% recall in one language. It's synthetic, written for this project rather than
sampled from real victims — and the 40 non-English cases were written by the same
hands as the rule variants they exercise, with only 6–11 scam cases per language,
so read the per-language rows as a sanity check on the pipeline, **not** as an
independent estimate of real-world recall. Several are deliberately hard for the
current rules (e.g. Tamil/Hindi KYC phishing with no Latin tokens and no URL),
which is why those languages' recall is lower than English; that's measured, not
tuned away.

CI ([`.github/workflows/evals.yml`](.github/workflows/evals.yml)) runs the
mock-llm evals on every PR and fails the build if the false-negative rate rises
versus the committed baseline at
[`evals/results/baseline.json`](evals/results/baseline.json). The baseline was
regenerated once when the golden set grew to 175 cases (it had been stale since
126 cases, before the image cases and abstention scoring); it is a **mock-llm**
baseline, so it guards the pipeline (rules, aggregator, router, language
handling), not model quality — which only `--live` can measure.

<!-- EVAL_TABLE_START -->
_Generated by `python evals/run_evals.py --mock-llm` (error rate 0.10) at commit `910a2a4`. 175 cases, 6 categories._

| category | n | abstained | precision | recall | f1 | cost |
|---|---|---|---|---|---|---|
| bank_alert_legit | 23 | 0 (0.00) | n/a | n/a | n/a | 0.0 |
| delivery_legit | 21 | 0 (0.00) | n/a | n/a | n/a | 0.0 |
| digital_arrest | 33 | 0 (0.00) | 1.00 | 0.97 | 0.98 | 5.0 |
| kyc_phishing | 32 | 0 (0.00) | 1.00 | 0.88 | 0.93 | 20.0 |
| marketing_legit | 21 | 0 (0.00) | n/a | n/a | n/a | 0.0 |
| upi_pin | 45 | 0 (0.00) | 1.00 | 0.93 | 0.97 | 15.0 |
| **overall** | 175 | 0 (0.00) | 1.00 | 0.93 | 0.96 | 40.0 |

False-negative rate: **0.07** (excludes abstained cases). p95 latency: **23ms**.

Per language (same 175 cases, grouped by the language tag instead of the category):

| language | n | abstained | precision | recall | f1 | false-negative rate |
|---|---|---|---|---|---|---|
| en | 129 | 0 (0.00) | 1.00 | 0.95 | 0.97 | 0.05 |
| hi | 11 | 0 (0.00) | 1.00 | 0.88 | 0.93 | 0.12 |
| hinglish | 14 | 0 (0.00) | 1.00 | 0.82 | 0.90 | 0.18 |
| ta | 11 | 0 (0.00) | 1.00 | 0.88 | 0.93 | 0.12 |
| tanglish | 10 | 0 (0.00) | 1.00 | 1.00 | 1.00 | 0.00 |
<!-- EVAL_TABLE_END -->

The `abstained` column exists since the abstention-scoring fix (decision/bug 6 and
12) — it's `0` everywhere here because `--mock-llm` never actually times out or
hits a rate limit; it exists so a `--live` run under real network conditions can
show its abstain rate honestly instead of it being invisible inside
precision/recall. The mock pattern agent only knows English keywords, so the
non-English rows mostly reflect what the **rules** catch in those languages; they
say nothing about the real model's multilingual ability. That is also unmeasured:
the only `--live` run so far is a 3-case smoke test (3/3 correct, after retries, on
`gemini-3.5-flash-lite`) that exercised the harness and the new error recording, not
a measurement — a real `--live` run is quota-bound (20 requests/day per model).

## Known limitations

Stated plainly, not buried:

- **The multilingual layer has not been reviewed by a native speaker.** The Tamil
  and Hindi translations (`ta.json`, `hi.json`, the web UI strings) and the Tamil,
  Hindi and romanised rule variants for R001/R002/R004 were written by an AI
  assistant and tested only against hand-written samples. Expect awkward phrasing
  and missed spelling variants. Only three rules have variants; every other rule
  (R007 lookalike domain aside) is English/Latin-script only, so pure-script Tamil
  or Hindi phishing without a URL or Latin token is largely missed by the rules and
  relies on the pattern agent — whose multilingual accuracy is unmeasured.
- **Language detection is deliberately simple.** Native Tamil/Devanagari by letter
  share; romanised Tanglish/Hinglish only by a small vocabulary of marker words, so
  creative spellings read as English. When unsure it says `mixed` (which tries every
  rule variant and answers in English) rather than guessing.
- **The RAG corpus is placeholders.** The verification agent is built, tested and
  wired in, but the three documents it ships with are hand-written summaries, not
  regulator text, and none carries a URL. Until the real RBI/NPCI/DoT documents are
  ingested its citations are not authoritative, and its retrieval quality (and how
  often it correctly abstains) against a real corpus is unmeasured beyond the small
  placeholder-corpus score check described under the setup section. pgvector
  retrieval is verified on a real PostgreSQL 16.2 + pgvector 0.6.2 (see the Postgres
  section), but not on the `docker-compose.yml` image itself (Docker would not start
  here).
- **Model calls are often slower than the agents' timeouts allow.** Timed with
  `gemini-3.5-flash-lite` on the free tier, one afternoon: calls took 1.1s, 7–11s, and
  once failed with a 503 "high demand" after 7.9s — against a 4.0s limit for the
  pattern agent and 6.5s for verification. In live runs roughly half the model calls
  timed out. The system degrades as designed (honest "couldn't fully check" CAUTION;
  a critical rule still decides on its own; the UI shows which checks completed), but
  it means free-tier use will often get the rules-only answer plus a warning. The
  limits are a latency-versus-availability decision that has not been retuned on one
  afternoon's data; measure on your own key and time of day. (Opening a new client per
  call was tested as a cause and rejected: embedding calls were 0.5s either way.)
- **A "never share your PIN" warning near the word "refund" fires R001.** The
  original English rule — and, by design, its Tamil/Hindi/romanised variants — flags
  a legitimate bank warning that puts "PIN" within ~50 characters of
  "refund"/"receive" as a critical, unsoftenable `SCAM`. A negation guard was
  considered and rejected because it would also suppress scams that add "don't tell
  anyone". Pinned in `tests/test_rules_indic.py`; `docs/BUGS_FOUND.md` bug 11.
- **The golden set is synthetic, not collected.** All 175 cases were written for
  this project rather than sampled from real scam reports or real legitimate
  messages — it's a reasonable proxy for the patterns it was designed to cover,
  not a guarantee of real-world distribution.
- **No defense against adversarial drift.** Scam phrasing evolves specifically to
  evade whatever's currently being checked for; both the rules (fixed patterns)
  and the pattern agent's prompt (a fixed instruction set) are static until
  someone updates them. Nothing here detects that a new phrasing has started
  slipping through.
- **No number/domain-reputation database.** `R007_LOOKALIKE_DOMAIN` checks a URL
  against an inline allowlist of official bank domains, not against any live or
  crowdsourced blacklist of known-scam numbers or domains — a scam using an
  unlisted-but-real-looking domain and no other red flag isn't caught by that
  rule at all.
- **`SAFE` means "no red flags found," not a guarantee.** Every user-facing string
  is written to reflect that (`docs/CLAUDE.md`'s hard rule); it is never phrased
  as "this is 100% safe."

## License

[MIT](LICENSE).

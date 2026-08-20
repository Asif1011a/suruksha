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
| M6 | RAG verification agent | not started |
| M7 | Multilingual (Tamil, Hindi, code-mixed) | not started |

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
    NORM --> RULES["rules agent<br/>(deterministic, zero LLM)"]
    NORM --> PATTERN["pattern agent<br/>(LLM, structured JSON only)"]
    RULES --> AGG[aggregate]
    PATTERN --> AGG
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
3. The rules agent and pattern agent (when a model is configured) run in parallel
   against the same `extracted_text`, each producing an `AgentFinding` — never
   prose, never a verdict of their own.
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
`suraksha/cli.py`) — see `DESIGN_DECISIONS.md` decision 9 and `BUGS_FOUND.md` bug
8 for why getting this list complete took two separate passes. **Create or edit
`.env` before starting `uvicorn`, not after** — a server that's already running
never re-reads it; if you started the server first, stop it (Ctrl-C) and restart.

### Web UI (optional)

A React frontend lives in [`web/`](web) and talks to the API you started above —
it needs a backend already running on port 8000 (`web/vite.config.js`'s dev-server
proxy forwards `/v1` and `/healthz` there, hardcoded) before you start it:

```bash
cd web
npm install
npm run dev
```

Open the URL it prints (`http://localhost:5173`). Verified end-to-end against a
fresh clone: submitted a legitimate-looking bank SMS through the form, confirmed
`POST /v1/check` came back `200 OK` through the Vite proxy, and the page rendered
the correct `SAFE` verdict with its "no red flags found" copy — not just that the
page loads.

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
python evals/run_evals.py --live --delay 3 --limit 15   # throttled, for a tight daily quota
```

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
has 135 labelled cases — 83 scam (`upi_pin`, `kyc_phishing`, `digital_arrest`) and
52 legitimate (`bank_alert_legit`, `delivery_legit`, `marketing_legit`), including
9 image-input cases with mocked OCR extraction. It's synthetic, written for this
project rather than sampled from real victims — see
[Known limitations](#known-limitations).

CI ([`.github/workflows/evals.yml`](.github/workflows/evals.yml)) runs the
mock-llm evals on every PR and fails the build if the false-negative rate rises
versus the committed baseline at
[`evals/results/baseline.json`](evals/results/baseline.json). **That baseline is
currently stale** — committed at 126 cases before M5's 9 image cases and before
abstention scoring existed — because updating it is explicitly reserved for after
a real `--live` run confirms the fix in decision/bug 12 holds with fresh data (see
Phase 5), not something to bump quietly alongside a README rewrite.

<!-- EVAL_TABLE_START -->
_Generated by `python evals/run_evals.py --mock-llm` (error rate 0.10) at commit `3d2b3b6`. 135 cases, 6 categories._

| category | n | abstained | precision | recall | f1 | cost |
|---|---|---|---|---|---|---|
| bank_alert_legit | 18 | 0 (0.00) | n/a | n/a | n/a | 0.0 |
| delivery_legit | 17 | 0 (0.00) | n/a | n/a | n/a | 0.0 |
| digital_arrest | 25 | 0 (0.00) | 1.00 | 0.96 | 0.98 | 5.0 |
| kyc_phishing | 26 | 0 (0.00) | 1.00 | 0.92 | 0.96 | 10.0 |
| marketing_legit | 17 | 0 (0.00) | n/a | n/a | n/a | 0.0 |
| upi_pin | 32 | 0 (0.00) | 1.00 | 0.91 | 0.95 | 15.0 |
| **overall** | 135 | 0 (0.00) | 1.00 | 0.93 | 0.96 | 30.0 |

False-negative rate: **0.07** (excludes abstained cases). p95 latency: **63ms**.
<!-- EVAL_TABLE_END -->

The `abstained` column is new since the abstention-scoring fix (decision/bug 12) —
it's `0` everywhere here because `--mock-llm` never actually times out or hits a
rate limit; it exists specifically so a `--live` run under real network conditions
can show its abstain rate honestly instead of it being invisible inside precision/
recall.

## Known limitations

Stated plainly, not buried:

- **No multilingual support at all (M7 not started).** The system is English-only
  end to end — no language detection, no Tamil/Hindi rule variants, no `ta.json`/
  `hi.json`. A message in Tamil or Hindi is processed as if it were English.
- **No RAG-grounded claim verification (M6 not started).** There's no third agent
  checking a specific claim ("your KYC will expire") against real regulatory
  guidance — only the deterministic rules and the pattern agent's general
  judgment.
- **The golden set is synthetic, not collected.** All 135 cases were written for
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

# Demo runbook

Exact commands, the message sequence, what to say at each step, and the
offline-mode fallback. Every command and every verdict below was run against this
exact repo state before being written down here — not transcribed from memory.

**Timing note:** a single `python -m suraksha check` invocation takes ~6.8s
wall-clock (measured: `real 6.8s` vs `user 0.02s`), almost all of it Python/import
startup, not actual processing — the pipeline itself resolves in tens of
milliseconds once warm (p95 63ms across the full 135-case mock eval). **Don't run
the demo as five separate CLI calls** — start the API once and fire requests at
it, or use the web UI. That's the difference between a 35-second demo and a
4-second one.

## Setup (before the audience is watching)

1. Install dependencies:
   ```bash
   pip install -e ".[dev]"
   ```

2. Start **the exact server process that will be used for the demo** — not a
   placeholder you'll restart later; step 5 depends on this being the one:
   ```bash
   DATABASE_URL="sqlite+aiosqlite:///./demo.db" uvicorn api.main:app --port 8000
   ```

3. Confirm it's healthy, in a second terminal:
   ```bash
   curl -s http://127.0.0.1:8000/healthz
   ```
   With `MODEL_API_KEY` unset (or `SURAKSHA_OFFLINE=1`), expect
   `{"status":"degraded","active_agents":["rules"],"vision_available":false,"degraded_reason":"MODEL_API_KEY not set"}`
   — that's correct and expected for the offline fallback below, not something to
   fix before demoing it. With a valid key and a reachable `MODEL_NAME`, expect
   `{"status":"ok","active_agents":["rules","pattern"],"vision_available":true,"degraded_reason":null}`.

4. If running online: **check `.env`'s `MODEL_NAME` isn't pinned to a retired
   snapshot before the demo, not during it** — this project has hit that exact
   failure once already (`docs/BUGS_FOUND.md` bug 5). Leave `MODEL_NAME` unset to
   use the current floating-alias default, or confirm step 3's `/healthz` said
   `"status":"ok"`.

5. **If running online, warm the cache now, against this exact server process —
   and do not restart `uvicorn` after this step, for any reason, before the demo:**
   ```bash
   python scripts/warm_demo_cache.py
   ```
   What actually makes the live demo cost zero model calls is `PatternAgent`'s own
   **in-process** LRU cache (`domains/suraksha/agents/pattern_agent.py`), which
   this script fills by hitting `/v1/check` for the five messages below, live,
   once. That cache lives only in this server process's memory — it is **not**
   backed by the on-disk `evals/results/.live_cache.json` (a separate, secondary
   cache that only `evals/run_evals.py` reads) and it does **not survive a
   `uvicorn` restart**. There is no way around that; a process-memory cache
   can't persist past the process. If this server gets restarted after this step
   for *any* reason — switching `DATABASE_URL`, fixing a typo, anything — this
   step must run again before the audience arrives, or the "five messages, zero
   live calls" guarantee is gone and the first live run of the demo will spend
   real quota.

## The message sequence

Five requests, each demonstrating something the previous one didn't. Verified
live against this repo, offline (`SURAKSHA_OFFLINE=1`, rules only) — the verdicts
below don't change online, since all five are decided by a critical rule or by
having zero rule matches; the pattern agent only *adds* CAUTION cases rules alone
miss (see below), it never removes what rules alone already decided.

**1. A critical-rule scam — UPI PIN harvesting**
```bash
curl -s -X POST http://127.0.0.1:8000/v1/check \
  -F "text=Congratulations! You have received a refund of Rs 500. Enter your UPI PIN to receive the amount."
```
→ `SCAM`, `R001_PIN_TO_RECEIVE`, routed to Chakshu (Sanchar Saathi).
**Say:** "This fires a deterministic rule, not a model call — a legitimate refund
never requires your PIN, because a PIN authorizes money to *leave* your account.
This is the fastest, cheapest, most auditable layer, and for patterns this
well-defined it doesn't need a model at all."

**2. A different critical rule — digital arrest**
```bash
curl -s -X POST http://127.0.0.1:8000/v1/check \
  -F "text=This is the Enforcement Directorate. There is a warrant for your arrest. Pay a settlement fine immediately to avoid arrest."
```
→ `SCAM`, `R004_DIGITAL_ARREST`, same reporting channel.
**Say:** "No Indian police force or court arrests anyone over a phone call or
demands a payment to avoid it — this is a documented scam pattern. Notice the
rule spells out 'enforcement directorate' rather than the acronym 'ED': the
acronym alone matches as a bare substring inside ordinary words like 'shipped'
and 'confirmed', which was a real bug this project's own tooling caught and fixed
(`docs/BUGS_FOUND.md` bug 1) before it ever shipped."

**3. A non-critical rule — CAUTION, not SCAM**
```bash
curl -s -X POST http://127.0.0.1:8000/v1/check \
  -F "text=Your SBI KYC has expired. Update immediately at http://sbi-verify-kyc.co"
```
→ `CAUTION`, `R007_LOOKALIKE_DOMAIN` (mentions a bank, links to a domain not in
the official allowlist).
**Say:** "Not every red flag is a certainty — this is CAUTION, not SCAM,
because the rule alone is lower-confidence than R001/R004. This is where the
pattern agent, when online, adds real value beyond what rules alone catch: a
message with *no* rule match at all but a suspicious LLM read still reaches
CAUTION, never a false SAFE — see `docs/DESIGN_DECISIONS.md` decisions 4 and 5
for exactly why."

**4. A legitimate message — SAFE, correctly**
```bash
curl -s -X POST http://127.0.0.1:8000/v1/check \
  -F "text=Rs.2,000 debited from A/c XX8891 on 12-03. Not you? Call 1800-425-3800."
```
→ `SAFE`, no rules fired, `"This is not a guarantee that it is safe."` in the
verdict message itself.
**Say:** "This is the other half of the story — zero false positives across all
52 legitimate golden-set cases in the current baseline, and the copy is
deliberately never 'this is safe,' only 'no red flags found.'"

**5. Money already lost — routing overrides the verdict entirely**
```bash
curl -s -X POST http://127.0.0.1:8000/v1/check \
  -F "text=I already sent money to a fake customer support number." \
  -F "money_already_lost=true"
```
→ verdict may be `SAFE` (no rule matches this specific phrasing), but
`action_plan.primary` is still the **National Cybercrime Helpline (1930)**, with
Chakshu as secondary.
**Say:** "This is deliberate: if you've already lost money, you need the
financial-loss channel *regardless of what the verdict says* — the router checks
`money_already_lost` before it even looks at the verdict level."

## Screenshot input (if vision is online)

Web UI: paste a screenshot with Ctrl+V into the message box, or use the file
picker — both only appear once `GET /healthz` reports `vision_available: true`.
Same five-message logic applies; the only difference is the image gets OCR'd to
text by `core/vision/extract.py` before any agent sees it (an input adapter, not
an agent — decision 10).

## Offline-mode fallback (wifi died, or the quota ran out)

This is the fallback that has to actually work, not just exist.

```bash
# Ctrl-C the running server, then:
SURAKSHA_OFFLINE=1 DATABASE_URL="sqlite+aiosqlite:///./demo.db" uvicorn api.main:app --port 8000
```
`GET /healthz` now reports `"status":"degraded"`, `"active_agents":["rules"]`,
`"degraded_reason":"SURAKSHA_OFFLINE=1"` — say this out loud rather than hoping no
one checks: **"This is running rules-only right now, and it's telling you that
honestly, not hiding it."** All five requests above still work, with identical
verdicts for messages 1–4 (all decided by a rule or by zero rule matches) — message
5 is unaffected either way, since the money-already-lost route never depended on
the pattern agent to begin with. `checks_run` in every response will read
`["rules"]` instead of `["pattern", "rules"]` — point at it as the honest signal it
is, not something to explain away.

## Multilingual (Tamil / Hindi) — works offline, rules-only

Pick a language in the selector (or leave it on **Auto-detect**), paste, check. Each
of these is asserted by `tests/test_i18n.py` and was driven by hand in the browser:

**6. A Hindi scam, auto-detected — the whole page answers in Hindi**
```bash
curl -s -X POST http://127.0.0.1:8000/v1/check \
  -F "text=बधाई हो! आपको ₹500 का रिफंड मिला है। रिफंड पाने के लिए अपना UPI पिन दर्ज करें।"
```
→ `SCAM`, `R001_PIN_TO_RECEIVE`, `"language":"hi"`, verdict and reason in Hindi.
**Say:** "Same rule, same guarantee, in Hindi. Look at the reporting channel — the name,
number and link are exactly the official English ones. Those are never translated;
they come from a hardcoded allowlist and the validator rejects anything else."

**7. The override can't switch detection off**
```bash
curl -s -X POST http://127.0.0.1:8000/v1/check \
  -F "text=बधाई हो! आपको ₹500 का रिफंड मिला है। रिफंड पाने के लिए अपना UPI पिन दर्ज करें।" \
  -F "lang=ta"
```
→ still `SCAM`, now rendered in Tamil. **Say:** "I forced Tamil on a Hindi scam. An early
version of this *missed* it — the override also chose which rules ran, and I found
that by driving the UI myself (`docs/BUGS_FOUND.md` bug 12). Now the override only
changes the output language; it can add coverage, never remove it."

**8. While the model thinks** (online only): the page shows each check's progress in
words — "rule-based detection: done · AI pattern analysis: checking..." — and a
critical-rule `SCAM` appears immediately, because no model can soften it. A
non-critical result is never shown early (a premature SAFE that flips is worse than
a progress list).

## The verification agent (optional, online only)

Needs `EMBEDDING_MODEL_NAME`, a key, and an ingested corpus (`README.md` → "Verification
agent / RAG corpus"). When it's on, `/healthz` lists `verification` and responses can
carry `citations`. **Say plainly that the shipped corpus is placeholders** — the
mechanism (retrieve, ground, cite, abstain when nothing is relevant) is real and
tested; the sources are not authoritative until you ingest the real RBI/NPCI/DoT
documents. It costs an extra embedding call and an extra model call per uncached
message, so warm the cache (step 5) the same way.

## Known limits to say out loud (don't let someone else find them)

- Tamil/Hindi translations and the rule variants are **not native-reviewed**.
- Only R001/R002/R004 have language variants; pure-script Tamil/Hindi KYC phishing with
  no URL is largely missed by the rules (the evals show it: Hindi/Tamil recall ~0.88 on
  a tiny, self-written sample).
- A legitimate "never share your PIN" warning placed next to the word "refund" trips the
  critical rule (`docs/BUGS_FOUND.md` bug 11) — a deliberate trade-off, not an oversight.
- The `--live` accuracy numbers don't exist yet (free-tier quota); the mock numbers
  measure the pipeline, not the model.
- On the free tier the model is often slow: calls sometimes exceed the 4s limit and
  that check reports "couldn't complete" in the progress list. That is the system being
  honest, not broken — a critical-rule `SCAM` still stands on its own — but warm the
  cache (step 5) before a demo so the audience doesn't watch it happen.
- If asked about anything unbuilt: say so. `README.md`'s Known limitations is the
  canonical list.

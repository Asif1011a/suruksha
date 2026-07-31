# SurakshaAgent — System Architecture

**Version 1.0 · Multi-agent fraud protection assistant**

---

## 0. The one design decision everything follows from

The system is split into two layers:

| Layer | What it is | Reused across projects? |
|---|---|---|
| **Core** | Orchestration, agent contract, RAG, vision, memory, guardrails, evals | Yes — every future hackathon |
| **Domain pack** | Suraksha-specific agents, rulepack, corpus, prompts, UI copy | No — swapped per project |

The Core never imports from the domain pack. The domain pack registers itself into the Core.
If you get this boundary right, your next hackathon is a weekend of work instead of a week.

**Test for the boundary:** could you build a legal assistant on this Core by adding only a new folder under `domains/`? If yes, the boundary is correct.

---

## 1. Repository structure

```
suraksha/
├── core/                          # domain-agnostic, reusable
│   ├── orchestrator/
│   │   ├── graph.py               # LangGraph graph builder
│   │   ├── state.py               # CaseState schema
│   │   └── aggregator.py          # deterministic verdict fusion
│   ├── agents/
│   │   ├── base.py                # Agent ABC + AgentFinding contract
│   │   └── registry.py            # plugin registry
│   ├── rag/
│   │   ├── ingest.py              # chunk + embed a corpus
│   │   └── retrieve.py            # pgvector similarity search
│   ├── vision/
│   │   └── extract.py             # image -> structured text + entities
│   ├── rules/
│   │   └── engine.py              # YAML rulepack evaluator (no LLM)
│   ├── memory/
│   │   ├── models.py              # SQLAlchemy models
│   │   └── repo.py
│   ├── guardrails/
│   │   ├── input_filters.py       # PII redaction before logging
│   │   └── output_validator.py    # blocks unsafe/ungrounded output
│   ├── evals/
│   │   ├── harness.py
│   │   └── metrics.py
│   └── telemetry/
│       └── tracing.py             # LangSmith hooks
│
├── domains/
│   └── suraksha/
│       ├── agents/
│       │   ├── pattern_agent.py
│       │   ├── rules_agent.py
│       │   ├── verification_agent.py
│       │   └── reporting_agent.py
│       ├── rulepacks/
│       │   ├── upi.yaml
│       │   ├── kyc_phishing.yaml
│       │   └── digital_arrest.yaml
│       ├── corpus/                # RBI / NPCI / DoT source docs
│       ├── constants.py           # HARDCODED reporting channels
│       ├── prompts/
│       └── register.py            # wires agents into the Core registry
│
├── api/
│   ├── main.py                    # FastAPI app
│   ├── routes/
│   └── schemas.py                 # Pydantic request/response
│
├── web/                           # React PWA
│
├── evals/
│   ├── golden/                    # labeled JSONL test sets
│   └── run_evals.py
│
├── migrations/                    # Alembic
├── docker-compose.yml
└── .github/workflows/evals.yml    # CI gate
```

---

## 2. The agent contract

This is the most important file in the project. Everything else is replaceable.

```python
# core/agents/base.py
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Literal

Signal = Literal["benign", "suspicious", "malicious", "unknown"]

@dataclass
class Reason:
    code: str            # "R004_DIGITAL_ARREST" — stable, machine-readable
    message_key: str     # i18n key, NOT a hardcoded English string
    params: dict = field(default_factory=dict)

@dataclass
class Evidence:
    source: str          # "rulepack:upi.yaml#R001" or "corpus:rbi_advisory_2024"
    url: str | None = None
    excerpt: str | None = None

@dataclass
class AgentFinding:
    agent: str
    signal: Signal
    confidence: float            # 0.0 – 1.0
    reasons: list[Reason]
    evidence: list[Evidence]
    latency_ms: int
    error: str | None = None     # set when signal == "unknown"

class Agent(ABC):
    name: str
    handles: set[str]            # {"text", "image", "call_description"}

    @abstractmethod
    async def run(self, state: "CaseState") -> AgentFinding: ...
```

**Why this matters:** the aggregator only ever sees `AgentFinding`. It has no idea whether a finding came from an LLM, a regex, a database lookup, or a vision model. That is what makes the Core reusable — and it's a genuinely good answer to "how did you design for extensibility?"

Rules:
- An agent **never** returns free-form prose. Prose is generated at the very end, from `Reason` codes.
- An agent **never** raises. It catches, returns `signal="unknown"` with `error` set.
- An agent **never** knows the final verdict. Only the aggregator decides.

---

## 3. Orchestrator state

```python
# core/orchestrator/state.py
import operator
from typing import Annotated, TypedDict, Literal

class RawInput(TypedDict):
    kind: Literal["text", "image", "call_description"]
    text: str | None
    image_ref: str | None        # object storage key, never raw bytes in state

class Entities(TypedDict):
    urls: list[str]
    upi_vpas: list[str]
    phone_numbers: list[str]
    amounts: list[float]
    claimed_sender: str | None   # "SBI", "police", "courier"

class CaseState(TypedDict):
    case_id: str
    trace_id: str
    raw_input: RawInput
    language: str                        # "ta" | "hi" | "en" | "mixed"
    extracted_text: str
    entities: Entities
    money_already_lost: bool
    findings: Annotated[list, operator.add]   # parallel-safe append
    verdict: dict | None
    action_plan: dict | None
```

`Annotated[list, operator.add]` is the key line — it lets parallel agent nodes append findings concurrently without clobbering each other. Without it, whichever node finishes last wins and you silently lose findings.

---

## 4. The graph

```
                    ┌──────────┐
                    │  ingest  │   validate, hash user, create case row
                    └────┬─────┘
                         │
                    ┌────▼──────┐
                    │ normalize │   vision if image · language detect
                    └────┬──────┘   entity extraction (URLs, VPAs, amounts)
                         │
         ┌───────────────┼───────────────┐        ← PARALLEL FAN-OUT
         │               │               │
   ┌─────▼─────┐   ┌─────▼─────┐   ┌─────▼──────┐
   │  rules    │   │  pattern  │   │verification│
   │  agent    │   │  agent    │   │   agent    │
   │ (no LLM)  │   │  (LLM+CV) │   │   (RAG)    │
   └─────┬─────┘   └─────┬─────┘   └─────┬──────┘
         └───────────────┼───────────────┘
                         │
                   ┌─────▼──────┐
                   │ aggregate  │   deterministic fusion → verdict
                   └─────┬──────┘
                         │
                   ┌─────▼──────────┐
                   │ reporting      │   decision table → official channel
                   │ router         │   (hardcoded allowlist only)
                   └─────┬──────────┘
                         │
                   ┌─────▼──────┐
                   │  respond   │   render reasons in user's language
                   └────────────┘   output validator runs here
```

```python
# core/orchestrator/graph.py
from langgraph.graph import StateGraph, START, END

def build_graph(agents: list[Agent]):
    g = StateGraph(CaseState)
    g.add_node("ingest", ingest_node)
    g.add_node("normalize", normalize_node)

    for a in agents:
        g.add_node(a.name, make_agent_node(a))

    g.add_node("aggregate", aggregate_node)
    g.add_node("reporting_router", reporting_router_node)
    g.add_node("respond", respond_node)

    g.add_edge(START, "ingest")
    g.add_edge("ingest", "normalize")

    # fan out / fan in
    for a in agents:
        g.add_edge("normalize", a.name)
        g.add_edge(a.name, "aggregate")

    g.add_edge("aggregate", "reporting_router")
    g.add_edge("reporting_router", "respond")
    g.add_edge("respond", END)
    return g.compile(checkpointer=postgres_checkpointer)
```

Note the agents are passed in, not imported. The graph builder has zero knowledge of Suraksha.

**Timeout policy:** each agent node runs under `asyncio.wait_for(..., timeout=2.5s)`. A timeout produces `signal="unknown"`, not a crash. The system must degrade, never fail.

---

## 5. The rules agent (deterministic — build this first)

No LLM. Fast, free, explainable, and incapable of hallucinating.

```yaml
# domains/suraksha/rulepacks/upi.yaml
- id: R001_PIN_TO_RECEIVE
  severity: critical
  signal: malicious
  confidence: 1.0
  message_key: rule.pin_to_receive
  when:
    all:
      - text_matches: "(pin|पिन).{0,40}(receive|credit|refund|cashback)"
      - not: { entity_present: merchant_verified }

- id: R002_SCREEN_SHARE
  severity: critical
  signal: malicious
  confidence: 0.97
  message_key: rule.screen_share
  when:
    any:
      - text_contains_any: ["anydesk", "teamviewer", "quicksupport", "screen share"]

- id: R004_DIGITAL_ARREST
  severity: critical
  signal: malicious
  confidence: 0.98
  message_key: rule.digital_arrest
  when:
    all:
      - text_matches: "(police|cbi|ed|court|customs|warrant|arrest)"
      - text_matches: "(pay|transfer|fine|settlement|bail)"

- id: R007_LOOKALIKE_DOMAIN
  severity: high
  signal: suspicious
  confidence: 0.75
  message_key: rule.lookalike_domain
  when:
    all:
      - claims_bank: true
      - url_domain_not_in: bank_domain_allowlist
```

Each rule ID appears verbatim in the final explanation, in your traces, and in your eval reports. When something misfires you know exactly which line to fix — you are not re-prompting an LLM and hoping.

---

## 6. Aggregation — the part interviewers will probe

```python
# core/orchestrator/aggregator.py
CRITICAL_OVERRIDE = True

def aggregate(findings: list[AgentFinding]) -> Verdict:
    # 1. A fired critical rule is absolute. No LLM can soften it.
    if any(f.agent == "rules" and f.signal == "malicious"
           and f.confidence >= 0.95 for f in findings):
        return Verdict(level="SCAM", score=1.0, driver="rules")

    # 2. Fail-safe: if any agent errored, we cannot say SAFE.
    if any(f.signal == "unknown" for f in findings):
        floor = "CAUTION"
    else:
        floor = "SAFE"

    # 3. Weighted fusion of the rest
    weights = {"rules": 0.5, "pattern": 0.3, "verification": 0.2}
    score = sum(w * signal_value(f.signal) * f.confidence
                for f in findings if (w := weights.get(f.agent)))

    level = ("SCAM" if score >= 0.70 else
             "CAUTION" if score >= 0.35 else floor)
    return Verdict(level=level, score=score, driver="fusion")
```

Three defensible decisions here, and you should be able to say all three out loud:

1. **Deterministic rules outrank the LLM.** The LLM can raise suspicion; it can never clear something a hard rule flagged. This makes the worst-case behaviour bounded.
2. **Fusion is arithmetic, not "ask an LLM to decide."** It is auditable, reproducible, and testable. Asking a model to judge other models' output is unfalsifiable.
3. **Failure biases toward caution.** A degraded system says "I can't verify this," never "safe." In a fraud tool the asymmetry of harm is total: a false alarm costs annoyance, a false negative costs someone's savings.

---

## 7. Reporting router — the differentiating feature

Not an LLM. A decision table over a frozen constant.

```python
# domains/suraksha/constants.py  — NEVER model-generated
OFFICIAL_CHANNELS = {
    "financial_loss": {
        "name": "National Cybercrime Helpline",
        "phone": "1930",
        "url": "https://cybercrime.gov.in",
        "urgency": "immediate",
    },
    "suspected_fraud_comm": {
        "name": "Chakshu (Sanchar Saathi)",
        "url": "https://sancharsaathi.gov.in/sfc",
    },
    "commercial_spam": {
        "name": "TRAI DND",
        "phone": "1909",
        "note_key": "note.dnd_three_day_window",
    },
    "lost_phone": {
        "name": "CEIR",
        "url": "https://ceir.gov.in",
    },
}

EVIDENCE_CHECKLIST = [
    "checklist.call_log_screenshot",
    "checklist.messages",
    "checklist.upi_confirmation",
    "checklist.bank_debit_alert",
    "checklist.do_not_delete_until_ack",
]
```

```python
def route(state) -> ActionPlan:
    if state["money_already_lost"]:
        return ActionPlan(primary="financial_loss",
                          secondary="suspected_fraud_comm",
                          checklist=EVIDENCE_CHECKLIST)
    if state["verdict"]["level"] in ("SCAM", "CAUTION"):
        return ActionPlan(primary="suspected_fraud_comm")
    if is_marketing(state):
        return ActionPlan(primary="commercial_spam")
    return ActionPlan(primary=None)
```

**Non-negotiable guardrail:** the output validator asserts every phone number and URL in the final response exists in `OFFICIAL_CHANNELS`. If not, the response is discarded and a static fallback is served. A hallucinated helpline number in a fraud app is not a bug — it is the single worst thing this system could do.

---

## 8. Database schema

```sql
CREATE TABLE cases (
  id            UUID PRIMARY KEY,
  user_hash     TEXT NOT NULL,          -- salted hash; never a raw identifier
  created_at    TIMESTAMPTZ DEFAULT now(),
  input_kind    TEXT NOT NULL,
  language      TEXT,
  verdict_level TEXT,
  verdict_score REAL,
  latency_ms    INT,
  trace_id      TEXT
);

CREATE TABLE findings (
  id         BIGSERIAL PRIMARY KEY,
  case_id    UUID REFERENCES cases(id) ON DELETE CASCADE,
  agent      TEXT NOT NULL,
  signal     TEXT NOT NULL,
  confidence REAL,
  reasons    JSONB,
  evidence   JSONB,
  latency_ms INT
);

CREATE TABLE rules_fired (
  case_id UUID REFERENCES cases(id) ON DELETE CASCADE,
  rule_id TEXT NOT NULL
);

CREATE TABLE corpus_chunks (
  id        BIGSERIAL PRIMARY KEY,
  source    TEXT NOT NULL,
  url       TEXT,
  text      TEXT NOT NULL,
  embedding VECTOR(768)
);
CREATE INDEX ON corpus_chunks USING hnsw (embedding vector_cosine_ops);

CREATE TABLE feedback (
  case_id    UUID REFERENCES cases(id) ON DELETE CASCADE,
  user_label TEXT,                      -- "was_scam" | "was_legit"
  note       TEXT,
  created_at TIMESTAMPTZ DEFAULT now()
);
```

**Privacy decisions to state explicitly in your report:**
- Raw message text is retained only if the user opts in to contribute it to the eval set.
- Images are deleted after extraction; only the extracted text persists.
- `user_hash` is a salted hash. No phone numbers, no contact upload, ever.

The `feedback` table is not decoration — it is how your golden eval set grows from real usage. That closed loop is the difference between a demo and a system.

---

## 9. API

```
POST /v1/check
  multipart: text?: str, image?: file, money_lost?: bool, lang?: str
  → 200 { case_id, verdict: {level, score}, reasons[], action_plan, trace_id }

GET  /v1/case/{case_id}      → full findings breakdown (the "why" view)
POST /v1/feedback            → { case_id, user_label, note? }
GET  /healthz                → liveness + model reachability
```

Target: **p95 under 3 seconds.** Rules agent alone returns in under 50 ms, so ship a provisional verdict from rules immediately and stream the refinement. That's a real UX advantage over waiting on an LLM round trip, and it's cheap to build once the rules agent exists.

---

## 10. Eval harness — your actual differentiator

```jsonl
{"id":"e001","input":"Your KYC expired, update now http://sbi-verify.co","lang":"en","label":"scam","category":"kyc_phishing"}
{"id":"e002","input":"Rs.2,000 debited from A/c XX8891 on 12-03. Not you? Call 1800...","lang":"en","label":"legit","category":"bank_alert"}
{"id":"e003","input":"Sir unga account block aagidum, PIN enter pannunga","lang":"mixed","label":"scam","category":"upi_pin"}
```

Metrics, per category:

```python
FN_WEIGHT = 5.0   # a missed scam costs money; a false alarm costs annoyance

weighted_cost = FN_WEIGHT * false_negatives + false_positives
```

Report precision, recall, F1 **and** weighted cost. Track p95 latency. Include hard negatives — real bank alerts that sound urgent — because a classifier that flags everything scores well on recall and is useless.

**CI gate** (`.github/workflows/evals.yml`): the build fails if false-negative rate rises versus the previous commit. This one file is worth more in an interview than any feature, because almost no student candidate has automated quality regression on an LLM system.

---

## 11. Build order

Do not build this in the order it's documented. Build it in this order:

| Milestone | Deliverable | Why this order |
|---|---|---|
| **M0** | Rules engine + CLI. **Zero LLM.** | A working, useful, explainable product on day one. De-risks everything. |
| **M1** | FastAPI + `/v1/check` + Postgres | Real service boundary, real persistence |
| **M2** | Aggregator + reporting router + minimal web UI | Now it's demoable end to end |
| **M3** | Pattern agent (LLM) behind the agent contract | First LLM — slots in without touching the graph |
| **M4** | Eval harness + golden set + CI gate | Before adding more agents, prove the ones you have work |
| **M5** | Vision agent (screenshots) | Highest demo impact per unit effort |
| **M6** | RAG verification agent | Most complex, least essential — last |
| **M7** | Multilingual (Tamil, Hindi, code-mixed) | Where your research angle lives |

If you run out of time at M4, you still have a complete, honest, defensible project. That is the point of this ordering.

---

## 12. Stack summary

| Layer | Choice | Reason |
|---|---|---|
| Orchestration | LangGraph | Explicit state, parallel fan-out, checkpointing |
| Model | Claude / Gemini Flash for pattern; none for rules | Cost and latency where reasoning isn't needed |
| Vision | Multimodal model | Screenshot → structured text |
| Vector store | Postgres + pgvector | One database, not two |
| API | FastAPI + Pydantic | Async, typed, auto OpenAPI |
| Frontend | React PWA | Installable, offline-tolerant, no app store |
| Tracing | LangSmith | Per-agent latency and failure visibility |
| CI | GitHub Actions | Eval regression gate |
| Deploy | Docker + Fly/Render, Neon/Supabase for Postgres | Free tier viable |

---

## 13. Known limitations — state these openly

Naming your own weaknesses is what separates an engineer from a demo.

1. **Code-mixed language detection is unsolved.** Tanglish and Hinglish will break naive classifiers. Report per-language metrics separately; do not hide behind an aggregate number.
2. **The eval set is synthetic plus collected, not sampled from real victims.** You cannot ethically A/B test on people being defrauded. Say so.
3. **Adversarial drift.** Scammers adapt. A static rulepack decays. The feedback loop mitigates this; it does not solve it.
4. **No number-reputation database.** Caller-ID products have 450M users feeding theirs. You are not competing there and should not claim to be.
5. **"Safe" means "no red flags found."** It is not a guarantee, and the UI copy must never imply otherwise.

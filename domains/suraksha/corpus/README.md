# Corpus for the verification (RAG) agent

The verification agent (`domains/suraksha/agents/verification_agent.py`) checks
the claims in a message against the documents in this directory. It is only as
good as what is here: it can cite a source, so the sources have to be real.

## What ships today: placeholders only

The three `placeholder_*.md` files are **hand-written summaries of widely
published, general principles, not quotations from any regulator**. Each is
headed `PLACEHOLDER` and carries no URL on purpose. They exist so the pipeline
(ingest -> retrieve -> verify -> cite) is testable end to end before the real
documents are added. **Replace them before relying on the citations.**

## Documents that belong here (public sources)

Download the current official text, save each as `.md` or `.txt` with the
front matter shown below, and re-run `python -m suraksha ingest
domains/suraksha/corpus` (re-ingesting a document replaces its chunks).

| Document | Where it comes from |
|---|---|
| RBI Master Direction on KYC | rbi.org.in (Master Directions) |
| RBI guidance on digital payment security controls / customer protection in unauthorised electronic transactions | rbi.org.in (Notifications / Master Directions) |
| RBI public-awareness material on frauds ("RBI Kehta Hai", BE(A)WARE booklet) | rbi.org.in (Financial Literacy / Awareness) |
| NPCI UPI safety and UPI PIN guidance, UPI FAQs | npci.org.in (UPI -> Safety / FAQs) |
| DoT / Sanchar Saathi guidance on reporting suspected fraud communications (Chakshu) | sancharsaathi.gov.in |
| MHA / I4C cyber-fraud advisories ("digital arrest" etc.) | cybercrime.gov.in, pib.gov.in |
| TRAI regulations on unsolicited commercial communication / DND | trai.gov.in |

Deep links are deliberately not listed: URLs on those sites move. Use the live
page you downloaded the text from as the `url:` value.

## File format

```
---
source: RBI Master Direction on KYC (2016, as amended)
url: https://www.rbi.org.in/...      # the page you got it from
---
# Optional headings are kept as context for the chunks beneath them

Paragraphs are chunked on headings, then paragraph, then sentence boundaries,
never mid-sentence, with a one-sentence overlap between neighbouring chunks.
```

- `source:` is also the idempotency key: re-ingesting a file with the same
  `source` replaces its chunks. Without front matter, `source` defaults to the
  file name and `url` to none. `README*` files are never ingested.
- `url:` must be a plain `https://` URL with a host and no credentials or
  whitespace; ingestion refuses anything else. A citation's URL reaches users,
  and at response time it is also checked against the set of URLs actually
  stored in this corpus (never against the reporting-channel list), so a model
  cannot invent one. That guarantees provenance, not that the document's author
  chose an honest link: **you are the trust root for what you put in this
  directory.**

## Configuring embeddings

`EMBEDDING_MODEL_NAME` must be set in `.env` (e.g. `gemini-embedding-001`),
alongside `MODEL_API_KEY`. If it is unset, ingestion fails loudly rather than
building an empty index, and the verification agent stays unregistered (it
never appears in `/healthz`'s `active_agents`).

Ingestion makes one batched embedding request per document. Whether embedding
requests draw on the same free-tier daily quota as text generation is **not
stated in Google's published docs** (they say only that limits vary by model and
apply per project) -- check your own usage before ingesting a large corpus.

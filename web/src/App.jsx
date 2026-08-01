import { useState } from "react";

// Verdict is never conveyed by colour alone: each level also gets a distinct
// symbol, a text label, and its own border style (solid/dashed/thin) in App.css.
const VERDICT_META = {
  SCAM: { label: "SCAM", symbol: "⛔" },
  CAUTION: { label: "CAUTION", symbol: "⚠" },
  SAFE: { label: "SAFE", symbol: "✓" },
};

function VerdictCard({ verdict, message }) {
  const meta = VERDICT_META[verdict.level] ?? VERDICT_META.CAUTION;
  return (
    <div className={`verdict-card verdict-${verdict.level.toLowerCase()}`} role="status" aria-live="polite">
      <span className="verdict-symbol" aria-hidden="true">
        {meta.symbol}
      </span>
      <span className="verdict-label">{meta.label}</span>
      <p className="verdict-message">{message}</p>
    </div>
  );
}

function ReasonsList({ reasons }) {
  if (!reasons.length) {
    return <p className="reasons-empty">No specific red flags were matched.</p>;
  }
  return (
    <ul className="reasons-list">
      {reasons.map((r) => (
        <li key={r.code}>{r.message}</li>
      ))}
    </ul>
  );
}

const CHECK_LABELS = { rules: "rule-based detection", pattern: "AI pattern analysis" };

function ChecksRunNote({ checksRun }) {
  const ran = checksRun.map((c) => CHECK_LABELS[c] ?? c);
  const patternMissing = !checksRun.includes("pattern");
  return (
    <p className="checks-run">
      Checks run: {ran.length ? ran.join(", ") : "none"}
      {patternMissing && " -- AI pattern analysis was not available for this check, rule-based detection only."}
    </p>
  );
}

function Channel({ channel, heading }) {
  if (!channel) return null;
  return (
    <div className="channel">
      <h3>{heading}</h3>
      <p className="channel-name">{channel.name}</p>
      {channel.phone && (
        <p>
          Phone: <a href={`tel:${channel.phone}`}>{channel.phone}</a>
        </p>
      )}
      {channel.url && (
        <p>
          <a href={channel.url} target="_blank" rel="noreferrer">
            {channel.url}
          </a>
        </p>
      )}
    </div>
  );
}

export default function App() {
  const [text, setText] = useState("");
  const [moneyLost, setMoneyLost] = useState(false);
  const [status, setStatus] = useState("idle"); // idle | loading | done | error
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);

  async function handleSubmit(event) {
    event.preventDefault();
    if (!text.trim()) return;
    setStatus("loading");
    setError(null);
    try {
      const response = await fetch("/v1/check", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, money_already_lost: moneyLost }),
      });
      if (!response.ok) {
        throw new Error(`Request failed (${response.status})`);
      }
      const data = await response.json();
      setResult(data);
      setStatus("done");
    } catch (err) {
      setError(err.message || "Something went wrong. Please try again.");
      setStatus("error");
    }
  }

  return (
    <main className="app">
      <h1>Suraksha</h1>
      <p className="tagline">Paste a suspicious message and check it for known scam patterns.</p>

      <form onSubmit={handleSubmit} className="check-form">
        <label htmlFor="message">Message to check</label>
        <textarea
          id="message"
          value={text}
          onChange={(e) => setText(e.target.value)}
          rows={6}
          placeholder="Paste the SMS, WhatsApp message, or email here..."
          required
        />
        <label className="checkbox-row">
          <input type="checkbox" checked={moneyLost} onChange={(e) => setMoneyLost(e.target.checked)} />
          I have already lost money because of this
        </label>
        <button type="submit" disabled={status === "loading"}>
          {status === "loading" ? "Checking..." : "Check message"}
        </button>
      </form>

      {status === "error" && (
        <p className="error-banner" role="alert">
          {error}
        </p>
      )}

      {status === "done" && result && (
        <section className="result" aria-live="polite">
          <VerdictCard verdict={result.verdict} message={result.verdict_message} />
          <ChecksRunNote checksRun={result.checks_run} />

          <h2>Why</h2>
          <ReasonsList reasons={result.reasons} />

          {(result.action_plan.primary || result.action_plan.secondary) && (
            <>
              <h2>Where to report this</h2>
              <Channel channel={result.action_plan.primary} heading="Report here" />
              <Channel channel={result.action_plan.secondary} heading="Also consider" />
            </>
          )}

          {result.action_plan.checklist.length > 0 && (
            <>
              <h2>Evidence to keep</h2>
              <ul className="checklist">
                {result.action_plan.checklist.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </>
          )}
        </section>
      )}
    </main>
  );
}

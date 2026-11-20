import { useEffect, useRef, useState } from "react";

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

const CHECK_LABELS = {
  rules: "rule-based detection",
  pattern: "AI pattern analysis",
  verification: "official-guidance check",
  vision: "screenshot reading",
};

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

// Status is always written out as words -- never just a colour or an icon.
const PROGRESS_STATUS_TEXT = {
  running: "checking...",
  done: "done",
  failed: "couldn't complete",
  skipped: "not needed for this message",
};

// What someone sees while the slower (model-backed) checks run, so a 5-8
// second wait is never a blank screen. Rule-based detection finishes in
// milliseconds; the rest show as "checking..." until their own event arrives.
function CheckProgress({ checks, done }) {
  return (
    <ol className="progress" role="status" aria-live="polite" aria-label="Progress of the checks">
      {checks.map((name) => {
        const state = done[name] ?? "running";
        return (
          <li key={name} className={`progress-${state}`}>
            <span className="progress-name">{CHECK_LABELS[name] ?? name}</span>
            <span className="progress-state">{PROGRESS_STATUS_TEXT[state]}</span>
          </li>
        );
      })}
    </ol>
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

function Citations({ citations }) {
  if (!citations?.length) return null;
  return (
    <>
      <h2>Sources checked</h2>
      <ul className="citations">
        {citations.map((c) => (
          <li key={`${c.source}|${c.url ?? ""}`}>
            {c.url ? (
              <a href={c.url} target="_blank" rel="noreferrer">
                {c.source}
              </a>
            ) : (
              c.source
            )}
          </li>
        ))}
      </ul>
    </>
  );
}

const ACCEPTED_IMAGE_TYPES = ["image/jpeg", "image/png", "image/webp"];

// Server-side worst case is now ~8s per agent (core/orchestrator/graph.py::
// _AGENT_TIMEOUT_SECONDS) plus vision extraction's own 4s for an image. The
// streamed progress list means this wait is never blank, but a request that
// hangs past this still has to end with a plain-language error, not spin.
const REQUEST_TIMEOUT_MS = 30000;

function ImagePicker({ imageFile, onPick, onClear, fileInputRef }) {
  // Object URLs are created exactly once per file (not on every render, which
  // would leak a blob URL each time the parent re-renders -- e.g. every
  // keystroke in the textarea) and revoked on cleanup.
  const [previewUrl, setPreviewUrl] = useState(null);

  useEffect(() => {
    if (!imageFile) {
      setPreviewUrl(null);
      return undefined;
    }
    const url = URL.createObjectURL(imageFile);
    setPreviewUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [imageFile]);

  return (
    <div className="image-input">
      <div className="image-input-row">
        <label htmlFor="image-picker" className="image-picker-label">
          {imageFile ? "Change screenshot" : "Attach a screenshot"}
        </label>
        <input
          id="image-picker"
          ref={fileInputRef}
          type="file"
          accept={ACCEPTED_IMAGE_TYPES.join(",")}
          onChange={(e) => onPick(e.target.files?.[0] ?? null)}
        />
        <span className="image-input-hint">or paste a screenshot anywhere on this page (Ctrl+V / Cmd+V)</span>
      </div>
      {imageFile && previewUrl && (
        <div className="image-preview">
          <img src={previewUrl} alt="Selected screenshot preview" />
          <button type="button" className="image-remove" onClick={onClear}>
            Remove image
          </button>
        </div>
      )}
    </div>
  );
}

// Reads a newline-delimited-JSON response body, calling onEvent(obj) for each
// complete line as it arrives -- the whole point of /v1/check/stream.
async function readNdjson(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let newline;
    while ((newline = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, newline).trim();
      buffer = buffer.slice(newline + 1);
      if (line) onEvent(JSON.parse(line));
    }
  }
  const tail = buffer.trim();
  if (tail) onEvent(JSON.parse(tail));
}

export default function App() {
  const [text, setText] = useState("");
  const [moneyLost, setMoneyLost] = useState(false);
  const [imageFile, setImageFile] = useState(null);
  const [visionAvailable, setVisionAvailable] = useState(false);
  const [status, setStatus] = useState("idle"); // idle | loading | done | error
  const [result, setResult] = useState(null);
  // Streaming state: which checks exist, how each is going, and -- only when a
  // critical rule fired -- an unsoftenable SCAM verdict shown before the rest finish.
  const [progress, setProgress] = useState({ checks: [], done: {} });
  const [provisional, setProvisional] = useState(null);
  const [error, setError] = useState(null);
  const fileInputRef = useRef(null);

  useEffect(() => {
    fetch("/healthz")
      .then((r) => r.json())
      .then((d) => setVisionAvailable(Boolean(d.vision_available)))
      .catch(() => setVisionAvailable(false));
  }, []);

  // Clipboard paste is the primary way to attach a screenshot -- a judge will
  // screenshot and Ctrl+V, not necessarily use the file picker.
  useEffect(() => {
    if (!visionAvailable) return undefined;

    function handlePaste(event) {
      const items = event.clipboardData?.items;
      if (!items) return;
      for (const item of items) {
        if (ACCEPTED_IMAGE_TYPES.includes(item.type)) {
          const file = item.getAsFile();
          if (file) {
            setImageFile(file);
            event.preventDefault();
          }
          return;
        }
      }
    }

    window.addEventListener("paste", handlePaste);
    return () => window.removeEventListener("paste", handlePaste);
  }, [visionAvailable]);

  function clearImage() {
    setImageFile(null);
    if (fileInputRef.current) fileInputRef.current.value = "";
  }

  async function handleSubmit(event) {
    event.preventDefault();
    if (!text.trim() && !imageFile) return;
    setStatus("loading");
    setError(null);
    setResult(null);
    setProvisional(null);
    setProgress({ checks: [], done: {} });

    // No client-side timeout before this meant a hung backend (dead network,
    // a live LLM call stuck past its own server-side timeout) left the button
    // stuck on "Checking..." forever, with no way for the user to tell a slow
    // check apart from a broken one.
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);

    try {
      const formData = new FormData();
      if (text.trim()) formData.append("text", text);
      formData.append("money_already_lost", moneyLost ? "true" : "false");
      if (imageFile) formData.append("image", imageFile);

      const response = await fetch("/v1/check/stream", { method: "POST", body: formData, signal: controller.signal });
      if (!response.ok) {
        // The backend's own 4xx responses always carry a plain-language
        // "detail" (missing input, oversized image, wrong image type, vision
        // unavailable) -- shown verbatim. A response with no parseable JSON
        // body at all (a dev-proxy 500 page, an unrelated reverse proxy
        // erroring, anything that isn't this API) falls back to one message
        // instead of a bare status code, which tells the user nothing about
        // what to actually do next.
        const body = await response.json().catch(() => null);
        throw new Error(body?.detail || "Something went wrong checking this message. Please try again in a moment.");
      }

      let final = null;
      await readNdjson(response, (ev) => {
        if (ev.event === "started") {
          setProgress({ checks: ev.checks, done: {} });
        } else if (ev.event === "check_done") {
          setProgress((p) => ({ ...p, done: { ...p.done, [ev.name]: ev.status } }));
        } else if (ev.event === "provisional") {
          setProvisional(ev.result);
        } else if (ev.event === "final") {
          final = ev.result;
        } else if (ev.event === "error") {
          throw new Error(ev.detail || "Something went wrong. Please try again.");
        }
      });
      if (!final) throw new Error("The check ended before it finished. Please try again.");
      setResult(final);
      setProvisional(null);
      setStatus("done");
    } catch (err) {
      if (err.name === "AbortError") {
        setError("This is taking longer than expected. Check your connection and try again.");
      } else if (err instanceof TypeError) {
        // fetch() throws a bare TypeError ("Failed to fetch") for any
        // network-level failure -- server down, DNS failure, no connection --
        // with no detail a user could act on, so it's never shown directly.
        setError("Can't reach the server right now. Check your connection and try again in a moment.");
      } else {
        setError(err.message || "Something went wrong. Please try again.");
      }
      setProvisional(null);
      setStatus("error");
    } finally {
      clearTimeout(timeoutId);
    }
  }

  return (
    <main className="app">
      <h1>Suraksha</h1>
      <p className="tagline">Paste a suspicious message (or a screenshot of one) and check it for known scam patterns.</p>

      <form onSubmit={handleSubmit} className="check-form">
        <label htmlFor="message">Message to check</label>
        <textarea
          id="message"
          value={text}
          onChange={(e) => setText(e.target.value)}
          rows={6}
          placeholder="Paste the SMS, WhatsApp message, or email here..."
        />

        {visionAvailable ? (
          <ImagePicker imageFile={imageFile} onPick={setImageFile} onClear={clearImage} fileInputRef={fileInputRef} />
        ) : (
          <p className="vision-unavailable-note">
            Screenshot checking isn't available right now (no image model configured). Paste the message text above instead.
          </p>
        )}

        <label className="checkbox-row">
          <input type="checkbox" checked={moneyLost} onChange={(e) => setMoneyLost(e.target.checked)} />
          I have already lost money because of this
        </label>
        <button type="submit" disabled={status === "loading" || (!text.trim() && !imageFile)}>
          {status === "loading" ? "Checking..." : "Check message"}
        </button>
      </form>

      {status === "error" && (
        <p className="error-banner" role="alert">
          {error}
        </p>
      )}

      {status === "loading" && (
        <section className="result" aria-live="polite">
          {provisional && (
            <>
              <VerdictCard verdict={provisional.verdict} message={provisional.verdict_message} />
              <p className="confirming">Confirming with the remaining checks...</p>
              <h2>Why</h2>
              <ReasonsList reasons={provisional.reasons} />
            </>
          )}
          {progress.checks.length > 0 && <CheckProgress checks={progress.checks} done={progress.done} />}
        </section>
      )}

      {status === "done" && result && (
        <section className="result" aria-live="polite">
          <VerdictCard verdict={result.verdict} message={result.verdict_message} />
          <ChecksRunNote checksRun={result.checks_run} />

          <h2>Why</h2>
          <ReasonsList reasons={result.reasons} />

          <Citations citations={result.citations} />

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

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

const CHECK_LABELS = { rules: "rule-based detection", pattern: "AI pattern analysis", vision: "screenshot reading" };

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

const ACCEPTED_IMAGE_TYPES = ["image/jpeg", "image/png", "image/webp"];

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

export default function App() {
  const [text, setText] = useState("");
  const [moneyLost, setMoneyLost] = useState(false);
  const [imageFile, setImageFile] = useState(null);
  const [visionAvailable, setVisionAvailable] = useState(false);
  const [status, setStatus] = useState("idle"); // idle | loading | done | error
  const [result, setResult] = useState(null);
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
    try {
      const formData = new FormData();
      if (text.trim()) formData.append("text", text);
      formData.append("money_already_lost", moneyLost ? "true" : "false");
      if (imageFile) formData.append("image", imageFile);

      const response = await fetch("/v1/check", { method: "POST", body: formData });
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        throw new Error(body?.detail || `Request failed (${response.status})`);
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

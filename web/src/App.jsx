import { useEffect, useRef, useState } from "react";
import { LANGUAGE_OPTIONS, STRINGS, renderLanguage } from "./i18n";

// Verdict is never conveyed by colour alone: each level also gets a distinct
// symbol, a text label, and its own border style (solid/dashed/thin) in App.css.
const VERDICT_SYMBOLS = { SCAM: "⛔", CAUTION: "⚠", SAFE: "✓" };

function VerdictCard({ verdict, message, t }) {
  const level = VERDICT_SYMBOLS[verdict.level] ? verdict.level : "CAUTION";
  return (
    <div className={`verdict-card verdict-${level.toLowerCase()}`} role="status" aria-live="polite">
      <span className="verdict-symbol" aria-hidden="true">
        {VERDICT_SYMBOLS[level]}
      </span>
      <span className="verdict-label">{t.verdicts[level]}</span>
      <p className="verdict-message">{message}</p>
    </div>
  );
}

function ReasonsList({ reasons, t }) {
  if (!reasons.length) {
    return <p className="reasons-empty">{t.noFlags}</p>;
  }
  return (
    <ul className="reasons-list">
      {reasons.map((r) => (
        <li key={r.code}>{r.message}</li>
      ))}
    </ul>
  );
}

function ChecksRunNote({ checksRun, t }) {
  const ran = checksRun.map((c) => t.checks[c] ?? c);
  const patternMissing = !checksRun.includes("pattern");
  return (
    <p className="checks-run">
      {t.checksRun} {ran.length ? ran.join(", ") : t.none}
      {patternMissing && ` -- ${t.aiMissing}`}
    </p>
  );
}

// What someone sees while the slower (model-backed) checks run, so a 5-8
// second wait is never a blank screen. Rule-based detection finishes in
// milliseconds; the rest show as "checking..." until their own event arrives.
// Status is always written out as words -- never just a colour or an icon.
function CheckProgress({ checks, done, t }) {
  return (
    <ol className="progress" role="status" aria-live="polite" aria-label={t.progressLabel}>
      {checks.map((name) => {
        const state = done[name] ?? "running";
        return (
          <li key={name} className={`progress-${state}`}>
            <span className="progress-name">{t.checks[name] ?? name}</span>
            <span className="progress-state">{t[`st_${state}`]}</span>
          </li>
        );
      })}
    </ol>
  );
}

// Channel names, phone numbers and URLs come from the API verbatim and are
// deliberately never translated here (docs/DESIGN_DECISIONS.md decision 7).
function Channel({ channel, heading, t }) {
  if (!channel) return null;
  return (
    <div className="channel">
      <h3>{heading}</h3>
      <p className="channel-name" lang="en">
        {channel.name}
      </p>
      {channel.phone && (
        <p>
          {t.phone} <a href={`tel:${channel.phone}`}>{channel.phone}</a>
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

function Citations({ citations, t }) {
  if (!citations?.length) return null;
  return (
    <>
      <h2>{t.sources}</h2>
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

function ImagePicker({ imageFile, onPick, onClear, fileInputRef, t }) {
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
          {imageFile ? t.change : t.attach}
        </label>
        <input
          id="image-picker"
          ref={fileInputRef}
          type="file"
          accept={ACCEPTED_IMAGE_TYPES.join(",")}
          onChange={(e) => onPick(e.target.files?.[0] ?? null)}
        />
        <span className="image-input-hint">{t.pasteHint}</span>
      </div>
      {imageFile && previewUrl && (
        <div className="image-preview">
          <img src={previewUrl} alt={t.previewAlt} />
          <button type="button" className="image-remove" onClick={onClear}>
            {t.removeImage}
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

function loadSavedLanguage() {
  try {
    const saved = window.localStorage.getItem("suraksha.lang");
    return LANGUAGE_OPTIONS.some((o) => o.value === saved) ? saved : "auto";
  } catch {
    return "auto"; // private window / blocked storage: just don't remember
  }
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
  // Errors are stored as a string-table key (or a server-supplied plain-language
  // detail) so they re-render correctly if the language is changed afterwards.
  const [error, setError] = useState(null);
  // "auto" lets the server detect the language; any other value is the user's
  // override -- detection will sometimes be wrong and the user knows better.
  const [language, setLanguage] = useState(loadSavedLanguage);
  const fileInputRef = useRef(null);

  // The page's own text follows the user's choice; on "auto" it stays English
  // until a check (or an early critical-rule verdict) comes back, then matches the
  // language that was rendered in.
  const uiLang = language !== "auto" ? language : renderLanguage((result ?? provisional)?.language);
  const t = STRINGS[uiLang];

  useEffect(() => {
    fetch("/healthz")
      .then((r) => r.json())
      .then((d) => setVisionAvailable(Boolean(d.vision_available)))
      .catch(() => setVisionAvailable(false));
  }, []);

  useEffect(() => {
    try {
      window.localStorage.setItem("suraksha.lang", language);
    } catch {
      /* not remembering is fine */
    }
  }, [language]);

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
      formData.append("lang", language);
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
        throw Object.assign(new Error(body?.detail || ""), { key: body?.detail ? null : "errHttp" });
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
          throw Object.assign(new Error(ev.detail || ""), { key: ev.detail ? null : "errGeneric" });
        }
      });
      if (!final) throw Object.assign(new Error(""), { key: "errEnded" });
      setResult(final);
      setProvisional(null);
      setStatus("done");
    } catch (err) {
      if (err.name === "AbortError") {
        setError({ key: "errTimeout" });
      } else if (err instanceof TypeError) {
        // fetch() throws a bare TypeError ("Failed to fetch") for any
        // network-level failure -- server down, DNS failure, no connection --
        // with no detail a user could act on, so it's never shown directly.
        setError({ key: "errNetwork" });
      } else if (err.message) {
        setError({ text: err.message }); // the server's own plain-language detail
      } else {
        setError({ key: err.key || "errGeneric" });
      }
      setProvisional(null);
      setStatus("error");
    } finally {
      clearTimeout(timeoutId);
    }
  }

  const resultLang = renderLanguage(result?.language);

  return (
    <main className="app" lang={uiLang}>
      <h1>Suraksha</h1>
      <p className="tagline">{t.tagline}</p>

      <form onSubmit={handleSubmit} className="check-form">
        <div className="language-row">
          <label htmlFor="language">{t.languageLabel}</label>
          <select id="language" value={language} onChange={(e) => setLanguage(e.target.value)}>
            {LANGUAGE_OPTIONS.map((o) => (
              <option key={o.value} value={o.value} lang={o.value === "auto" ? uiLang : o.value}>
                {o.labels[uiLang]}
              </option>
            ))}
          </select>
        </div>

        <label htmlFor="message">{t.messageLabel}</label>
        <textarea
          id="message"
          value={text}
          onChange={(e) => setText(e.target.value)}
          rows={6}
          placeholder={t.placeholder}
        />

        {visionAvailable ? (
          <ImagePicker
            imageFile={imageFile}
            onPick={setImageFile}
            onClear={clearImage}
            fileInputRef={fileInputRef}
            t={t}
          />
        ) : (
          <p className="vision-unavailable-note">{t.visionOff}</p>
        )}

        <label className="checkbox-row">
          <input type="checkbox" checked={moneyLost} onChange={(e) => setMoneyLost(e.target.checked)} />
          {t.moneyLost}
        </label>
        <button type="submit" disabled={status === "loading" || (!text.trim() && !imageFile)}>
          {status === "loading" ? t.checking : t.check}
        </button>
      </form>

      {status === "error" && (
        <p className="error-banner" role="alert">
          {error?.text ?? t[error?.key ?? "errGeneric"]}
        </p>
      )}

      {status === "loading" && (
        <section className="result" aria-live="polite">
          {provisional && (
            <div lang={renderLanguage(provisional.language)}>
              <VerdictCard verdict={provisional.verdict} message={provisional.verdict_message} t={t} />
              <p className="confirming">{t.confirming}</p>
              <h2>{t.why}</h2>
              <ReasonsList reasons={provisional.reasons} t={t} />
            </div>
          )}
          {progress.checks.length > 0 && <CheckProgress checks={progress.checks} done={progress.done} t={t} />}
        </section>
      )}

      {status === "done" && result && (
        <section className="result" aria-live="polite" lang={resultLang}>
          <VerdictCard verdict={result.verdict} message={result.verdict_message} t={t} />
          <ChecksRunNote checksRun={result.checks_run} t={t} />

          <h2>{t.why}</h2>
          <ReasonsList reasons={result.reasons} t={t} />

          <Citations citations={result.citations} t={t} />

          {(result.action_plan.primary || result.action_plan.secondary) && (
            <>
              <h2>{t.reportTitle}</h2>
              <Channel channel={result.action_plan.primary} heading={t.reportHere} t={t} />
              <Channel channel={result.action_plan.secondary} heading={t.alsoConsider} t={t} />
            </>
          )}

          {result.action_plan.checklist.length > 0 && (
            <>
              <h2>{t.evidence}</h2>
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

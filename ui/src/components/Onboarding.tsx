import { useEffect, useState } from "react";
import type { OllamaModel } from "../types";

type Props = {
  models: OllamaModel[];
  ollamaOnline: boolean;
  startingOllama: boolean;
  error?: string;
  onStartOllama: () => void | Promise<void>;
  onChooseLocal: (model: string) => Promise<void>;
  onChooseCloud: () => Promise<void>;
  onSkip: () => Promise<void>;
  hasCurrentSetup: boolean;
};

export function Onboarding({
  models,
  ollamaOnline,
  startingOllama,
  error: externalError,
  onStartOllama,
  onChooseLocal,
  onChooseCloud,
  onSkip,
  hasCurrentSetup,
}: Props) {
  const [selected, setSelected] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    if (selected && models.some((model) => model.name === selected)) return;
    const smallest = [...models].sort(
      (a, b) => (a.size ?? Number.MAX_SAFE_INTEGER) - (b.size ?? Number.MAX_SAFE_INTEGER)
    )[0];
    setSelected(smallest?.name || "");
  }, [models, selected]);

  const run = async (action: string, task: () => Promise<void>) => {
    setBusy(action);
    setError("");
    try {
      await task();
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy("");
    }
  };

  return (
    <div className="onboarding-overlay">
      <div className="onboarding" role="dialog" aria-modal="true" aria-labelledby="onboarding-title">
        <div className="onboarding-brand">
          <div className="boot-logo">A</div>
          <div>
            <div className="onboarding-kicker">Welcome to ACE</div>
            <h1 id="onboarding-title">Choose how ACE gets its intelligence</h1>
          </div>
        </div>
        <p className="onboarding-sub">
          There is no preferred mode and no default provider. Local and cloud
          are both first-class. You can add the other later, or use several at
          once.
        </p>

        {error && <div className="error-banner">{error}</div>}
        {!error && externalError && (
          <div className="error-banner">{externalError}</div>
        )}

        <div className="onboarding-cards">
          <section className="onboarding-card">
            <div className="onboarding-card-icon">▣</div>
            <h2>Run on this PC</h2>
            <p>
              Use Ollama models on your own hardware. Private, offline-capable
              and no API bill. Speed depends on your machine.
            </p>
            <div className="onboarding-points">
              <span>Stays on this PC</span>
              <span>No API key</span>
              <span>You manage downloads</span>
            </div>

            {!ollamaOnline && (
              <button
                className="btn btn-ghost"
                onClick={() => void onStartOllama()}
                disabled={startingOllama || Boolean(busy)}
              >
                {startingOllama ? "Starting Ollama…" : "Start Ollama"}
              </button>
            )}
            {ollamaOnline && models.length === 0 && (
              <div className="onboarding-note">
                Ollama is running but has no models. In a terminal run{" "}
                <code>ollama pull qwen2.5:1.5b</code>, then reopen Settings.
              </div>
            )}
            {models.length > 0 && (
              <label className="field">
                <span>Local model</span>
                <select
                  className="settings-select"
                  value={selected}
                  onChange={(event) => setSelected(event.target.value)}
                >
                  {models.map((model) => (
                    <option key={model.name} value={model.name}>
                      {model.name}
                      {model.parameter_size ? ` · ${model.parameter_size}` : ""}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <button
              className="btn btn-primary onboarding-action"
              disabled={!ollamaOnline || !selected || Boolean(busy)}
              onClick={() =>
                void run("local", () => onChooseLocal(selected))
              }
            >
              {busy === "local" ? "Setting up…" : "Use this PC"}
            </button>
          </section>

          <section className="onboarding-card">
            <div className="onboarding-card-icon">☁</div>
            <h2>Use a cloud provider</h2>
            <p>
              Bring your own key for OpenAI, Anthropic, Gemini, OpenRouter,
              Groq, Mistral, GitHub Models or Cerebras. Some have free tiers.
            </p>
            <div className="onboarding-points">
              <span>Your own API key</span>
              <span>Windows Credential Manager</span>
              <span>Works on light hardware</span>
            </div>
            <div className="onboarding-note">
              Keys are never stored in the database, logs, traces or chat
              traffic.
            </div>
            <button
              className="btn btn-primary onboarding-action"
              disabled={Boolean(busy)}
              onClick={() => void run("cloud", onChooseCloud)}
            >
              {busy === "cloud" ? "Opening…" : "Add a provider"}
            </button>
          </section>
        </div>

        <div className="onboarding-footer">
          {hasCurrentSetup && (
            <button
              className="link-button"
              onClick={() => void run("current", onSkip)}
              disabled={Boolean(busy)}
            >
              Continue with my current setup
            </button>
          )}
          <button
            className="link-button"
            onClick={() => void run("skip", onSkip)}
            disabled={Boolean(busy)}
          >
            Choose later
          </button>
        </div>
      </div>
    </div>
  );
}

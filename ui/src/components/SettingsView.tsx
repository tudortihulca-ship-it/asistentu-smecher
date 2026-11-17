import { useEffect, useState } from "react";
import type { OllamaModel, Settings } from "../types";

type Props = {
  settings: Settings;
  models: OllamaModel[];
  ollamaOnline: boolean;
  version: string;
  paths: { workspace: string; data: string };
  startingOllama: boolean;
  onStartOllama: () => void;
  onSave: (patch: Partial<Settings>) => Promise<unknown>;
};

const modeHelp: Record<string, string> = {
  safe: "Reads are automatic. Writes, deletes and shell commands always ask first.",
  balanced:
    "Writes inside allowed folders are automatic and logged. Deletes, shell commands and writes elsewhere ask first. Recommended.",
  trusted:
    "Deletes and shell commands run without asking when inside allowed folders; everything is still logged and reversible where possible.",
  unrestricted:
    "Nothing asks except protected system paths. Fastest, riskiest. Audit logging still runs.",
};

const safetyModes = ["safe", "balanced", "trusted", "unrestricted"];

export function SettingsView({
  settings,
  models,
  ollamaOnline,
  version,
  paths,
  startingOllama,
  onStartOllama,
  onSave,
}: Props) {
  const [mode, setMode] = useState(settings.safety_mode);
  const [folders, setFolders] = useState(settings.allowed_folders.join("\n"));
  const [model, setModel] = useState(settings.default_model);
  const [maxSteps, setMaxSteps] = useState(String(settings.max_steps));
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState("");

  const settingsKey = JSON.stringify(settings);

  useEffect(() => {
    setMode(settings.safety_mode);
    setFolders(settings.allowed_folders.join("\n"));
    setModel(settings.default_model);
    setMaxSteps(String(settings.max_steps));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settingsKey]);

  const save = async () => {
    setSaving(true);
    setSaved(false);
    setError("");
    try {
      await onSave({
        safety_mode: mode,
        allowed_folders: folders
          .split(/\r?\n/)
          .map((value) => value.trim())
          .filter(Boolean),
        default_model: model,
        max_steps: Number(maxSteps) || 12,
      });
      setSaved(true);
      window.setTimeout(() => setSaved(false), 2200);
    } catch (err) {
      setError(String(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="view-scroll settings-view">
      <div className="view-header">
        <div>
          <h2>Settings</h2>
          <p>Safety, folder access and model defaults.</p>
        </div>
        <div className="settings-actions">
          {saved && <span className="saved-label">Saved</span>}
          <button className="btn btn-primary" onClick={save} disabled={saving}>
            {saving ? "Saving…" : "Save changes"}
          </button>
        </div>
      </div>

      {error && <div className="error-banner">{error}</div>}

      <section className="panel">
        <h3>Safety mode</h3>
        <p className="panel-sub">
          How much ACE may do without asking. The mode applies to every tool
          call and is recorded in the Activity log.
        </p>
        <select
          className="settings-select"
          value={mode}
          onChange={(event) => setMode(event.target.value)}
        >
          {safetyModes.map((safety) => (
            <option key={safety} value={safety}>
              {safety.charAt(0).toUpperCase() + safety.slice(1)}
            </option>
          ))}
        </select>
        <p className="mode-help">{modeHelp[mode]}</p>
        <div className="tier-note">
          Protected system folders (Windows, Program Files) and ACE's own files
          can never be edited or deleted by file tools.
        </div>
      </section>

      <section className="panel">
        <h3>Allowed folders</h3>
        <p className="panel-sub">
          One path per line. Writes and deletes inside these folders follow the
          safety mode above. Reading is not limited by this list.
        </p>
        <textarea
          className="folder-input"
          rows={6}
          value={folders}
          onChange={(event) => setFolders(event.target.value)}
          spellCheck={false}
        />
      </section>

      <section className="panel panel-row">
        <div>
          <h3>Default model</h3>
          <p className="panel-sub">
            {ollamaOnline
              ? "Used for new chats. You can switch models in the header."
              : "Ollama is offline. Start it to load models."}
          </p>
        </div>
        <select
          className="settings-select compact"
          value={model}
          onChange={(event) => setModel(event.target.value)}
        >
          <option value="">Auto (smallest installed)</option>
          {models.map((entry) => (
            <option key={entry.name} value={entry.name}>
              {entry.name}
            </option>
          ))}
        </select>
      </section>

      <section className="panel panel-row">
        <div>
          <h3>Max agent steps</h3>
          <p className="panel-sub">
            Tool-use rounds before ACE stops and reports. 12 is a safe default.
          </p>
        </div>
        <input
          className="number-input"
          type="number"
          min={1}
          max={30}
          value={maxSteps}
          onChange={(event) => setMaxSteps(event.target.value)}
        />
      </section>

      <section className="panel">
        <h3>About</h3>
        <div className="about-grid">
          <div>
            <span className="about-label">Version</span>
            <span>{version}</span>
          </div>
          <div>
            <span className="about-label">Workspace</span>
            <span className="mono break">{paths.workspace}</span>
          </div>
          <div>
            <span className="about-label">Data</span>
            <span className="mono break">{paths.data}</span>
          </div>
        </div>
        <p className="panel-sub about-note">
          v0.1.0 includes chat with local Ollama models, safe file tools,
          approvals and the audit log. Semantic memory, cloud API support,
          images/3D and browser control arrive in later official releases.
        </p>
        {!ollamaOnline && (
          <button
            className="btn btn-ghost"
            onClick={onStartOllama}
            disabled={startingOllama}
          >
            {startingOllama ? "Starting…" : "Start Ollama"}
          </button>
        )}
      </section>
    </div>
  );
}

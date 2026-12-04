import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type {
  Catalog,
  Connection,
  ModelCost,
  PluginsResponse,
  Preset,
  Settings,
} from "../types";
import { ConnectionEditor } from "./ConnectionEditor";
import { HelpTip } from "./HelpTip";
import { ModelPicker } from "./ModelPicker";
import { PluginsSection } from "./PluginsSection";

type Props = {
  settings: Settings;
  version: string;
  paths: { workspace: string; data: string };
  ollamaOnline: boolean;
  startingOllama: boolean;
  onStartOllama: () => void | Promise<void>;
  onSave: (patch: Partial<Settings>) => Promise<unknown>;
  onRefreshApp: () => Promise<void> | void;
};

type EditorState = {
  mode: "create" | "edit";
  connection?: Connection;
  presetId?: string;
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
const COST_LABELS: Record<ModelCost, string> = {
  free: "Free",
  paid: "Paid",
  any: "Any",
};

const kindNames: Record<string, string> = {
  ollama: "Local",
  openai_compat: "OpenAI-compatible",
  anthropic: "Anthropic",
  fallback_llm: "Fallback chain",
};

function kindName(kind: string): string {
  return kindNames[kind] || kind.replace(/_/g, " ");
}

function chainTargets(connection: Connection): Array<{ connection_id: string; model: string }> {
  const raw = connection.config?.chain;
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((item): item is Record<string, unknown> => !!item && typeof item === "object")
    .map((item) => ({
      connection_id: String(item.connection_id || ""),
      model: String(item.model || ""),
    }));
}

export function SettingsView({
  settings,
  version,
  paths,
  ollamaOnline,
  startingOllama,
  onStartOllama,
  onSave,
  onRefreshApp,
}: Props) {
  const [mode, setMode] = useState(settings.safety_mode);
  const [folders, setFolders] = useState(settings.allowed_folders.join("\n"));
  const [maxSteps, setMaxSteps] = useState(String(settings.max_steps));
  const [temperature, setTemperature] = useState(String(settings.temperature));
  const [imageInputMode, setImageInputMode] = useState(settings.image_input_mode);
  const [imageExtractOcr, setImageExtractOcr] = useState(settings.image_extract_ocr);
  const [imageDirectMaxImages, setImageDirectMaxImages] = useState(
    String(settings.image_direct_max_images)
  );
  const [imageExtractMaxChars, setImageExtractMaxChars] = useState(
    String(settings.image_extract_max_chars)
  );
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState("");
  const [toast, setToast] = useState("");

  const [connections, setConnections] = useState<Connection[]>([]);
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [presets, setPresets] = useState<Preset[]>([]);
  const [pluginsData, setPluginsData] = useState<PluginsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [editor, setEditor] = useState<EditorState | null>(null);
  const [testing, setTesting] = useState("");
  const [testResults, setTestResults] = useState<Record<string, string>>({});
  const [pickerOpen, setPickerOpen] = useState(false);

  const settingsKey = JSON.stringify(settings);

  useEffect(() => {
    setMode(settings.safety_mode);
    setFolders(settings.allowed_folders.join("\n"));
    setMaxSteps(String(settings.max_steps));
    setTemperature(String(settings.temperature));
    setImageInputMode(settings.image_input_mode);
    setImageExtractOcr(settings.image_extract_ocr);
    setImageDirectMaxImages(String(settings.image_direct_max_images));
    setImageExtractMaxChars(String(settings.image_extract_max_chars));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settingsKey]);

  const say = useCallback((message: string) => {
    setToast(message);
    window.setTimeout(() => {
      setToast((current) => (current === message ? "" : current));
    }, 3500);
  }, []);

  const loadConnections = useCallback(async (refreshModels = false) => {
    const [connectionResult, catalogResult] = await Promise.all([
      api.connections(),
      api.modelsAll(refreshModels),
    ]);
    setConnections(connectionResult.connections);
    setCatalog(catalogResult);
  }, []);

  const loadEverything = useCallback(
    async (refreshModels = false) => {
      setLoading(true);
      setError("");
      try {
        const [connectionResult, catalogResult, presetResult, pluginResult] =
          await Promise.all([
            api.connections(),
            api.modelsAll(refreshModels),
            api.presets(),
            api.plugins(),
          ]);
        setConnections(connectionResult.connections);
        setCatalog(catalogResult);
        setPresets(presetResult.presets);
        setPluginsData(pluginResult);
      } catch (err) {
        setError(String(err));
      } finally {
        setLoading(false);
      }
    },
    []
  );

  useEffect(() => {
    void loadEverything(false);
  }, [loadEverything]);

  const catalogMap = useMemo(() => {
    const map = new Map<string, Catalog["connections"][number]>();
    for (const entry of catalog?.connections || []) map.set(entry.id, entry);
    return map;
  }, [catalog]);

  const connectionMap = useMemo(() => {
    const map = new Map<string, Connection>();
    for (const entry of connections) map.set(entry.id, entry);
    for (const entry of catalog?.connections || []) map.set(entry.id, entry);
    return map;
  }, [connections, catalog]);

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
        max_steps: Number(maxSteps) || 12,
        temperature: Number(temperature) || 0.4,
        image_input_mode: imageInputMode,
        image_extract_ocr: imageExtractOcr,
        image_direct_max_images: Number(imageDirectMaxImages) || 8,
        image_extract_max_chars: Number(imageExtractMaxChars) || 12000,
      });
      setSaved(true);
      window.setTimeout(() => setSaved(false), 2200);
    } catch (err) {
      setError(String(err));
    } finally {
      setSaving(false);
    }
  };

  // Safety mode is a security control, so it saves the moment it changes.
  // Requiring a "Save changes" click (which lives far up the page) meant a
  // chosen mode could silently never be applied while the user believed it was.
  const changeSafetyMode = async (next: string) => {
    const previous = mode;
    setMode(next);
    setError("");
    try {
      await onSave({ safety_mode: next });
      setSaved(true);
      window.setTimeout(() => setSaved(false), 2200);
    } catch (err) {
      setMode(previous);
      setError(String(err));
    }
  };

  const refreshAfterConnectionChange = async () => {
    await loadConnections(true);
    await onRefreshApp();
  };

  const setDefault = async (connection: Connection) => {
    setError("");
    try {
      await onSave({
        default_connection_id: connection.id,
        default_model: "",
        default_model_cost: "any",
      });
      say(`New chats will use ${connection.label} with Auto model choice.`);
    } catch (err) {
      setError(String(err));
    }
  };

  const testConnection = async (connection: Connection) => {
    setTesting(connection.id);
    setTestResults((previous) => ({ ...previous, [connection.id]: "" }));
    try {
      const result = await api.testConnection(connection.id);
      setTestResults((previous) => ({
        ...previous,
        [connection.id]: result.ok
          ? `Connected · ${result.models ?? 0} models`
          : `Failed: ${result.error || "unknown error"}`,
      }));
      await loadConnections(true);
      await onRefreshApp();
    } catch (err) {
      setTestResults((previous) => ({
        ...previous,
        [connection.id]: String(err),
      }));
    } finally {
      setTesting("");
    }
  };

  const toggleEnabled = async (connection: Connection) => {
    setError("");
    try {
      await api.updateConnection(connection.id, {
        enabled: !connection.enabled,
      });
      await refreshAfterConnectionChange();
      say(connection.enabled ? "Connection disabled." : "Connection enabled.");
    } catch (err) {
      setError(String(err));
    }
  };

  const removeConnection = async (connection: Connection) => {
    if (
      !window.confirm(
        `Delete "${connection.label}"? Its saved API key is removed too. Fallback chains that reference it will skip it when it fails.`
      )
    ) {
      return;
    }
    setError("");
    try {
      await api.deleteConnection(connection.id);
      await refreshAfterConnectionChange();
      say("Connection deleted.");
    } catch (err) {
      setError(String(err));
    }
  };

  const defaultConnection = connections.find(
    (connection) => connection.id === settings.default_connection_id
  );
  const defaultModel =
    defaultConnection && catalogMap.get(defaultConnection.id)?.models.find(
      (model) => model.id === settings.default_model
    );
  const defaultSummary = defaultConnection
    ? `${defaultConnection.label} · ${
        defaultModel?.name || settings.default_model || "Auto"
      }${
        settings.default_model
          ? ""
          : ` (${COST_LABELS[settings.default_model_cost] || "Any"})`
      }`
    : "Not set — choose in the header";

  const fallbackPlugin = pluginsData?.plugins.find(
    (plugin) => plugin.id === "fallback_llm"
  );
  const fallbackEnabled = Boolean(fallbackPlugin?.enabled && fallbackPlugin.loaded);
  const fallbackPreset = presets.find((preset) => preset.id === "fallback_llm");
  const fallbackConnections = connections.filter(
    (connection) => connection.kind === "fallback_llm"
  );
  const chainCandidates = connections.filter(
    (connection) =>
      connection.enabled &&
      connection.provider_available &&
      connection.kind !== "fallback_llm"
  );

  const describeChain = (connection: Connection) => {
    const targets = chainTargets(connection);
    if (!targets.length) return "No targets configured.";
    return targets
      .map((target, index) => {
        const label =
          connectionMap.get(target.connection_id)?.label || "Missing connection";
        return `${index + 1}. ${label} · ${target.model}`;
      })
      .join("  →  ");
  };

  return (
    <div className="view-scroll settings-view">
      <div className="view-header">
        <div>
          <h2>Settings</h2>
          <p>Connections, safety, plugins and model defaults.</p>
        </div>
        <div className="settings-actions">
          {saved && <span className="saved-label">Saved</span>}
          <button className="btn btn-ghost" onClick={() => void loadEverything(true)}>
            Refresh
          </button>
          <button className="btn btn-primary" onClick={save} disabled={saving}>
            {saving ? "Saving…" : "Save changes"}
          </button>
        </div>
      </div>

      {error && <div className="error-banner">{error}</div>}
      {toast && <div className="toast">{toast}</div>}

      <section className="panel">
        <div className="panel-heading">
          <div>
            <h3>
              AI connections
              <HelpTip
                label="About connections"
                text="A connection is one provider endpoint plus its non-secret settings. Local Ollama and cloud providers have equal standing: nothing is preferred and no model is chosen for you. API keys go to Windows Credential Manager, never to the database or logs."
              />
            </h3>
            <p className="panel-sub">
              Local and cloud are equal choices. Add only the providers you want.
            </p>
          </div>
          <div className="panel-actions">
            <button
              className="btn btn-primary"
              onClick={() => setEditor({ mode: "create" })}
            >
              + Add connection
            </button>
          </div>
        </div>

        {loading && connections.length === 0 && (
          <div className="empty-inline">Loading connections…</div>
        )}

        <div className="connection-list">
          {connections.map((connection) => {
            const entry = catalogMap.get(connection.id);
            const isDefault =
              settings.default_connection_id === connection.id ||
              (!settings.default_connection_id &&
                Boolean(settings.default_model) &&
                entry?.models.some(
                  (model) => model.id === settings.default_model
                ));
            const keyLabel =
              connection.kind === "ollama"
                ? "Local · no key"
                : connection.has_key
                ? "Key saved"
                : connection.requires_key
                ? "No key"
                : "Key optional";
            const status =
              !connection.enabled
                ? "disabled"
                : !connection.provider_available
                ? "error"
                : entry?.status === "error"
                ? "error"
                : entry
                ? "ok"
                : "unknown";
            return (
              <div
                className={`connection-row ${isDefault ? "is-default" : ""}`}
                key={connection.id}
              >
                <span className={`status-dot ${status}`} />
                <div className="connection-main">
                  <div className="connection-title">
                    <strong>{connection.label}</strong>
                    <span className="badge badge-muted">
                      {kindName(connection.kind)}
                    </span>
                    {connection.free_tier && (
                      <span className="badge badge-ok">Free tier</span>
                    )}
                    {isDefault && <span className="badge badge-default">Default</span>}
                    {!connection.enabled && (
                      <span className="badge badge-muted">Disabled</span>
                    )}
                  </div>
                  <div className="connection-meta">
                    <span className="mono break">
                      {connection.base_url || "local service"}
                    </span>
                    <span>· {entry?.models.length ?? 0} models</span>
                    <span>· {keyLabel}</span>
                  </div>
                  {entry?.error && (
                    <div className="connection-error">{entry.error}</div>
                  )}
                  {testResults[connection.id] && (
                    <div
                      className={`connection-test ${
                        testResults[connection.id].startsWith("Connected")
                          ? "ok"
                          : "bad"
                      }`}
                    >
                      {testResults[connection.id]}
                    </div>
                  )}
                </div>
                <div className="connection-actions">
                  {connection.kind === "ollama" && !ollamaOnline && (
                    <button
                      className="btn btn-ghost btn-small"
                      onClick={() => void onStartOllama()}
                      disabled={startingOllama}
                    >
                      {startingOllama ? "Starting…" : "Start"}
                    </button>
                  )}
                  <button
                    className="btn btn-ghost btn-small"
                    onClick={() => void setDefault(connection)}
                    disabled={isDefault || !connection.enabled}
                  >
                    {isDefault ? "In use" : "Use"}
                  </button>
                  <button
                    className="btn btn-ghost btn-small"
                    onClick={() => void testConnection(connection)}
                    disabled={testing === connection.id}
                  >
                    {testing === connection.id ? "Testing…" : "Test"}
                  </button>
                  <button
                    className="btn btn-ghost btn-small"
                    onClick={() =>
                      setEditor({ mode: "edit", connection })
                    }
                  >
                    Edit
                  </button>
                  <button
                    className="btn btn-ghost btn-small"
                    onClick={() => void toggleEnabled(connection)}
                  >
                    {connection.enabled ? "Disable" : "Enable"}
                  </button>
                  <button
                    className="btn btn-danger-ghost btn-small"
                    onClick={() => void removeConnection(connection)}
                    disabled={connection.id === "ollama-local"}
                    title={
                      connection.id === "ollama-local"
                        ? "The built-in Ollama connection can be disabled but not deleted."
                        : "Delete connection"
                    }
                  >
                    Delete
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      </section>

      <section className="panel panel-row">
        <div>
          <h3>
            Default model
            <HelpTip
              label="About the default model"
              text="Sets which connection and model new chats start with. Auto lets ACE pick a suitable model, filtered by Free, Paid or Any. This never switches models on its own; only the picker and an explicitly configured fallback chain can change the active model."
            />
          </h3>
          <p className="panel-sub">
            Applies to new chats. The header picker always overrides it for the
            current chat.
          </p>
          <div className="default-model-summary">
            <strong>{defaultSummary}</strong>
            <span>
              {settings.default_model
                ? "Specific model"
                : `Auto · ${COST_LABELS[settings.default_model_cost] || "Any"}`}
            </span>
          </div>
        </div>
        <div className="default-model-actions">
          <button
            className="btn btn-ghost"
            onClick={() => setPickerOpen(true)}
            disabled={!catalog || catalog.connections.length === 0}
          >
            Choose
          </button>
          {settings.default_connection_id && (
            <button
              className="btn btn-ghost"
              onClick={() =>
                void onSave({
                  default_connection_id: "",
                  default_model: "",
                  default_model_cost: "any",
                })
              }
            >
              Clear
            </button>
          )}
        </div>
      </section>

      <section className="panel">
        <div className="panel-heading">
          <div>
            <h3>
              Fallback chains
              <HelpTip
                label="About fallback chains"
                text="A fallback chain is an ordered list of models. Before an answer starts, ACE moves to the next model after a failure. Mid-answer, it keeps the partial text, adds a visible divider and continues only when you enabled continuation. It never switches during a tool call or approval, and never between unrelated chats. Default: no chains."
              />
            </h3>
            <p className="panel-sub">
              Optional. Without a chain, failures stop and report normally.
            </p>
          </div>
          {fallbackEnabled && (
            <div className="panel-actions">
              <button
                className="btn btn-ghost"
                onClick={() =>
                  setEditor({ mode: "create", presetId: "fallback_llm" })
                }
                disabled={chainCandidates.length === 0}
                title={
                  chainCandidates.length === 0
                    ? "Add another connection first."
                    : "Create a fallback chain"
                }
              >
                + New fallback chain
              </button>
            </div>
          )}
        </div>

        {!fallbackPlugin && (
          <div className="empty-inline">
            The Fallback LLM plugin is not installed. Install its .aceplugin
            file in the Plugins section below, then enable it.
          </div>
        )}
        {fallbackPlugin && !fallbackEnabled && (
          <div className="empty-inline">
            Fallback LLM is installed but disabled. Enable it in the Plugins
            section below to create chains.
          </div>
        )}
        {fallbackEnabled && fallbackConnections.length === 0 && (
          <div className="empty-inline">
            No fallback chain yet. Add one to continue on another model after a
            failure.
          </div>
        )}
        {fallbackEnabled && (
          <div className="chain-list">
            {fallbackConnections.map((connection) => {
              const isDefault = settings.default_connection_id === connection.id;
              return (
                <div className="chain-card" key={connection.id}>
                  <div>
                    <div className="connection-title">
                      <strong>{connection.label}</strong>
                      {isDefault && (
                        <span className="badge badge-default">Default</span>
                      )}
                      {!connection.enabled && (
                        <span className="badge badge-muted">Disabled</span>
                      )}
                    </div>
                    <div className="chain-summary">{describeChain(connection)}</div>
                  </div>
                  <div className="connection-actions">
                    <button
                      className="btn btn-ghost btn-small"
                      onClick={() => void setDefault(connection)}
                      disabled={isDefault || !connection.enabled}
                    >
                      {isDefault ? "In use" : "Use"}
                    </button>
                    <button
                      className="btn btn-ghost btn-small"
                      onClick={() =>
                        setEditor({ mode: "edit", connection })
                      }
                    >
                      Edit chain
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
        {fallbackEnabled && fallbackPreset && chainCandidates.length < 2 && (
          <p className="field-hint">
            Tip: add at least two connections (local or cloud) to make a chain
            useful.
          </p>
        )}
      </section>

      <PluginsSection
        data={pluginsData}
        loading={loading}
        onRefresh={async () => {
          await loadEverything(false);
          await onRefreshApp();
        }}
        onToast={say}
      />

      <section className="panel">
        <h3>
          Safety mode
          <HelpTip
            label="About safety modes"
            text="Controls when tool actions ask for approval. Default: Balanced. The mode applies to every tool call, and every decision is written to the Activity log. Protected Windows and ACE paths stay blocked in every mode."
          />
        </h3>
        <p className="panel-sub">
          How much ACE may do without asking. The mode applies to every tool
          call and is recorded in the Activity log.
        </p>
        <select
          className="settings-select"
          value={mode}
          onChange={(event) => void changeSafetyMode(event.target.value)}
        >
          {safetyModes.map((safety) => (
            <option key={safety} value={safety}>
              {safety.charAt(0).toUpperCase() + safety.slice(1)}
            </option>
          ))}
        </select>
        <p className="mode-help">{modeHelp[mode]}</p>
        <p className="auto-save-note">
          Saved immediately — no need to press Save changes.
        </p>
        <div className="tier-note">
          Protected system folders (Windows, Program Files) and ACE's own files
          can never be edited or deleted by file tools, even in Unrestricted.
        </div>
      </section>

      <section className="panel">
        <h3>
          Allowed folders
          <HelpTip
            label="About allowed folders"
            text="Folders where writes and deletes follow the selected safety mode. Default: the ACE workspace, Downloads, Documents and Desktop. Paths outside this list trigger an approval; reads are not limited. One path per line."
          />
        </h3>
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
          <h3>
            Max agent steps
            <HelpTip
              label="About max agent steps"
              text="How many model/tool rounds one message may use before ACE stops and reports. Default: 12. Higher values allow longer multi-step tasks but can use more tokens and time; the limit is a safety net, not a budget cap."
            />
          </h3>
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

      <section className="panel panel-row">
        <div>
          <h3>
            Temperature
            <HelpTip
              label="About temperature"
              text="Controls randomness. Default: 0.4. Lower values are more focused and repeatable; higher values are more varied. It is sent to every provider and can be rejected by models that do not support it. It does not affect tool approvals or safety."
            />
          </h3>
          <p className="panel-sub">
            Lower is more focused, higher is more varied. Default 0.4.
          </p>
        </div>
        <input
          className="number-input"
          type="number"
          min={0}
          max={1.5}
          step={0.1}
          value={temperature}
          onChange={(event) => setTemperature(event.target.value)}
        />
      </section>

      <section className="panel">
        <h3>
          Image reading
          <HelpTip
            label="About image reading"
            text="Auto uses local extraction by default to save image limits. Extract reads images locally with OCR and sends text evidence to the model (no image bytes). Direct sends image bytes to a vision-capable model and may use image limits/tokens."
          />
        </h3>
        <p className="panel-sub">
          Control how ACE handles attached images. Extract is best for limited
          or non-vision models; Direct is best for vision-capable models.
        </p>

        <div className="panel-row">
          <div>
            <div className="setting-label">Image input mode</div>
            <p className="panel-sub">
              Auto: local extraction by default (saves image limits). Use Direct for vision-capable models.
            </p>
          </div>
          <select
            className="settings-select"
            value={imageInputMode}
            onChange={(event) =>
              setImageInputMode(event.target.value as Settings["image_input_mode"])
            }
          >
            <option value="auto">Auto (recommended)</option>
            <option value="extract">Extract locally (OCR/text evidence)</option>
            <option value="direct">Direct to vision model</option>
          </select>
        </div>

        <label className="check-field" style={{ marginTop: 12 }}>
          <input
            type="checkbox"
            checked={imageExtractOcr}
            onChange={(event) => setImageExtractOcr(event.target.checked)}
          />
          <span>
            Use OCR during local extraction
            <HelpTip
              label="About OCR"
              text="OCR extracts readable text from screenshots, documents, and UI images. It runs locally in ACE. Disable it only if you want faster/rougher extraction and do not need text."
            />
          </span>
        </label>

        <div className="panel-row" style={{ marginTop: 12 }}>
          <div>
            <div className="setting-label">Direct image max</div>
            <p className="panel-sub">
              Max images sent directly in one request. Extra images fall back to local extraction.
            </p>
          </div>
          <input
            className="number-input"
            type="number"
            min={1}
            max={20}
            value={imageDirectMaxImages}
            onChange={(event) => setImageDirectMaxImages(event.target.value)}
          />
        </div>

        <div className="panel-row" style={{ marginTop: 12 }}>
          <div>
            <div className="setting-label">Extract text limit</div>
            <p className="panel-sub">
              Max OCR characters per image included as evidence for the model.
            </p>
          </div>
          <input
            className="number-input"
            type="number"
            min={1000}
            max={60000}
            step={500}
            value={imageExtractMaxChars}
            onChange={(event) => setImageExtractMaxChars(event.target.value)}
          />
        </div>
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
          v0.2.0 adds local and cloud connections, Windows Credential Manager
          key storage, user-installed provider plugins and token/cost tracking.
          Semantic memory moves to v0.2.1. Local Ollama remains a full option,
          not a fallback.
        </p>
        {!ollamaOnline && (
          <button
            className="btn btn-ghost"
            onClick={() => void onStartOllama()}
            disabled={startingOllama}
          >
            {startingOllama ? "Starting…" : "Start Ollama"}
          </button>
        )}
      </section>

      {editor && (
        <ConnectionEditor
          mode={editor.mode}
          connection={editor.connection}
          presetId={editor.presetId}
          presets={presets}
          connections={connections}
          catalog={catalog}
          onClose={() => setEditor(null)}
          onSaved={refreshAfterConnectionChange}
          onToast={say}
        />
      )}

      {pickerOpen && (
        <ModelPicker
          catalog={catalog}
          selectedConnectionId={settings.default_connection_id}
          currentModel={settings.default_model}
          cost={settings.default_model_cost}
          title="Default model for new chats"
          onClose={() => setPickerOpen(false)}
          onSelect={(connectionId, model, cost) => {
            void onSave({
              default_connection_id: connectionId,
              default_model: model,
              default_model_cost: cost,
            }).then(() => {
              say("Default model saved.");
              setPickerOpen(false);
            });
          }}
        />
      )}
    </div>
  );
}

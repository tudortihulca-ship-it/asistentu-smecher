import { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type {
  Catalog,
  Connection,
  Preset,
  ProviderModel,
} from "../types";
import { HelpLabel, HelpTip } from "./HelpTip";

type Props = {
  mode: "create" | "edit";
  connection?: Connection;
  presetId?: string;
  presets: Preset[];
  connections: Connection[];
  catalog: Catalog | null;
  onClose: () => void;
  onSaved: () => Promise<void> | void;
  onToast: (message: string) => void;
};

type ChainTarget = {
  connection_id: string;
  model: string;
  label?: string;
};

const kindNames: Record<string, string> = {
  ollama: "Ollama (local)",
  openai_compat: "OpenAI-compatible",
  anthropic: "Anthropic",
  fallback_llm: "Fallback chain",
};

function kindName(kind: string): string {
  return kindNames[kind] || kind.replace(/_/g, " ");
}

function stringConfig(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" ? (value as Record<string, unknown>) : {};
}

export function ConnectionEditor({
  mode,
  connection,
  presetId,
  presets,
  connections,
  catalog,
  onClose,
  onSaved,
  onToast,
}: Props) {
  const editing = mode === "edit" && Boolean(connection);
  const initialPreset =
    connection?.preset_id ||
    (connection ? presets.find((item) => item.kind === connection.kind)?.id : "") ||
    presetId ||
    "";
  const [selectedPreset, setSelectedPreset] = useState(initialPreset);
  const preset = presets.find((item) => item.id === selectedPreset);
  const kind = connection?.kind || preset?.kind || "";
  const isFallback = kind === "fallback_llm";
  const config = stringConfig(connection?.config);

  const [label, setLabel] = useState(
    connection?.label || preset?.label || ""
  );
  const [baseUrl, setBaseUrl] = useState(
    connection?.base_url || preset?.base_url || ""
  );
  const [defaultModel, setDefaultModel] = useState(
    connection?.default_model ||
      (isFallback ? "chain" : "") ||
      ""
  );
  const [apiKey, setApiKey] = useState("");
  const [hasKey, setHasKey] = useState(Boolean(connection?.has_key));
  const [enabled, setEnabled] = useState(connection?.enabled ?? true);
  const [chain, setChain] = useState<ChainTarget[]>(() => {
    const raw = config.chain;
    if (!Array.isArray(raw)) return [];
    return raw
      .filter((item): item is Record<string, unknown> => !!item && typeof item === "object")
      .map((item) => ({
        connection_id: String(item.connection_id || ""),
        model: String(item.model || ""),
        label: item.label ? String(item.label) : undefined,
      }));
  });
  const [autoContinue, setAutoContinue] = useState(
    config.auto_continue !== false
  );
  const [models, setModels] = useState<Record<string, ProviderModel[]>>(() => {
    const map: Record<string, ProviderModel[]> = {};
    for (const entry of catalog?.connections || []) {
      map[entry.id] = entry.models;
    }
    return map;
  });
  const [modelErrors, setModelErrors] = useState<Record<string, string>>({});
  const [loadingModels, setLoadingModels] = useState<Record<string, boolean>>({});
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<string>("");
  const [error, setError] = useState("");

  const requiresKey = Boolean(preset?.requires_key ?? config.requires_key ?? (kind === "openai_compat" || kind === "anthropic"));
  const presetSuggested = useMemo(() => {
    const raw = preset?.suggested_models ?? config.suggested_models;
    return Array.isArray(raw) ? raw.map(String) : [];
  }, [preset, config.suggested_models]);
  const modelSuggestions = useMemo(() => {
    const current = connection ? models[connection.id] || [] : [];
    const list = [
      ...current.map((item) => item.id),
      ...presetSuggested,
    ];
    return Array.from(new Set(list.filter(Boolean)));
  }, [connection, models, presetSuggested]);

  useEffect(() => {
    if (!isFallback) return;
    for (const target of chain) {
      if (target.connection_id && !models[target.connection_id]) {
        void loadModels(target.connection_id);
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isFallback]);

  const applyPreset = (id: string) => {
    setSelectedPreset(id);
    const next = presets.find((item) => item.id === id);
    if (!next) return;
    setLabel(next.label);
    setBaseUrl(next.base_url || "");
    setDefaultModel(next.kind === "fallback_llm" ? "chain" : "");
    setTestResult("");
  };

  async function loadModels(connectionId: string) {
    if (!connectionId) return;
    setLoadingModels((previous) => ({ ...previous, [connectionId]: true }));
    setModelErrors((previous) => {
      const next = { ...previous };
      delete next[connectionId];
      return next;
    });
    try {
      const result = await api.connectionModels(connectionId, true);
      setModels((previous) => ({ ...previous, [connectionId]: result.models }));
    } catch (err) {
      setModelErrors((previous) => ({
        ...previous,
        [connectionId]: String(err),
      }));
    } finally {
      setLoadingModels((previous) => ({ ...previous, [connectionId]: false }));
    }
  }

  const chainCandidates = connections.filter(
    (item) =>
      item.enabled &&
      item.kind !== "fallback_llm" &&
      item.id !== connection?.id &&
      item.provider_available
  );

  const addTarget = () => {
    const candidate = chainCandidates[0];
    if (!candidate) {
      setError("Add another connection before building a fallback chain.");
      return;
    }
    void loadModels(candidate.id);
    setChain((previous) => [
      ...previous,
      {
        connection_id: candidate.id,
        model: candidate.default_model || models[candidate.id]?.[0]?.id || "",
      },
    ]);
  };

  const updateTarget = (index: number, patch: Partial<ChainTarget>) => {
    setChain((previous) =>
      previous.map((item, itemIndex) =>
        itemIndex === index ? { ...item, ...patch } : item
      )
    );
  };

  const moveTarget = (index: number, direction: -1 | 1) => {
    setChain((previous) => {
      const next = [...previous];
      const target = index + direction;
      if (target < 0 || target >= next.length) return previous;
      [next[index], next[target]] = [next[target], next[index]];
      return next;
    });
  };

  const removeTarget = (index: number) => {
    setChain((previous) => previous.filter((_item, itemIndex) => itemIndex !== index));
  };

  const validate = (): string => {
    if (!editing && !preset) return "Choose a provider first.";
    if (!label.trim()) return "Give this connection a name.";
    if (!editing && kind === "openai_compat" && !baseUrl.trim()) {
      return "Add the provider's base URL.";
    }
    if (isFallback) {
      if (!chain.length) return "Add at least one model to the fallback chain.";
      for (const target of chain) {
        if (!target.connection_id) return "Choose a connection for every target.";
        if (!target.model.trim()) return "Choose a model for every target.";
      }
    }
    return "";
  };

  const save = async () => {
    const problem = validate();
    if (problem) {
      setError(problem);
      return;
    }
    setSaving(true);
    setError("");
    setTestResult("");
    try {
      const payload: Record<string, unknown> = {};
      if (editing) {
        payload.label = label.trim();
        if (kind !== "ollama" && !isFallback) payload.base_url = baseUrl.trim();
        payload.default_model = defaultModel.trim();
        payload.enabled = enabled;
        if (isFallback) {
          payload.config = {
            ...config,
            chain: chain.map((item) => ({
              connection_id: item.connection_id,
              model: item.model.trim(),
            })),
            auto_continue: autoContinue,
          };
        }
        if (apiKey.trim()) payload.api_key = apiKey.trim();
        await api.updateConnection(connection!.id, payload);
        onToast("Connection updated.");
      } else {
        payload.preset_id = preset!.id;
        payload.kind = kind;
        payload.label = label.trim();
        payload.base_url = baseUrl.trim();
        payload.default_model = defaultModel.trim() || (isFallback ? "chain" : "");
        payload.enabled = enabled;
        if (isFallback) {
          payload.config = {
            chain: chain.map((item) => ({
              connection_id: item.connection_id,
              model: item.model.trim(),
            })),
            auto_continue: autoContinue,
          };
        }
        if (apiKey.trim()) payload.api_key = apiKey.trim();
        await api.createConnection(payload);
        onToast("Connection added.");
      }
      await onSaved();
      onClose();
    } catch (err) {
      setError(String(err));
    } finally {
      setSaving(false);
    }
  };

  const test = async () => {
    if (!editing || !connection) return;
    setTesting(true);
    setTestResult("");
    try {
      const result = await api.testConnection(connection.id);
      if (result.ok) {
        const modelCount = result.models ?? 0;
        setTestResult(`Connected · ${modelCount} model${modelCount === 1 ? "" : "s"} found`);
      } else {
        setTestResult(`Failed: ${result.error || "unknown error"}`);
      }
      await onSaved();
    } catch (err) {
      setTestResult(String(err));
    } finally {
      setTesting(false);
    }
  };

  const removeKey = async () => {
    if (!editing || !connection) return;
    if (!window.confirm("Remove the saved API key for this connection?")) return;
    try {
      await api.updateConnection(connection.id, { clear_key: true });
      setHasKey(false);
      onToast("API key removed from Windows Credential Manager.");
      await onSaved();
    } catch (err) {
      setError(String(err));
    }
  };

  return (
    <div className="modal-overlay" role="presentation" onMouseDown={onClose}>
      <div
        className="modal connection-editor"
        role="dialog"
        aria-modal="true"
        aria-labelledby="connection-editor-title"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="modal-head">
          <div>
            <h3 id="connection-editor-title">
              {editing ? `Edit ${connection?.label}` : "Add connection"}
            </h3>
            <p>
              {editing
                ? `${kindName(kind)} connection`
                : "Choose a provider, then add your own key if it needs one."}
            </p>
          </div>
          <button className="icon-button" onClick={onClose} aria-label="Close">
            ×
          </button>
        </div>

        {error && <div className="error-banner">{error}</div>}

        <div className="form-grid">
          {!editing && (
            <label className="field">
              <HelpLabel
                help="The provider template. Cloud presets only fill in a base URL; they do not include keys or models. Custom OpenAI-compatible works with LM Studio, vLLM and llama.cpp."
              >
                Provider
              </HelpLabel>
              <select
                className="settings-select"
                value={selectedPreset}
                onChange={(event) => applyPreset(event.target.value)}
              >
                <option value="">Choose a provider…</option>
                <optgroup label="Local">
                  <option value="custom_local" disabled>
                    Ollama is already listed below
                  </option>
                </optgroup>
                <optgroup label="Cloud">
                  {presets
                    .filter((item) => !item.plugin_id && item.kind !== "fallback_llm")
                    .map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.label}
                        {item.free_tier ? " · free tier" : ""}
                      </option>
                    ))}
                </optgroup>
                {presets.some((item) => item.plugin_id) && (
                  <optgroup label="Plugins">
                    {presets
                      .filter((item) => item.plugin_id)
                      .map((item) => (
                        <option key={item.id} value={item.id}>
                          {item.label} · {item.plugin_name || "plugin"}
                        </option>
                      ))}
                  </optgroup>
                )}
              </select>
              {preset?.description && (
                <span className="field-hint">{preset.description}</span>
              )}
            </label>
          )}

          <label className="field">
            <HelpLabel
              help={`A name shown in the model picker and usage log. Default: the provider name. Changing it only affects labels, never the connection itself.`}
            >
              Name
            </HelpLabel>
            <input
              className="text-input"
              value={label}
              maxLength={80}
              onChange={(event) => setLabel(event.target.value)}
              placeholder="My provider"
            />
          </label>

          {kind !== "ollama" && !isFallback && (
            <label className="field">
              <HelpLabel
                help={`The provider's API root, including the version path, for example https://api.openai.com/v1. Default: the preset's URL. Leave off the trailing /chat/completions.`}
              >
                Base URL
              </HelpLabel>
              <input
                className="text-input mono"
                value={baseUrl}
                onChange={(event) => setBaseUrl(event.target.value)}
                placeholder="https://api.example.com/v1"
                spellCheck={false}
              />
            </label>
          )}

          {!isFallback && (
            <label className="field">
              <HelpLabel
                help={`Optional. The model used when this connection is selected and no model is chosen. Default: empty, which uses the first model the provider lists. Impacts only new chats; the header picker overrides it per selection.`}
              >
                Default model
              </HelpLabel>
              <input
                className="text-input mono"
                value={defaultModel}
                onChange={(event) => setDefaultModel(event.target.value)}
                placeholder={presetSuggested[0] || "Choose after saving"}
                list="connection-model-suggestions"
                spellCheck={false}
              />
              <datalist id="connection-model-suggestions">
                {modelSuggestions.map((name) => (
                  <option key={name} value={name} />
                ))}
              </datalist>
              <span className="field-hint">
                Optional. The picker in the header always wins.
              </span>
            </label>
          )}

          {kind !== "ollama" && !isFallback && (
            <div className="field">
              <HelpLabel
                help={`Stored in Windows Credential Manager, never in the database, logs, traces or chat traffic. Default: no key. Without a required key, model discovery and chat fail with a clear message. Saving a new key replaces the old one.`}
              >
                API key
              </HelpLabel>
              <input
                className="text-input"
                type="password"
                value={apiKey}
                autoComplete="new-password"
                onChange={(event) => setApiKey(event.target.value)}
                placeholder={hasKey ? "Key saved — leave blank to keep" : "Paste your API key"}
                spellCheck={false}
              />
              <span className="field-hint">
                {hasKey
                  ? "A key is saved for this connection."
                  : "No key saved yet."}{" "}
                {!requiresKey && "Optional for endpoints that do not ask for one. "}
                {preset?.key_url && (
                  <a href={preset.key_url} target="_blank" rel="noreferrer">
                    Get a key
                  </a>
                )}
                {hasKey && (
                  <button
                    type="button"
                    className="link-button"
                    onClick={() => void removeKey()}
                  >
                    Remove saved key
                  </button>
                )}
              </span>
            </div>
          )}

          {editing && (
            <label className="check-field">
              <input
                type="checkbox"
                checked={enabled}
                onChange={(event) => setEnabled(event.target.checked)}
              />
              <span>
                Enabled
                <HelpTip text="Disabled connections are hidden from the model picker and never called. Default: enabled. Existing chats keep their history." />
              </span>
            </label>
          )}
        </div>

        {isFallback && (
          <section className="chain-editor">
            <div className="chain-head">
              <div>
                <h4>
                  Fallback chain
                  <HelpTip
                    label="About the fallback chain"
                    text="ACE tries these models in order. If a model fails before answering, the next one starts silently. If it fails mid-answer, ACE can append a visible divider and continue with the next model. It never switches while a tool call or approval is pending."
                  />
                </h4>
                <p>
                  Tried top to bottom. The first model is the primary. Keys stay
                  with each connection.
                </p>
              </div>
              <button className="btn btn-ghost btn-small" onClick={addTarget} type="button">
                + Add model
              </button>
            </div>

            {chain.length === 0 && (
              <div className="empty-inline">
                No targets yet. Add at least one model from an existing
                connection.
              </div>
            )}

            <div className="chain-rows">
              {chain.map((target, index) => {
                const list = models[target.connection_id] || [];
                const loadError = modelErrors[target.connection_id];
                return (
                  <div className="chain-row" key={`${target.connection_id}-${index}`}>
                    <span className="chain-index">{index + 1}</span>
                    <div className="chain-fields">
                      <select
                        className="settings-select compact"
                        value={target.connection_id}
                        onChange={(event) => {
                          const nextId = event.target.value;
                          const nextConnection = chainCandidates.find(
                            (item) => item.id === nextId
                          );
                          void loadModels(nextId);
                          updateTarget(index, {
                            connection_id: nextId,
                            model:
                              nextConnection?.default_model ||
                              models[nextId]?.[0]?.id ||
                              "",
                          });
                        }}
                      >
                        {chainCandidates.length === 0 && (
                          <option value="">No other connections</option>
                        )}
                        {chainCandidates.map((item) => (
                          <option key={item.id} value={item.id}>
                            {item.label}
                          </option>
                        ))}
                      </select>
                      <input
                        className="text-input mono"
                        value={target.model}
                        list={`chain-models-${index}`}
                        placeholder={
                          loadingModels[target.connection_id]
                            ? "Loading models…"
                            : "Model id"
                        }
                        onChange={(event) =>
                          updateTarget(index, { model: event.target.value })
                        }
                        spellCheck={false}
                      />
                      <datalist id={`chain-models-${index}`}>
                        {list.map((model) => (
                          <option key={model.id} value={model.id} />
                        ))}
                      </datalist>
                      <button
                        type="button"
                        className="icon-button"
                        title="Refresh models"
                        onClick={() => void loadModels(target.connection_id)}
                      >
                        ↻
                      </button>
                    </div>
                    <div className="chain-actions">
                      <button
                        type="button"
                        className="icon-button"
                        title="Move up"
                        disabled={index === 0}
                        onClick={() => moveTarget(index, -1)}
                      >
                        ↑
                      </button>
                      <button
                        type="button"
                        className="icon-button"
                        title="Move down"
                        disabled={index === chain.length - 1}
                        onClick={() => moveTarget(index, 1)}
                      >
                        ↓
                      </button>
                      <button
                        type="button"
                        className="icon-button danger"
                        title="Remove"
                        onClick={() => removeTarget(index)}
                      >
                        ×
                      </button>
                    </div>
                    {loadError && (
                      <div className="chain-error">
                        Could not load models: {loadError}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>

            <label className="check-field">
              <input
                type="checkbox"
                checked={autoContinue}
                onChange={(event) => setAutoContinue(event.target.checked)}
              />
              <span>
                Continue mid-answer after a failure
                <HelpTip
                  label="About mid-answer continuation"
                  text="On: if a model fails after it already wrote part of an answer, ACE keeps that text, inserts a visible divider and continues with the next model. Off: ACE stops and keeps the partial answer. Default: on. Tool calls and approvals never switch automatically."
                />
              </span>
            </label>
          </section>
        )}

        <div className="modal-actions">
          {editing && (
            <button className="btn btn-ghost" onClick={() => void test()} disabled={testing}>
              {testing ? "Testing…" : "Test connection"}
            </button>
          )}
          {testResult && (
            <span className={`test-result ${testResult.startsWith("Connected") ? "ok" : "bad"}`}>
              {testResult}
            </span>
          )}
          <span className="spacer" />
          <button className="btn btn-ghost" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" onClick={() => void save()} disabled={saving}>
            {saving ? "Saving…" : editing ? "Save connection" : "Add connection"}
          </button>
        </div>
      </div>
    </div>
  );
}

import { useRef, useState } from "react";
import { api } from "../api";
import type { PluginsResponse } from "../types";
import { HelpTip } from "./HelpTip";

type Props = {
  data: PluginsResponse | null;
  loading: boolean;
  onRefresh: () => Promise<void>;
  onToast: (message: string) => void;
};

function fileToBase64(file: File): Promise<string> {
  return file.arrayBuffer().then((buffer) => {
    const bytes = new Uint8Array(buffer);
    let binary = "";
    const chunk = 0x8000;
    for (let index = 0; index < bytes.length; index += chunk) {
      binary += String.fromCharCode(...bytes.subarray(index, index + chunk));
    }
    return btoa(binary);
  });
}

export function PluginsSection({ data, loading, onRefresh, onToast }: Props) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  const run = async (action: string, task: () => Promise<unknown>, success: string) => {
    setBusy(action);
    setError("");
    setMessage("");
    try {
      await task();
      setMessage(success);
      await onRefresh();
      onToast(success);
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy("");
    }
  };

  const install = async (file: File | undefined) => {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".aceplugin")) {
      setError("Choose a .aceplugin file.");
      return;
    }
    if (file.size > 25 * 1024 * 1024) {
      setError("Plugin files must be 25 MB or smaller.");
      return;
    }
    setBusy("install");
    setError("");
    setMessage("");
    try {
      const encoded = await fileToBase64(file);
      const result = await api.installPlugin(encoded);
      setMessage(
        `${result.plugin.name} ${result.plugin.version} installed. Review its permissions, then enable it.`
      );
      await onRefresh();
      onToast("Plugin installed. It is disabled until you enable it.");
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy("");
      if (inputRef.current) inputRef.current.value = "";
    }
  };

  const plugins = data?.plugins ?? [];

  return (
    <section className="panel">
      <div className="panel-heading">
        <div>
          <h3>
            Plugins
            <HelpTip
              label="About plugins"
              text="Plugins are .aceplugin files you install yourself. Provider plugins add new model sources and presets. They run as trusted Python code inside ACE; 0.2.0 shows declared permissions and requires an explicit enable step, but does not sandbox or sign them. Default: no plugins installed."
            />
          </h3>
          <p className="panel-sub">
            Add capabilities separately from the app. Install only plugins you
            trust.
          </p>
        </div>
        <div className="panel-actions">
          <input
            ref={inputRef}
            type="file"
            accept=".aceplugin"
            hidden
            onChange={(event) => void install(event.target.files?.[0])}
          />
          <button
            className="btn btn-ghost"
            onClick={() => inputRef.current?.click()}
            disabled={busy === "install"}
          >
            {busy === "install" ? "Installing…" : "Install .aceplugin"}
          </button>
        </div>
      </div>

      {data?.trust_warning && (
        <div className="trust-warning">
          <strong>Trust warning.</strong> {data.trust_warning}
        </div>
      )}

      {error && <div className="error-banner">{error}</div>}
      {message && <div className="info-banner">{message}</div>}

      {loading && !data && <div className="empty-inline">Loading plugins…</div>}
      {!loading && plugins.length === 0 && (
        <div className="empty-inline">
          No plugins installed. The Fallback LLM plugin is distributed as a
          separate .aceplugin file.
        </div>
      )}

      <div className="plugin-list">
        {plugins.map((plugin) => (
          <div className="plugin-card" key={plugin.id}>
            <div className="plugin-main">
              <div className="plugin-title">
                <span>{plugin.name}</span>
                {plugin.version && <span className="muted">v{plugin.version}</span>}
                <span
                  className={`badge ${plugin.enabled && plugin.loaded ? "badge-ok" : "badge-muted"}`}
                >
                  {plugin.enabled && plugin.loaded
                    ? "Enabled"
                    : plugin.enabled
                    ? "Enabled · error"
                    : "Disabled"}
                </span>
              </div>
              {plugin.description && (
                <p className="plugin-desc">{plugin.description}</p>
              )}
              <div className="plugin-meta">
                {plugin.author && <span>By {plugin.author}</span>}
                {plugin.provider_kind && (
                  <span className="mono">kind: {plugin.provider_kind}</span>
                )}
                {plugin.api_version && <span>API v{plugin.api_version}</span>}
              </div>
              {plugin.permissions.length > 0 && (
                <div className="permission-row">
                  <span className="permission-label">
                    Declared permissions
                    <HelpTip
                      label="About plugin permissions"
                      text="These labels come from the plugin manifest. They describe what the plugin intends to do, but they are informational in 0.2.0. A plugin still runs as trusted code with the app's access."
                    />
                  </span>
                  {plugin.permissions.map((permission) => (
                    <span className="permission-chip" key={permission}>
                      {permission}
                    </span>
                  ))}
                </div>
              )}
              {plugin.error && (
                <div className="plugin-error">Error: {plugin.error}</div>
              )}
              {!plugin.valid && (
                <div className="plugin-error">
                  This plugin's manifest is invalid. Remove it and install a valid
                  package.
                </div>
              )}
            </div>
            <div className="plugin-actions">
              {plugin.enabled ? (
                <button
                  className="btn btn-ghost btn-small"
                  disabled={busy === `disable-${plugin.id}`}
                  onClick={() =>
                    void run(
                      `disable-${plugin.id}`,
                      () => api.disablePlugin(plugin.id),
                      `${plugin.name} disabled.`
                    )
                  }
                >
                  Disable
                </button>
              ) : (
                <button
                  className="btn btn-primary btn-small"
                  disabled={!plugin.valid || busy === `enable-${plugin.id}`}
                  onClick={() =>
                    void run(
                      `enable-${plugin.id}`,
                      () => api.enablePlugin(plugin.id),
                      `${plugin.name} enabled.`
                    )
                  }
                >
                  Enable
                </button>
              )}
              <button
                className="btn btn-danger-ghost btn-small"
                disabled={busy === `remove-${plugin.id}`}
                onClick={() => {
                  if (
                    !window.confirm(
                      `Remove ${plugin.name}? Connections that use it will stop working until it is reinstalled.`
                    )
                  ) {
                    return;
                  }
                  void run(
                    `remove-${plugin.id}`,
                    () => api.removePlugin(plugin.id),
                    `${plugin.name} removed.`
                  );
                }}
              >
                Remove
              </button>
            </div>
          </div>
        ))}
      </div>

      {data?.plugin_dir && (
        <p className="panel-sub mono plugin-dir">Plugin folder: {data.plugin_dir}</p>
      )}
    </section>
  );
}

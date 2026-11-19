import type {
  Catalog,
  CatalogConnection,
  ProviderModel,
  Status,
  UsageTotals,
  View,
} from "../types";

const titles: Record<View, string> = {
  chat: "Chat",
  activity: "Activity",
  settings: "Settings",
};

const SEP = "\u0000";

type Props = {
  view: View;
  status: Status | null;
  catalog: Catalog | null;
  selectedConnectionId: string;
  currentModel: string;
  usage: UsageTotals;
  backendDown: boolean;
  startingOllama: boolean;
  onModelChange: (connectionId: string, model: string) => void;
  onOpenSettings: () => void;
  onStartOllama: () => void;
};

function kindLabel(kind: string): string {
  if (kind === "ollama") return "Local";
  if (kind === "anthropic") return "Anthropic";
  if (kind === "openai_compat") return "Cloud";
  if (kind === "fallback_llm") return "Fallback";
  return kind.replace(/_/g, " ");
}

function formatTokens(value: number): string {
  if (!value) return "0";
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1)}k`;
  return String(value);
}

function formatCost(value: number): string {
  if (!value) return "$0";
  if (value < 0.0001) return "<$0.0001";
  return `$${value.toFixed(4)}`;
}

export function Header({
  view,
  status,
  catalog,
  selectedConnectionId,
  currentModel,
  usage,
  backendDown,
  startingOllama,
  onModelChange,
  onOpenSettings,
  onStartOllama,
}: Props) {
  const fallbackGroup: CatalogConnection[] =
    !catalog && status
      ? [
          {
            id: "ollama-local",
            kind: "ollama",
            label: "Ollama (local)",
            base_url: "",
            default_model: "",
            config: {},
            enabled: true,
            has_key: false,
            requires_key: false,
            free_tier: true,
            is_local: true,
            preset_id: "ollama",
            provider_available: true,
            status: status.ollama.online ? "ok" : "error",
            error: status.ollama.online ? null : "Ollama is offline",
            models: status.ollama.models.map(
              (model): ProviderModel => ({
                id: model.name,
                name: model.name,
                connection_id: "ollama-local",
                connection_label: "Ollama (local)",
                provider: "ollama",
                supports_tools: true,
                supports_vision: false,
                free: true,
                pricing: null,
              })
            ),
          },
        ]
      : [];

  const groups = (catalog?.connections || fallbackGroup).filter(
    (entry) => entry.models.length > 0
  );
  const selectedEntry =
    groups.find((entry) => entry.id === selectedConnectionId) ||
    groups.find((entry) =>
      entry.models.some((model) => model.id === currentModel)
    );
  const selectedValue =
    selectedEntry && currentModel
      ? `${selectedEntry.id}${SEP}${currentModel}`
      : "";
  const localSelected = selectedEntry?.kind === "ollama";
  const online = localSelected
    ? Boolean(status?.ollama.online)
    : selectedEntry
    ? selectedEntry.status === "ok"
    : false;
  const modelKnown = Boolean(selectedEntry && currentModel);
  const totalConnections = catalog?.connections.length ?? 0;

  return (
    <header className="topbar">
      <div className="topbar-title">{titles[view]}</div>
      <div className="topbar-right">
        {backendDown && <span className="chip chip-danger">Backend offline</span>}
        {usage.total_tokens > 0 && (
          <span
            className="usage-badge"
            title={`Session usage: ${usage.prompt_tokens} prompt + ${usage.completion_tokens} completion tokens${
              usage.estimated_cost
                ? ` · estimated cost ${formatCost(usage.estimated_cost)}`
                : " · local/free or unknown pricing"
            }`}
          >
            {formatTokens(usage.total_tokens)} tok ·{" "}
            {usage.estimated_cost ? formatCost(usage.estimated_cost) : "free"}
          </span>
        )}
        <span
          className={`status-dot ${
            modelKnown ? (online ? "online" : "offline") : "idle"
          }`}
        />
        <span className="status-label">
          {selectedEntry
            ? `${selectedEntry.label}${modelKnown ? "" : " · no model"}`
            : totalConnections > 0
            ? "Choose a model"
            : "No connection"}
        </span>
        {localSelected && !online && (
          <button
            className="btn btn-ghost"
            onClick={onStartOllama}
            disabled={startingOllama}
          >
            {startingOllama ? "Starting…" : "Start Ollama"}
          </button>
        )}
        <select
          className="model-select wide"
          value={selectedValue}
          onChange={(event) => {
            const value = event.target.value;
            if (!value) {
              onModelChange("", "");
              return;
            }
            const [connectionId, ...rest] = value.split(SEP);
            onModelChange(connectionId, rest.join(SEP));
          }}
          disabled={groups.length === 0}
          title="Model and connection"
          aria-label="Model and connection"
        >
          {groups.length === 0 && <option value="">No models — open Settings</option>}
          {groups.length > 0 && selectedValue === "" && (
            <option value="">Choose a model…</option>
          )}
          {groups.map((entry) => (
            <optgroup
              key={entry.id}
              label={`${entry.label} · ${kindLabel(entry.kind)}`}
            >
              {entry.models.map((model) => (
                <option
                  key={`${entry.id}${SEP}${model.id}`}
                  value={`${entry.id}${SEP}${model.id}`}
                >
                  {model.name || model.id}
                  {model.free ? " · free" : ""}
                </option>
              ))}
            </optgroup>
          ))}
        </select>
        <button
          className="icon-button"
          onClick={onOpenSettings}
          title="Connection and model settings"
          aria-label="Connection and model settings"
        >
          ⚙
        </button>
      </div>
    </header>
  );
}

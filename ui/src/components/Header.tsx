import { useState } from "react";
import type {
  Catalog,
  CatalogConnection,
  ModelCost,
  ProviderModel,
  Status,
  UsageTotals,
  View,
} from "../types";
import { ModelPicker } from "./ModelPicker";

const titles: Record<View, string> = {
  chat: "Chat",
  activity: "Activity",
  settings: "Settings",
};

const COST_LABELS: Record<ModelCost, string> = {
  free: "Free",
  paid: "Paid",
  any: "Any",
};

type Props = {
  view: View;
  status: Status | null;
  catalog: Catalog | null;
  selectedConnectionId: string;
  currentModel: string;
  modelCost: ModelCost;
  usage: UsageTotals;
  backendDown: boolean;
  startingOllama: boolean;
  onModelChange: (
    connectionId: string,
    model: string,
    cost: ModelCost
  ) => void;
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
  modelCost,
  usage,
  backendDown,
  startingOllama,
  onModelChange,
  onOpenSettings,
  onStartOllama,
}: Props) {
  const [pickerOpen, setPickerOpen] = useState(false);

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
  const selectedModel = selectedEntry?.models.find(
    (model) => model.id === currentModel
  );
  const localSelected = selectedEntry?.kind === "ollama";
  const online = localSelected
    ? Boolean(status?.ollama.online)
    : selectedEntry
    ? selectedEntry.status === "ok"
    : false;
  const totalConnections = catalog?.connections.length ?? 0;

  const subtitle = !selectedEntry
    ? "Choose a provider"
    : currentModel
    ? selectedModel?.name || currentModel
    : `Auto · ${COST_LABELS[modelCost]}`;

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
            selectedEntry ? (online ? "online" : "offline") : "idle"
          }`}
        />
        {localSelected && !online && (
          <button
            className="btn btn-ghost"
            onClick={onStartOllama}
            disabled={startingOllama}
          >
            {startingOllama ? "Starting…" : "Start Ollama"}
          </button>
        )}
        <button
          type="button"
          className="model-button"
          onClick={() => setPickerOpen(true)}
          disabled={groups.length === 0}
          title={
            groups.length === 0
              ? "No models available. Open Settings to check your connection."
              : "Choose a connection and model"
          }
          aria-haspopup="dialog"
        >
          <span className="model-button-title">
            {selectedEntry
              ? selectedEntry.label
              : totalConnections > 0
              ? "No models available"
              : "No connection"}
          </span>
          <span className="model-button-sub">{subtitle}</span>
          <span className="model-button-chevron">▾</span>
        </button>
        <button
          className="icon-button"
          onClick={onOpenSettings}
          title="Connection and model settings"
          aria-label="Connection and model settings"
        >
          ⚙
        </button>
      </div>

      {pickerOpen && (
        <ModelPicker
          catalog={catalog}
          selectedConnectionId={selectedConnectionId}
          currentModel={currentModel}
          cost={modelCost}
          onClose={() => setPickerOpen(false)}
          onSelect={(connectionId, model, cost) => {
            onModelChange(connectionId, model, cost);
            setPickerOpen(false);
          }}
        />
      )}
    </header>
  );
}

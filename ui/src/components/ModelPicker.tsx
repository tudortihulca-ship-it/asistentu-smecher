import { useEffect, useMemo, useRef, useState } from "react";
import type {
  Catalog,
  CatalogConnection,
  ModelCost,
  ProviderModel,
} from "../types";

type Props = {
  catalog: Catalog | null;
  selectedConnectionId: string;
  currentModel: string;
  cost: ModelCost;
  title?: string;
  onClose: () => void;
  onSelect: (connectionId: string, model: string, cost: ModelCost) => void;
};

const COST_OPTIONS: Array<{ id: ModelCost; label: string }> = [
  { id: "free", label: "Free" },
  { id: "paid", label: "Paid" },
  { id: "any", label: "Any" },
];

function tierOf(entry: CatalogConnection, model: ProviderModel): ModelCost {
  if (entry.is_local || model.free) return "free";
  if (entry.free_tier && !model.pricing) return "free";
  return "paid";
}

function formatContext(value?: number | null): string {
  if (!value) return "";
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M ctx`;
  return `${Math.round(value / 1000)}k ctx`;
}

function autoPick(
  entry: CatalogConnection,
  cost: ModelCost
): ProviderModel | null {
  const pool = entry.models.filter(
    (model) => cost === "any" || tierOf(entry, model) === cost
  );
  if (!pool.length) return null;
  const suggested = Array.isArray(entry.config?.suggested_models)
    ? (entry.config.suggested_models as unknown[]).map(String)
    : [];
  for (const name of suggested) {
    const match = pool.find(
      (model) =>
        model.id === name ||
        model.id.toLowerCase() === name.toLowerCase() ||
        model.name.toLowerCase() === name.toLowerCase()
    );
    if (match) return match;
  }
  const toolCapable = pool.filter((model) => model.supports_tools);
  const usable = toolCapable.length ? toolCapable : pool;
  if (entry.is_local) {
    return [...usable].sort(
      (a, b) =>
        Number(a.details?.size || Number.MAX_SAFE_INTEGER) -
        Number(b.details?.size || Number.MAX_SAFE_INTEGER)
    )[0];
  }
  return usable[0];
}

export function ModelPicker({
  catalog,
  selectedConnectionId,
  currentModel,
  cost,
  title = "Choose a model",
  onClose,
  onSelect,
}: Props) {
  const entries = useMemo(
    () =>
      (catalog?.connections || []).filter(
        (entry) => entry.models.length > 0 || entry.id === selectedConnectionId
      ),
    [catalog, selectedConnectionId]
  );

  const initialEntry =
    entries.find((entry) => entry.id === selectedConnectionId) ||
    entries.find((entry) =>
      entry.models.some((model) => model.id === currentModel)
    ) ||
    entries[0];

  const [activeId, setActiveId] = useState(initialEntry?.id || "");
  const [mode, setMode] = useState<"auto" | "specific">(
    currentModel ? "specific" : "auto"
  );
  const [specific, setSpecific] = useState(
    initialEntry?.models.some((model) => model.id === currentModel)
      ? currentModel
      : ""
  );
  const [chosenCost, setChosenCost] = useState<ModelCost>(cost);
  const [search, setSearch] = useState("");
  const searchRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!entries.some((entry) => entry.id === activeId)) {
      setActiveId(entries[0]?.id || "");
    }
  }, [entries, activeId]);

  useEffect(() => {
    if (mode === "specific") searchRef.current?.focus();
  }, [mode]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const active =
    entries.find((entry) => entry.id === activeId) || entries[0] || null;

  const counts = useMemo(() => {
    if (!active) return { free: 0, paid: 0, any: 0 };
    let free = 0;
    for (const model of active.models) {
      if (tierOf(active, model) === "free") free += 1;
    }
    return {
      free,
      paid: active.models.length - free,
      any: active.models.length,
    };
  }, [active]);

  const list = useMemo(() => {
    if (!active) return [];
    const needle = search.trim().toLowerCase();
    return active.models.filter((model) => {
      if (chosenCost !== "any" && tierOf(active, model) !== chosenCost) {
        return false;
      }
      if (!needle) return true;
      return (
        model.id.toLowerCase().includes(needle) ||
        model.name.toLowerCase().includes(needle)
      );
    });
  }, [active, chosenCost, search]);

  const preview = active ? autoPick(active, chosenCost) : null;
  const canUse =
    Boolean(active) &&
    (mode === "auto" ? Boolean(preview) : Boolean(specific));

  const chooseConnection = (entry: CatalogConnection) => {
    setActiveId(entry.id);
    setSpecific(
      entry.models.some((model) => model.id === currentModel)
        ? currentModel
        : ""
    );
    setSearch("");
  };

  const apply = () => {
    if (!active || !canUse) return;
    onSelect(
      active.id,
      mode === "auto" ? "" : specific,
      chosenCost
    );
    onClose();
  };

  return (
    <div className="modal-overlay" role="presentation" onMouseDown={onClose}>
      <div
        className="modal model-picker"
        role="dialog"
        aria-modal="true"
        aria-labelledby="model-picker-title"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="modal-head">
          <div>
            <h3 id="model-picker-title">{title}</h3>
            <p>Pick a connection first. Then let ACE choose or pick a model.</p>
          </div>
          <button className="icon-button" onClick={onClose} aria-label="Close">
            ×
          </button>
        </div>

        {entries.length === 0 ? (
          <div className="empty-inline">
            No connections have models yet. Check the key or URL in Settings.
          </div>
        ) : (
          <>
            <div className="picker-connections" role="listbox" aria-label="Connections">
              {entries.map((entry) => (
                <button
                  key={entry.id}
                  type="button"
                  role="option"
                  aria-selected={entry.id === active?.id}
                  className={`picker-connection ${
                    entry.id === active?.id ? "selected" : ""
                  }`}
                  onClick={() => chooseConnection(entry)}
                >
                  <span className={`status-dot ${entry.status === "ok" ? "online" : "offline"}`} />
                  <span className="picker-connection-main">
                    <strong>{entry.label}</strong>
                    <span>
                      {entry.is_local
                        ? "Local"
                        : entry.free_tier
                        ? "Free tier"
                        : "Cloud"}
                      {` · ${entry.models.length} model${
                        entry.models.length === 1 ? "" : "s"
                      }`}
                    </span>
                  </span>
                  {entry.id === active?.id && <span className="picker-check">✓</span>}
                </button>
              ))}
            </div>

            <div className="picker-body">
              <div className="picker-row">
                <span className="picker-label">Model choice</span>
                <div className="segmented" role="group" aria-label="Model choice">
                  <button
                    type="button"
                    className={mode === "auto" ? "selected" : ""}
                    aria-pressed={mode === "auto"}
                    onClick={() => setMode("auto")}
                  >
                    Auto
                  </button>
                  <button
                    type="button"
                    className={mode === "specific" ? "selected" : ""}
                    aria-pressed={mode === "specific"}
                    onClick={() => setMode("specific")}
                  >
                    Specific model
                  </button>
                </div>
              </div>

              <div className="picker-row">
                <span className="picker-label">Cost</span>
                <div className="segmented" role="group" aria-label="Cost">
                  {COST_OPTIONS.map((option) => (
                    <button
                      key={option.id}
                      type="button"
                      className={chosenCost === option.id ? "selected" : ""}
                      aria-pressed={chosenCost === option.id}
                      disabled={counts[option.id] === 0 && option.id !== "any"}
                      onClick={() => setChosenCost(option.id)}
                    >
                      {option.label}
                      <span className="segment-count">{counts[option.id]}</span>
                    </button>
                  ))}
                </div>
              </div>

              {mode === "auto" ? (
                <div className="picker-auto">
                  {preview ? (
                    <>
                      <span className="picker-auto-label">ACE will use</span>
                      <strong>{preview.name || preview.id}</strong>
                      <span className="picker-auto-meta">
                        {tierOf(active!, preview) === "free" ? "Free" : "Paid"}
                        {preview.supports_tools ? " · tools" : ""}
                        {formatContext(preview.context_window)
                          ? ` · ${formatContext(preview.context_window)}`
                          : ""}
                      </span>
                      <p>
                        Auto picks a suitable model for you. Change this anytime
                        from the header.
                      </p>
                    </>
                  ) : (
                    <p>
                      No {chosenCost === "any" ? "" : `${chosenCost} `}models are
                      available on this connection.
                    </p>
                  )}
                </div>
              ) : (
                <div className="picker-models">
                  <input
                    ref={searchRef}
                    className="text-input picker-search"
                    placeholder="Search models…"
                    value={search}
                    onChange={(event) => setSearch(event.target.value)}
                    spellCheck={false}
                  />
                  <div className="model-list" role="listbox" aria-label="Models">
                    {list.length === 0 && (
                      <div className="empty-inline">No models match.</div>
                    )}
                    {list.map((model) => (
                      <button
                        key={model.id}
                        type="button"
                        role="option"
                        aria-selected={model.id === specific}
                        className={`model-row ${
                          model.id === specific ? "selected" : ""
                        }`}
                        onClick={() => setSpecific(model.id)}
                      >
                        <span className="model-row-main">
                          <strong>{model.name || model.id}</strong>
                          {model.name && model.name !== model.id && (
                            <span className="model-id mono">{model.id}</span>
                          )}
                        </span>
                        <span className="model-badges">
                          <span
                            className={`badge ${
                              tierOf(active!, model) === "free"
                                ? "badge-ok"
                                : "badge-muted"
                            }`}
                          >
                            {tierOf(active!, model) === "free" ? "Free" : "Paid"}
                          </span>
                          {model.supports_tools && (
                            <span className="badge badge-muted">Tools</span>
                          )}
                          {formatContext(model.context_window) && (
                            <span className="model-context">
                              {formatContext(model.context_window)}
                            </span>
                          )}
                        </span>
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>

            <div className="modal-actions">
              <span className="picker-note">
                Only this connection's models are shown.
              </span>
              <span className="spacer" />
              <button className="btn btn-ghost" onClick={onClose}>
                Cancel
              </button>
              <button
                className="btn btn-primary"
                onClick={apply}
                disabled={!canUse}
              >
                {mode === "auto" ? "Use Auto" : "Use model"}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

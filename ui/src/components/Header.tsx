import type { Status, View } from "../types";

const titles: Record<View, string> = {
  chat: "Chat",
  activity: "Activity",
  settings: "Settings",
};

type Props = {
  view: View;
  status: Status | null;
  currentModel: string;
  backendDown: boolean;
  startingOllama: boolean;
  onModelChange: (name: string) => void;
  onStartOllama: () => void;
};

export function Header({
  view,
  status,
  currentModel,
  backendDown,
  startingOllama,
  onModelChange,
  onStartOllama,
}: Props) {
  const online = !!status?.ollama.online;
  const models = status?.ollama.models ?? [];

  return (
    <header className="topbar">
      <div className="topbar-title">{titles[view]}</div>
      <div className="topbar-right">
        {backendDown && <span className="chip chip-danger">Backend offline</span>}
        <span className={`status-dot ${online ? "online" : "offline"}`} />
        <span className="status-label">
          {online
            ? `Ollama${status?.ollama.version ? ` ${status.ollama.version}` : ""}`
            : "Ollama offline"}
        </span>
        {!online && (
          <button
            className="btn btn-ghost"
            onClick={onStartOllama}
            disabled={startingOllama}
          >
            {startingOllama ? "Starting…" : "Start Ollama"}
          </button>
        )}
        <select
          className="model-select"
          value={currentModel}
          onChange={(event) => void onModelChange(event.target.value)}
          disabled={!online || models.length === 0}
          title="Default model"
        >
          {models.length === 0 && <option value="">No models</option>}
          {models.map((model) => (
            <option key={model.name} value={model.name}>
              {model.name}
            </option>
          ))}
        </select>
      </div>
    </header>
  );
}

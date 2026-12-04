import type {
  AuditEntry,
  Catalog,
  ChatMessage,
  Connection,
  OllamaStatus,
  PluginsResponse,
  Preset,
  Session,
  Settings,
  StartOllamaResult,
  Status,
  UsageRecord,
  UsageTotals,
} from "./types";

export type AceConfig = {
  port: number;
  token: string;
  backendReady: boolean;
  version: string;
};

let config: AceConfig | null = null;

export async function initApi(): Promise<AceConfig> {
  if (config) return config;
  if (window.ace?.getConfig) {
    config = await window.ace.getConfig();
  } else {
    config = { port: 8765, token: "", backendReady: true, version: "0.2.0" };
  }
  return config;
}

export function getConfig(): AceConfig {
  if (!config) throw new Error("API not initialized");
  return config;
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const current = getConfig();
  const response = await fetch(`http://127.0.0.1:${current.port}${path}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      "x-ace-token": current.token,
      ...(options.headers || {}),
    },
  });
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const body = await response.json();
      detail = body.detail || body.error || detail;
    } catch {
      /* keep status text */
    }
    throw new Error(`${response.status}: ${detail}`);
  }
  return (await response.json()) as T;
}

export const api = {
  status: () => request<Status>("/api/status"),
  sessions: () => request<Session[]>("/api/sessions"),
  createSession: (title = "New chat") =>
    request<Session>("/api/sessions", {
      method: "POST",
      body: JSON.stringify({ title }),
    }),
  deleteSession: (id: string) =>
    request<{ ok: boolean }>(`/api/sessions/${id}`, { method: "DELETE" }),
  messages: (id: string) =>
    request<ChatMessage[]>(`/api/sessions/${id}/messages`),
  settings: () => request<Settings>("/api/settings"),
  patchSettings: (patch: Partial<Settings>) =>
    request<Settings>("/api/settings", {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  models: () => request<OllamaStatus>("/api/models"),
  modelsAll: (refresh = false) =>
    request<Catalog>(`/api/models/all?refresh=${refresh ? "true" : "false"}`),
  presets: () => request<{ presets: Preset[] }>("/api/presets"),
  connections: () => request<{ connections: Connection[] }>("/api/connections"),
  createConnection: (payload: Record<string, unknown>) =>
    request<Connection>("/api/connections", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateConnection: (id: string, payload: Record<string, unknown>) =>
    request<Connection>(`/api/connections/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  deleteConnection: (id: string) =>
    request<{ ok: boolean }>(`/api/connections/${id}`, { method: "DELETE" }),
  testConnection: (id: string) =>
    request<Record<string, unknown>>(`/api/connections/${id}/test`, {
      method: "POST",
    }),
  connectionModels: (id: string, refresh = false) =>
    request<{
      connection: Connection;
      models: import("./types").ProviderModel[];
    }>(`/api/connections/${id}/models?refresh=${refresh ? "true" : "false"}`),
  plugins: () => request<PluginsResponse>("/api/plugins"),
  installPlugin: (data: string) =>
    request<{
      ok: boolean;
      plugin: import("./types").PluginInfo;
      trust_warning: string;
      note?: string;
    }>("/api/plugins/install", {
      method: "POST",
      body: JSON.stringify({ data }),
    }),
  enablePlugin: (id: string) =>
    request<import("./types").PluginInfo>(`/api/plugins/${id}/enable`, {
      method: "POST",
    }),
  disablePlugin: (id: string) =>
    request<import("./types").PluginInfo>(`/api/plugins/${id}/disable`, {
      method: "POST",
    }),
  removePlugin: (id: string) =>
    request<{ ok: boolean }>(`/api/plugins/${id}`, { method: "DELETE" }),
  usage: (limit = 200) =>
    request<{ usage: UsageRecord[] }>(`/api/usage?limit=${limit}`),
  sessionUsage: (id: string) =>
    request<UsageTotals>(`/api/usage/session/${id}`),
  startOllama: () =>
    request<StartOllamaResult>("/api/ollama/start", { method: "POST" }),
  uploadImage: (filename: string, dataUrl: string) =>
    request<{ ok: boolean; attachment: import("./types").ImageAttachment }>(
      "/api/attachments/image",
      {
        method: "POST",
        body: JSON.stringify({ filename, data_url: dataUrl }),
      }
    ),
  attachmentUrl: (path: string) => {
    const current = getConfig();
    return `http://127.0.0.1:${current.port}/api/attachments/file?path=${encodeURIComponent(path)}&token=${encodeURIComponent(current.token)}`;
  },
  audit: (limit = 200) =>
    request<AuditEntry[]>(`/api/audit?limit=${limit}`),
  resolveApproval: (id: string, decision: "approve" | "deny") =>
    request<{ ok: boolean }>(`/api/approvals/${id}`, {
      method: "POST",
      body: JSON.stringify({ decision }),
    }),
  stop: (sessionId: string) =>
    request<{ ok: boolean }>("/api/chat/stop", {
      method: "POST",
      body: JSON.stringify({ session_id: sessionId }),
    }).catch(() => ({ ok: false })),
};

export function wsUrl(): string {
  const current = getConfig();
  return `ws://127.0.0.1:${current.port}/ws?token=${encodeURIComponent(current.token)}`;
}

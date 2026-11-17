import type {
  AuditEntry,
  ChatMessage,
  OllamaStatus,
  Session,
  Settings,
  StartOllamaResult,
  Status,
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
    config = { port: 8765, token: "", backendReady: true, version: "0.1.0" };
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
  startOllama: () =>
    request<StartOllamaResult>("/api/ollama/start", { method: "POST" }),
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

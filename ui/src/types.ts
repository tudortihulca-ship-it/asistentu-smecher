export type View = "chat" | "activity" | "settings";

export type Settings = {
  safety_mode: string;
  allowed_folders: string[];
  default_model: string;
  max_steps: number;
  temperature: number;
};

export type OllamaModel = {
  name: string;
  size?: number;
  modified_at?: string;
  family?: string;
  parameter_size?: string;
  quantization?: string;
};

export type OllamaStatus = {
  online: boolean;
  models: OllamaModel[];
  version?: string | null;
  error?: string;
};

export type Status = {
  version: string;
  ollama: OllamaStatus;
  settings: Settings;
  paths: { workspace: string; data: string };
  pending_approvals: number;
};

export type Session = {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
};

export type ChatMessage = {
  id: string;
  session_id: string;
  role: "user" | "assistant" | "system";
  content: string;
  created_at: string;
  meta?: unknown;
};

export type ToolActivity = {
  id: string;
  name: string;
  args: Record<string, unknown>;
  status: "running" | "done" | "denied";
  decision?: string;
  result?: Record<string, unknown>;
  duration_ms?: number;
};

export type Approval = {
  id: string;
  session_id: string;
  tool: string;
  tier: string;
  reason: string;
  args: Record<string, unknown>;
};

export type AuditEntry = {
  id: number;
  ts: string;
  session_id?: string;
  tool: string;
  args: string;
  decision: string;
  result: string | null;
  error: string | null;
  duration_ms: number;
};

export type AceEvent =
  | { type: "assistant_start"; session_id: string; model: string }
  | { type: "token"; session_id: string; text: string }
  | {
      type: "tool_call";
      session_id: string;
      id: string;
      name: string;
      args: Record<string, unknown>;
    }
  | {
      type: "tool_result";
      session_id: string;
      id: string;
      name: string;
      decision: string;
      result: Record<string, unknown>;
      duration_ms: number;
    }
  | { type: "approval"; approval: Approval }
  | {
      type: "done";
      session_id: string;
      message: string;
      model: string;
      steps: number;
    }
  | { type: "stopped"; session_id: string; message: string }
  | { type: "error"; session_id?: string; error: string };

export type StartOllamaResult = {
  ok: boolean;
  error?: string;
  already_running?: boolean;
  status?: OllamaStatus;
};

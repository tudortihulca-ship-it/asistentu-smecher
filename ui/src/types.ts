export type View = "chat" | "activity" | "settings";

export type ModelCost = "free" | "paid" | "any";

export type ImageInputMode = "auto" | "extract" | "direct";

export type Settings = {
  safety_mode: string;
  allowed_folders: string[];
  default_connection_id: string;
  default_model: string;
  default_model_cost: ModelCost;
  max_steps: number;
  temperature: number;
  onboarding_complete: boolean;
  image_input_mode: ImageInputMode;
  image_extract_ocr: boolean;
  image_direct_max_images: number;
  image_extract_max_chars: number;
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

export type Pricing = {
  input: number;
  output: number;
};

export type ProviderModel = {
  id: string;
  name: string;
  connection_id: string;
  connection_label: string;
  provider: string;
  context_window?: number | null;
  supports_tools: boolean;
  supports_vision: boolean;
  free: boolean;
  pricing?: Pricing | null;
  details?: Record<string, unknown>;
};

export type Connection = {
  id: string;
  kind: string;
  label: string;
  base_url: string;
  default_model: string;
  config: Record<string, unknown>;
  enabled: boolean;
  has_key: boolean;
  requires_key: boolean;
  free_tier: boolean;
  is_local: boolean;
  preset_id?: string | null;
  provider_available: boolean;
  docs_url?: string | null;
  key_url?: string | null;
  description?: string | null;
};

export type CatalogConnection = Connection & {
  status: "ok" | "error";
  error?: string | null;
  error_code?: string;
  models: ProviderModel[];
};

export type Catalog = {
  connections: CatalogConnection[];
  default_connection_id: string;
  default_model: string;
};

export type ConnectionConfig = Record<string, unknown> & {
  chain?: Array<{ connection_id: string; model: string; label?: string }>;
  auto_continue?: boolean;
};

export type Preset = {
  id: string;
  label: string;
  kind: string;
  description?: string;
  base_url?: string;
  key_url?: string;
  docs_url?: string;
  free_tier?: boolean;
  requires_key?: boolean;
  suggested_models?: string[];
  headers?: Record<string, string>;
  plugin_id?: string;
  plugin_name?: string;
};

export type PluginInfo = {
  id: string;
  name: string;
  version: string;
  description?: string;
  author?: string;
  api_version?: number | null;
  provider_kind?: string | null;
  permissions: string[];
  presets: Preset[];
  enabled: boolean;
  loaded: boolean;
  error?: string | null;
  installed_at?: string | null;
  path?: string;
  valid?: boolean;
};

export type PluginsResponse = {
  plugins: PluginInfo[];
  trust_warning: string;
  plugin_dir?: string;
};

export type Status = {
  version: string;
  ollama: OllamaStatus;
  settings: Settings;
  paths: { workspace: string; data: string };
  pending_approvals: number;
  connections: Connection[];
};

export type Session = {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
};

export type ImageAttachment = {
  id?: string;
  name: string;
  path: string;
  mime?: string;
  size?: number;
  width?: number;
  height?: number;
  previewUrl?: string;
  status?: "uploading" | "ready" | "error";
  error?: string;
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

export type UsageTotals = {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  estimated_cost: number;
};

export type UsageRecord = {
  id: number;
  ts: string;
  session_id?: string | null;
  connection_id?: string | null;
  connection_label?: string | null;
  provider?: string | null;
  model?: string | null;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  estimated_cost?: number | null;
  duration_ms: number;
  status: string;
  error?: string | null;
};

export type FallbackSwitch = {
  type: "fallback_switch";
  session_id: string;
  from?: string;
  to?: string;
  from_connection_id?: string;
  to_connection_id?: string;
  to_model?: string;
  reason?: string;
  mid_answer?: boolean;
  code?: string;
};

export type AceEvent =
  | {
      type: "assistant_start";
      session_id: string;
      model: string;
      connection_id?: string;
      connection_label?: string;
      provider?: string;
    }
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
  | FallbackSwitch
  | {
      type: "usage";
      session_id: string;
      connection_id?: string;
      model?: string;
      usage: {
        prompt_tokens: number;
        completion_tokens: number;
        total_tokens: number;
        estimated?: boolean;
      };
      cost?: number | null;
      session_usage?: UsageTotals;
    }
  | {
      type: "done";
      session_id: string;
      message: string;
      model: string;
      steps: number;
      connection_id?: string;
      connection_label?: string;
      provider?: string;
      usage?: UsageTotals;
      cost?: number | null;
    }
  | { type: "stopped"; session_id: string; message: string }
  | {
      type: "error";
      session_id?: string;
      error: string;
      code?: string;
      partial?: string;
    };

export type StartOllamaResult = {
  ok: boolean;
  error?: string;
  already_running?: boolean;
  status?: OllamaStatus;
};

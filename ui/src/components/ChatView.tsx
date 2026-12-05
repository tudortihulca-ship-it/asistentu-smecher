import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import type { ChatMessage, ImageAttachment, ToolActivity } from "../types";
import { Markdown } from "./Markdown";

type Props = {
  messages: ChatMessage[];
  streaming: string;
  tools: ToolActivity[];
  sending: boolean;
  error: string;
  hasModel: boolean;
  localSelected: boolean;
  ollamaOnline: boolean;
  modelCount: number;
  workspace: string;
  startingOllama: boolean;
  fallbackNotice: string;
  /** Whether the selected model accepts images. Used to gate the Direct option. */
  modelSupportsVision: boolean;
  /** Saved default from Settings, used as the initial per-message choice. */
  defaultImageMode: string;
  onStartOllama: () => void;
  onOpenSettings: () => void;
  onSend: (text: string, attachments: ImageAttachment[], imageMode: string) => void;
  onStop: () => void;
  onDismissError: () => void;
};

const suggestions = [
  "What's in my Downloads folder?",
  "Create a file in the workspace called ideas.md with three project ideas.",
  "Run a quick system check and summarize my PC.",
];

function formatTime(value: string): string {
  try {
    return new Date(value).toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return "";
  }
}

function pretty(value: unknown): string {
  try {
    const text = JSON.stringify(value, null, 2);
    return text.length > 1800 ? `${text.slice(0, 1800)}\n... truncated` : text;
  } catch {
    return String(value);
  }
}

function readFileAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("Could not read file."));
    reader.onload = () => resolve(String(reader.result || ""));
    reader.readAsDataURL(file);
  });
}

const IMAGE_EXTENSIONS = /\.(png|jpe?g|webp|bmp|gif|heic|heif)$/i;

function isImageFile(file: File): boolean {
  if (file.type.startsWith("image/")) return true;
  // HEIC/HEIF often arrive with an empty or application/octet-stream type.
  return IMAGE_EXTENSIONS.test(file.name || "");
}

function AttachmentStrip({
  attachments,
  onRemove,
}: {
  attachments: ImageAttachment[];
  onRemove?: (path: string) => void;
}) {
  if (!attachments.length) return null;
  return (
    <div className="attachment-strip">
      {attachments.map((att) => (
        <div className={`attachment-chip ${att.status || "ready"}`} key={att.path || att.name}>
          {att.previewUrl ? (
            <img src={att.previewUrl} alt={att.name} className="attachment-thumb" />
          ) : (
            <div className="attachment-thumb attachment-thumb-empty">IMG</div>
          )}
          <div className="attachment-meta">
            <span className="attachment-name" title={att.name}>{att.name}</span>
            <span className="attachment-status">
              {att.status === "uploading"
                ? "uploading..."
                : att.status === "error"
                ? att.error || "error"
                : att.width && att.height
                ? `${att.width}x${att.height}`
                : "ready"}
            </span>
          </div>
          {onRemove && att.path && (
            <button
              type="button"
              className="attachment-remove"
              onClick={() => onRemove(att.path)}
              aria-label={`Remove ${att.name}`}
              title="Remove"
            >
              ×
            </button>
          )}
        </div>
      ))}
    </div>
  );
}

function ToolList({ tools }: { tools: ToolActivity[] }) {
  if (!tools.length) return null;
  return (
    <div className="tool-list">
      {tools.map((tool) => (
        <details
          key={tool.id}
          className={`tool-card tool-${tool.status}`}
          open={tool.status === "running"}
        >
          <summary>
            <span className="tool-dot" />
            <span className="tool-name">{tool.name}</span>
            <span className="tool-status">
              {tool.status === "running"
                ? "running..."
                : tool.status === "denied"
                ? "denied"
                : `${tool.duration_ms ?? 0} ms`}
            </span>
          </summary>
          <div className="tool-body">
            <div className="tool-label">Arguments</div>
            <pre>{pretty(tool.args)}</pre>
            {tool.result && (
              <>
                <div className="tool-label">Result</div>
                <pre>{pretty(tool.result)}</pre>
              </>
            )}
          </div>
        </details>
      ))}
    </div>
  );
}

function Waiting({ busy }: { busy: boolean }) {
  const [elapsed, setElapsed] = useState(0);
  useEffect(() => {
    const started = Date.now();
    setElapsed(0);
    const timer = setInterval(
      () => setElapsed((Date.now() - started) / 1000),
      200
    );
    return () => clearInterval(timer);
  }, [busy]);

  const seconds = Math.floor(elapsed);
  return (
    <div className="thinking" role="status" aria-live="polite">
      <span />
      <span />
      <span />
      <span className="thinking-time">
        {busy ? "running tool" : "waiting for model"}
        {seconds > 0 ? ` · ${seconds}s` : ""}
      </span>
    </div>
  );
}

function MessageBubble({ message }: { message: ChatMessage }) {
  const isUser = message.role === "user";
  const meta =
    message.meta && typeof message.meta === "object"
      ? (message.meta as Record<string, unknown>)
      : {};
  const interrupted = Boolean(meta.interrupted);
  const attachments = Array.isArray(meta.attachments)
    ? (meta.attachments as ImageAttachment[])
    : [];
  const attachmentViews = attachments.map((att) => ({
    ...att,
    previewUrl: att.path ? api.attachmentUrl(att.path) : undefined,
  }));
  const imageMode =
    typeof meta.image_mode === "string" ? (meta.image_mode as string) : "";
  const effectiveMode =
    typeof meta.image_effective_mode === "string"
      ? (meta.image_effective_mode as string)
      : "";

  return (
    <div className={`msg ${isUser ? "user" : "assistant"}`}>
      {!isUser && <div className="avatar">A</div>}
      <div className="bubble">
        {isUser ? (
          <>
            {attachmentViews.length > 0 && (
              <div className="msg-attachments">
                <AttachmentStrip attachments={attachmentViews} />
              </div>
            )}
            {message.content && <div className="user-text">{message.content}</div>}
          </>
        ) : (
          <Markdown content={message.content} />
        )}
        <div className="msg-time">
          {formatTime(message.created_at)}
          {interrupted ? " · interrupted" : ""}
          {meta.error ? " · failed after partial answer" : ""}
          {isUser && attachments.length > 0 && (
            <span
              className={`image-mode-badge ${
                effectiveMode === "direct" ? "image-mode-direct" : "image-mode-extract"
              }`}
              title={
                meta.image_downgrade_reason
                  ? String(meta.image_downgrade_reason)
                  : effectiveMode === "direct"
                  ? "Image bytes were sent directly to the selected vision model for this request."
                  : "Image was read locally and extracted evidence was sent to the model."
              }
            >
              {effectiveMode === "direct"
                ? "sent direct"
                : meta.image_downgraded
                ? "read locally — model can't see images"
                : imageMode === "direct"
                ? "extract fallback"
                : "extracted"}
            </span>
          )}
        </div>
      </div>
    </div>
  );
}

function EmptyState({
  onPick,
  hasModel,
  localSelected,
  ollamaOnline,
  modelCount,
  startingOllama,
  onStartOllama,
  onOpenSettings,
  workspace,
}: {
  onPick: (text: string) => void;
  hasModel: boolean;
  localSelected: boolean;
  ollamaOnline: boolean;
  modelCount: number;
  startingOllama: boolean;
  onStartOllama: () => void;
  onOpenSettings: () => void;
  workspace: string;
}) {
  return (
    <div className="empty">
      <div className="empty-logo">A</div>
      <h1>What should we do?</h1>
      <p className="empty-sub">
        ACE can inspect your PC, read and write files, run commands, and read images - with
        your approval for anything risky. Every action is logged.
      </p>

      {!hasModel && (
        <div className="empty-warning empty-warning-neutral">
          No model is connected yet. Use a local Ollama model or add your own
          cloud provider - both are equal choices.
          <button className="btn btn-primary btn-small" onClick={onOpenSettings}>
            Open Settings
          </button>
        </div>
      )}
      {hasModel && localSelected && !ollamaOnline && (
        <div className="empty-warning">
          The selected Ollama model is offline.
          <button
            className="btn btn-primary btn-small"
            onClick={onStartOllama}
            disabled={startingOllama}
          >
            {startingOllama ? "Starting..." : "Start Ollama"}
          </button>
        </div>
      )}
      {hasModel && localSelected && ollamaOnline && modelCount === 0 && (
        <div className="empty-warning">
          No Ollama models installed. Run{" "}
          <code>ollama pull qwen2.5:1.5b</code> (light) or a larger model, then
          refresh.
        </div>
      )}

      <div className="suggestions">
        {suggestions.map((suggestion) => (
          <button key={suggestion} onClick={() => onPick(suggestion)}>
            {suggestion}
          </button>
        ))}
      </div>
      <div className="empty-path">Workspace: {workspace || "—"}</div>
    </div>
  );
}

export function ChatView({
  messages,
  streaming,
  tools,
  sending,
  error,
  hasModel,
  localSelected,
  ollamaOnline,
  modelCount,
  workspace,
  startingOllama,
  fallbackNotice,
  modelSupportsVision,
  defaultImageMode,
  onStartOllama,
  onOpenSettings,
  onSend,
  onStop,
  onDismissError,
}: Props) {
  const [input, setInput] = useState("");
  const [attachments, setAttachments] = useState<ImageAttachment[]>([]);
  const [uploadError, setUploadError] = useState("");
  // Per-message image mode. Starts from the saved setting and never writes back
  // to it; the choice applies to this one send only.
  const [imageMode, setImageMode] = useState(defaultImageMode);
  // Re-sync when the saved default changes (e.g. edited in Settings).
  useEffect(() => {
    setImageMode(defaultImageMode);
  }, [defaultImageMode]);
  // If the model changes to one that cannot see, an explicit "direct" choice is
  // no longer valid for this message.
  const directBlocked = imageMode === "direct" && !modelSupportsVision;
  const scrollRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const node = scrollRef.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [messages, streaming, tools, sending, fallbackNotice]);

  useEffect(() => {
    const node = textareaRef.current;
    if (!node) return;
    node.style.height = "auto";
    node.style.height = `${Math.min(node.scrollHeight, 180)}px`;
  }, [input]);

  const addFiles = async (files: FileList | File[]) => {
    const selected = Array.from(files).filter(isImageFile);
    if (!selected.length) {
      setUploadError("That file is not an image. Use PNG, JPEG, WebP, BMP, GIF or HEIC.");
      return;
    }
    setUploadError("");
    for (const file of selected) {
      const tempPath = `pending:${Date.now()}:${Math.random().toString(16).slice(2)}`;
      const previewUrl = URL.createObjectURL(file);
      setAttachments((prev) => [
        ...prev,
        { name: file.name, path: tempPath, mime: file.type, size: file.size, previewUrl, status: "uploading" },
      ]);
      try {
        const dataUrl = await readFileAsDataUrl(file);
        const result = await api.uploadImage(file.name, dataUrl);
        const saved = result.attachment;
        setAttachments((prev) =>
          prev.map((att) =>
            att.path === tempPath
              ? { ...saved, previewUrl, status: "ready" }
              : att
          )
        );
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        setAttachments((prev) =>
          prev.map((att) =>
            att.path === tempPath ? { ...att, status: "error", error: msg } : att
          )
        );
        setUploadError(msg);
      }
    }
  };

  const removeAttachment = (path: string) => {
    setAttachments((prev) => prev.filter((att) => att.path !== path));
  };

  const submit = () => {
    const text = input.trim();
    const ready = attachments.filter((a) => a.status === "ready" && !a.path.startsWith("pending:"));
    const uploading = attachments.some((a) => a.status === "uploading");
    if ((!text && ready.length === 0) || sending || !hasModel || uploading) return;
    // Explicit "send to the model" against a model that cannot see: warn and
    // stop. Never quietly downgrade a deliberate choice.
    if (ready.length > 0 && directBlocked) {
      setUploadError(
        "This model can't read images. Switch to a vision-capable model, or choose Local to read the image on your PC instead."
      );
      return;
    }
    onSend(text, ready, ready.length > 0 ? imageMode : "");
    setInput("");
    setAttachments([]);
    setUploadError("");
  };

  const onPaste = (event: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const items = Array.from(event.clipboardData?.items || []);
    const files = items
      .filter((item) => item.type.startsWith("image/"))
      .map((item) => item.getAsFile())
      .filter((f): f is File => Boolean(f));
    if (files.length) {
      event.preventDefault();
      void addFiles(files);
    }
  };
  const [dragging, setDragging] = useState(false);

  const onDragOver = (event: React.DragEvent<HTMLDivElement>) => {
    if (!event.dataTransfer?.types?.includes("Files")) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
    if (!dragging) setDragging(true);
  };

  const onDragLeave = (event: React.DragEvent<HTMLDivElement>) => {
    // Ignore leaves into child nodes; only clear when actually exiting.
    if (event.currentTarget.contains(event.relatedTarget as Node | null)) return;
    setDragging(false);
  };

  const onDrop = (event: React.DragEvent<HTMLDivElement>) => {
    const files = event.dataTransfer?.files;
    if (!files || files.length === 0) return;
    event.preventDefault();
    setDragging(false);
    void addFiles(files);
  };

  const live = sending || streaming || tools.length > 0;
  const canSend =
    hasModel &&
    !sending &&
    !attachments.some((a) => a.status === "uploading") &&
    (input.trim().length > 0 || attachments.some((a) => a.status === "ready"));

  return (
    <div
      className={`chat${dragging ? " chat-dragging" : ""}`}
      onDragOver={onDragOver}
      onDragLeave={onDragLeave}
      onDrop={onDrop}
    >
      {dragging && (
        <div className="drop-overlay" aria-hidden="true">
          <div className="drop-overlay-inner">Drop images to attach</div>
        </div>
      )}
      <div className="chat-scroll" ref={scrollRef}>
        {error && (
          <div className="error-banner">
            <span>{error}</span>
            <button onClick={onDismissError} title="Dismiss">
              ×
            </button>
          </div>
        )}

        {fallbackNotice && (
          <div className="fallback-banner" role="status">
            <span className="fallback-mark">⇄</span>
            <span>{fallbackNotice}</span>
          </div>
        )}

        {messages.length === 0 && !live ? (
          <EmptyState
            onPick={(text) => {
              setInput(text);
              textareaRef.current?.focus();
            }}
            hasModel={hasModel}
            localSelected={localSelected}
            ollamaOnline={ollamaOnline}
            modelCount={modelCount}
            startingOllama={startingOllama}
            onStartOllama={onStartOllama}
            onOpenSettings={onOpenSettings}
            workspace={workspace}
          />
        ) : (
          <div className="messages">
            {messages.map((message) => (
              <MessageBubble key={message.id} message={message} />
            ))}

            {live && (
              <div className="msg assistant">
                <div className="avatar">A</div>
                <div className="bubble">
                  <ToolList tools={tools} />
                  {streaming ? (
                    <Markdown content={streaming} />
                  ) : (
                    <Waiting busy={tools.some((t) => t.status === "running")} />
                  )}
                </div>
              </div>
            )}
          </div>
        )}
      </div>

      <div className="composer-wrap">
        {attachments.length > 0 && (
          <div className="composer-attachments">
            <AttachmentStrip attachments={attachments} onRemove={removeAttachment} />
            <div className="image-mode-picker" role="group" aria-label="How to read this image">
              <span className="image-mode-label">Read image:</span>
              <button
                type="button"
                className={`image-mode-option ${imageMode === "extract" ? "active" : ""}`}
                onClick={() => setImageMode("extract")}
                title="Read the image on your PC. Nothing is uploaded."
              >
                Local
              </button>
              <button
                type="button"
                className={`image-mode-option ${imageMode === "direct" ? "active" : ""}`}
                onClick={() => setImageMode("direct")}
                disabled={!modelSupportsVision}
                title={
                  modelSupportsVision
                    ? "Send this image to the selected vision model."
                    : "This model can't read images. Pick a vision model, or use Local."
                }
              >
                Direct
              </button>
              <button
                type="button"
                className={`image-mode-option ${imageMode === "auto" ? "active" : ""}`}
                onClick={() => setImageMode("auto")}
                title="Use the best available path for this model."
              >
                Auto
              </button>
            </div>
          </div>
        )}
        {uploadError && <div className="composer-error">{uploadError}</div>}
        <div className="composer">
          <input
            ref={fileRef}
            type="file"
            accept="image/png,image/jpeg,image/webp,image/bmp,image/gif,image/heic,image/heif"
            multiple
            className="hidden-file-input"
            onChange={(e) => {
              if (e.target.files) void addFiles(e.target.files);
              e.target.value = "";
            }}
          />
          <button
            type="button"
            className="icon-button composer-attach"
            title="Attach image"
            aria-label="Attach image"
            onClick={() => fileRef.current?.click()}
            disabled={sending}
          >
            +
          </button>
          <textarea
            ref={textareaRef}
            value={input}
            onChange={(event) => setInput(event.target.value)}
            onPaste={onPaste}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                submit();
              }
            }}
            placeholder={
              hasModel
                ? "Ask ACE to do something, or attach an image..."
                : "Choose a model in the header first..."
            }
            rows={1}
            spellCheck={false}
          />
          {sending ? (
            <button className="btn btn-stop" onClick={onStop}>
              Stop
            </button>
          ) : (
            <button
              className="btn btn-primary"
              onClick={submit}
              disabled={!canSend}
            >
              Send
            </button>
          )}
        </div>
        <div className="composer-hint">
          Enter to send · Shift+Enter for a new line · Paste or attach images · approvals keep you in control
        </div>
      </div>
    </div>
  );
}

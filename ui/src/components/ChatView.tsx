import { useEffect, useRef, useState } from "react";
import type { ChatMessage, ToolActivity } from "../types";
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
  onStartOllama: () => void;
  onOpenSettings: () => void;
  onSend: (text: string) => void;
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
                ? "running…"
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

function MessageBubble({ message }: { message: ChatMessage }) {
  const isUser = message.role === "user";
  const meta =
    message.meta && typeof message.meta === "object"
      ? (message.meta as Record<string, unknown>)
      : {};
  const interrupted = Boolean(meta.interrupted);
  return (
    <div className={`msg ${isUser ? "user" : "assistant"}`}>
      {!isUser && <div className="avatar">A</div>}
      <div className="bubble">
        {isUser ? (
          <div className="user-text">{message.content}</div>
        ) : (
          <Markdown content={message.content} />
        )}
        <div className="msg-time">
          {formatTime(message.created_at)}
          {interrupted ? " · interrupted" : ""}
          {meta.error ? " · failed after partial answer" : ""}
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
        ACE can inspect your PC, read and write files, and run commands — with
        your approval for anything risky. Every action is logged.
      </p>

      {!hasModel && (
        <div className="empty-warning empty-warning-neutral">
          No model is connected yet. Use a local Ollama model or add your own
          cloud provider — both are equal choices.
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
            {startingOllama ? "Starting…" : "Start Ollama"}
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
  onStartOllama,
  onOpenSettings,
  onSend,
  onStop,
  onDismissError,
}: Props) {
  const [input, setInput] = useState("");
  const scrollRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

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

  const submit = () => {
    const text = input.trim();
    if (!text || sending || !hasModel) return;
    onSend(text);
    setInput("");
  };

  const live = sending || streaming || tools.length > 0;

  return (
    <div className="chat">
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
                    <div className="thinking">
                      <span />
                      <span />
                      <span />
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>
        )}
      </div>

      <div className="composer-wrap">
        <div className="composer">
          <textarea
            ref={textareaRef}
            value={input}
            onChange={(event) => setInput(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                submit();
              }
            }}
            placeholder={
              hasModel
                ? "Ask ACE to do something…"
                : "Choose a model in the header first…"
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
              disabled={!input.trim() || !hasModel}
            >
              Send
            </button>
          )}
        </div>
        <div className="composer-hint">
          Enter to send · Shift+Enter for a new line · approvals keep you in
          control
        </div>
      </div>
    </div>
  );
}

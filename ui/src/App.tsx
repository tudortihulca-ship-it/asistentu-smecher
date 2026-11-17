import { useCallback, useEffect, useRef, useState } from "react";
import { api, initApi, wsUrl } from "./api";
import type {
  AceEvent,
  Approval,
  AuditEntry,
  ChatMessage,
  Session,
  Settings,
  Status,
  ToolActivity,
  View,
} from "./types";
import { Sidebar } from "./components/Sidebar";
import { Header } from "./components/Header";
import { ChatView } from "./components/ChatView";
import { ActivityView } from "./components/ActivityView";
import { SettingsView } from "./components/SettingsView";
import { ApprovalBar } from "./components/ApprovalBar";

const uid = () =>
  globalThis.crypto?.randomUUID?.() ??
  `m-${Date.now()}-${Math.random().toString(16).slice(2)}`;

const deniedDecisions = ["deny", "denied", "timeout", "blocked"];

export default function App() {
  const [ready, setReady] = useState(false);
  const [status, setStatus] = useState<Status | null>(null);
  const [sessions, setSessions] = useState<Session[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [streaming, setStreaming] = useState("");
  const [liveTools, setLiveTools] = useState<ToolActivity[]>([]);
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [view, setView] = useState<View>("chat");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [auditEntries, setAuditEntries] = useState<AuditEntry[]>([]);
  const [auditLoading, setAuditLoading] = useState(false);
  const [backendDown, setBackendDown] = useState(false);
  const [startingOllama, setStartingOllama] = useState(false);

  const wsRef = useRef<WebSocket | null>(null);
  const reconnectRef = useRef<number | undefined>(undefined);
  const activeIdRef = useRef<string | null>(null);

  useEffect(() => {
    activeIdRef.current = activeId;
  }, [activeId]);

  const refreshSessions = useCallback(async () => {
    try {
      setSessions(await api.sessions());
    } catch (err) {
      setError(String(err));
    }
  }, []);

  const refreshAudit = useCallback(async () => {
    setAuditLoading(true);
    try {
      setAuditEntries(await api.audit(200));
    } catch (err) {
      setError(String(err));
    } finally {
      setAuditLoading(false);
    }
  }, []);

  const handleEvent = useCallback(
    (event: AceEvent) => {
      if (
        "session_id" in event &&
        event.session_id &&
        activeIdRef.current &&
        event.session_id !== activeIdRef.current
      ) {
        if (
          event.type === "done" ||
          event.type === "stopped" ||
          event.type === "error"
        ) {
          void refreshSessions();
          void refreshAudit();
        }
        return;
      }

      switch (event.type) {
        case "assistant_start":
          setStreaming("");
          setLiveTools([]);
          setSending(true);
          break;

        case "token":
          setStreaming((previous) => previous + event.text);
          break;

        case "tool_call":
          setLiveTools((previous) => [
            ...previous,
            {
              id: event.id,
              name: event.name,
              args: event.args,
              status: "running",
            },
          ]);
          break;

        case "tool_result":
          setLiveTools((previous) =>
            previous.map((tool) =>
              tool.id === event.id
                ? {
                    ...tool,
                    status: deniedDecisions.includes(event.decision)
                      ? "denied"
                      : "done",
                    decision: event.decision,
                    result: event.result,
                    duration_ms: event.duration_ms,
                  }
                : tool
            )
          );
          break;

        case "approval":
          setApprovals((previous) =>
            previous.some((item) => item.id === event.approval.id)
              ? previous
              : [...previous, event.approval]
          );
          break;

        case "done":
          setMessages((previous) => [
            ...previous,
            {
              id: uid(),
              session_id: event.session_id,
              role: "assistant",
              content: event.message,
              created_at: new Date().toISOString(),
            },
          ]);
          setStreaming("");
          setLiveTools([]);
          setSending(false);
          void refreshSessions();
          void refreshAudit();
          break;

        case "stopped":
          if (event.message?.trim()) {
            setMessages((previous) => [
              ...previous,
              {
                id: uid(),
                session_id: event.session_id,
                role: "assistant",
                content: event.message,
                created_at: new Date().toISOString(),
                meta: { interrupted: true },
              },
            ]);
          }
          setStreaming("");
          setLiveTools([]);
          setSending(false);
          void refreshSessions();
          void refreshAudit();
          break;

        case "error":
          setError(event.error);
          setStreaming("");
          setSending(false);
          void refreshAudit();
          break;
      }
    },
    [refreshAudit, refreshSessions]
  );

  useEffect(() => {
    let cancelled = false;

    const boot = async () => {
      try {
        await initApi();
        const [nextStatus, sessionList] = await Promise.all([
          api.status(),
          api.sessions(),
        ]);
        if (cancelled) return;

        setStatus(nextStatus);
        let list = sessionList;
        if (!list.length) {
          const created = await api.createSession();
          list = [created];
        }
        setSessions(list);
        setActiveId(list[0].id);
        setReady(true);
      } catch (err) {
        if (cancelled) return;
        setError(String(err));
        setBackendDown(true);
        setReady(true);
      }
    };

    void boot();
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!ready) return;
    let disposed = false;

    const connect = () => {
      if (disposed) return;
      try {
        const socket = new WebSocket(wsUrl());
        wsRef.current = socket;
        socket.onopen = () => setBackendDown(false);
        socket.onmessage = (message) => {
          try {
            handleEvent(JSON.parse(message.data) as AceEvent);
          } catch {
            /* ignore malformed frames */
          }
        };
        socket.onclose = () => {
          if (disposed) return;
          setBackendDown(true);
          reconnectRef.current = window.setTimeout(connect, 2000);
        };
        socket.onerror = () => setBackendDown(true);
      } catch {
        setBackendDown(true);
        reconnectRef.current = window.setTimeout(connect, 2000);
      }
    };

    connect();
    return () => {
      disposed = true;
      window.clearTimeout(reconnectRef.current);
      wsRef.current?.close();
      wsRef.current = null;
    };
  }, [ready, handleEvent]);

  useEffect(() => {
    if (!activeId) {
      setMessages([]);
      return;
    }
    let cancelled = false;
    setStreaming("");
    setLiveTools([]);
    api
      .messages(activeId)
      .then((list) => {
        if (!cancelled) setMessages(list);
      })
      .catch((err) => {
        if (!cancelled) setError(String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [activeId]);

  useEffect(() => {
    if (!ready || view === "settings") return;
    const timer = window.setInterval(async () => {
      try {
        const next = await api.status();
        setStatus(next);
        setBackendDown(false);
      } catch {
        setBackendDown(true);
      }
    }, 15000);
    return () => window.clearInterval(timer);
  }, [ready, view]);

  useEffect(() => {
    if (view === "activity") void refreshAudit();
  }, [view, refreshAudit]);

  const models = status?.ollama.models ?? [];
  const configuredModel = status?.settings.default_model ?? "";
  const smallestModel = [...models].sort(
    (a, b) => (a.size ?? Number.MAX_SAFE_INTEGER) - (b.size ?? Number.MAX_SAFE_INTEGER)
  )[0]?.name;
  const currentModel = models.some((model) => model.name === configuredModel)
    ? configuredModel
    : smallestModel ?? "";

  const saveSettings = async (patch: Partial<Settings>) => {
    const updated = await api.patchSettings(patch);
    setStatus((previous) =>
      previous ? { ...previous, settings: updated } : previous
    );
  };

  const changeModel = async (name: string) => {
    try {
      await saveSettings({ default_model: name });
    } catch (err) {
      setError(String(err));
    }
  };

  const startOllama = async () => {
    setStartingOllama(true);
    setError("");
    try {
      const result = await api.startOllama();
      if (!result.ok) {
        setError(result.error || "Could not start Ollama.");
      }
      const next = await api.status();
      setStatus(next);
    } catch (err) {
      setError(String(err));
    } finally {
      setStartingOllama(false);
    }
  };

  const newChat = async () => {
    try {
      const created = await api.createSession();
      setSessions((previous) => [created, ...previous]);
      setActiveId(created.id);
      setView("chat");
      setError("");
    } catch (err) {
      setError(String(err));
    }
  };

  const deleteSession = async (id: string) => {
    if (!window.confirm("Delete this chat? Only the chat history is removed.")) {
      return;
    }
    try {
      await api.deleteSession(id);
      let rest = sessions.filter((session) => session.id !== id);
      if (activeId === id) {
        if (!rest.length) {
          const created = await api.createSession();
          rest = [created];
        }
        setActiveId(rest[0].id);
        setSending(false);
        setStreaming("");
        setLiveTools([]);
      }
      setSessions(rest);
    } catch (err) {
      setError(String(err));
    }
  };

  const sendMessage = (text: string) => {
    const content = text.trim();
    if (!content || sending || !activeId) return;

    setMessages((previous) => [
      ...previous,
      {
        id: uid(),
        session_id: activeId,
        role: "user",
        content,
        created_at: new Date().toISOString(),
      },
    ]);
    setStreaming("");
    setLiveTools([]);
    setError("");
    setSending(true);

    const socket = wsRef.current;
    if (!socket || socket.readyState !== WebSocket.OPEN) {
      setError("Not connected to the local backend. Wait a moment and try again.");
      setSending(false);
      return;
    }
    socket.send(
      JSON.stringify({
        type: "chat",
        session_id: activeId,
        content,
        model: currentModel,
      })
    );
  };

  const stopChat = () => {
    if (!activeId) return;
    wsRef.current?.send(JSON.stringify({ type: "stop", session_id: activeId }));
  };

  const resolveApproval = async (id: string, decision: "approve" | "deny") => {
    setApprovals((previous) => previous.filter((item) => item.id !== id));
    try {
      await api.resolveApproval(id, decision);
    } catch (err) {
      setError(String(err));
    }
  };

  if (!ready) {
    return (
      <div className="boot">
        <div className="boot-logo">A</div>
        <div className="boot-text">Starting ACE…</div>
      </div>
    );
  }

  return (
    <div className="app">
      <Sidebar
        sessions={sessions}
        activeId={activeId}
        view={view}
        safetyMode={status?.settings.safety_mode ?? "balanced"}
        backendDown={backendDown}
        onSelect={(id) => {
          setActiveId(id);
          setView("chat");
          setError("");
        }}
        onNew={newChat}
        onDelete={deleteSession}
        onView={setView}
      />
      <div className="main">
        <Header
          view={view}
          status={status}
          currentModel={currentModel}
          backendDown={backendDown}
          startingOllama={startingOllama}
          onModelChange={changeModel}
          onStartOllama={startOllama}
        />
        {view === "chat" && (
          <ChatView
            messages={messages}
            streaming={streaming}
            tools={liveTools}
            sending={sending}
            error={error}
            ollamaOnline={!!status?.ollama.online}
            modelCount={models.length}
            workspace={status?.paths.workspace ?? ""}
            startingOllama={startingOllama}
            onStartOllama={startOllama}
            onSend={sendMessage}
            onStop={stopChat}
            onDismissError={() => setError("")}
          />
        )}
        {view === "activity" && (
          <ActivityView
            entries={auditEntries}
            loading={auditLoading}
            onRefresh={() => void refreshAudit()}
          />
        )}
        {view === "settings" && status && (
          <SettingsView
            settings={status.settings}
            models={models}
            ollamaOnline={!!status.ollama.online}
            version={status.version}
            paths={status.paths}
            startingOllama={startingOllama}
            onStartOllama={startOllama}
            onSave={saveSettings}
          />
        )}
        {view === "settings" && !status && (
          <div className="centered-panel">
            <h2>Backend offline</h2>
            <p>ACE could not reach its local Python service. Restart the app.</p>
          </div>
        )}
      </div>
      <ApprovalBar approvals={approvals} onResolve={resolveApproval} />
    </div>
  );
}

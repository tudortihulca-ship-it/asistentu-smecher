import { useCallback, useEffect, useRef, useState } from "react";
import { api, initApi, wsUrl } from "./api";
import type {
  AceEvent,
  Approval,
  AuditEntry,
  Catalog,
  ChatMessage,
  ModelCost,
  Session,
  Settings,
  Status,
  ToolActivity,
  UsageTotals,
  View,
} from "./types";
import { Sidebar } from "./components/Sidebar";
import { Header } from "./components/Header";
import { ChatView } from "./components/ChatView";
import { ActivityView } from "./components/ActivityView";
import { SettingsView } from "./components/SettingsView";
import { ApprovalBar } from "./components/ApprovalBar";
import { Onboarding } from "./components/Onboarding";

const uid = () =>
  globalThis.crypto?.randomUUID?.() ??
  `m-${Date.now()}-${Math.random().toString(16).slice(2)}`;

const deniedDecisions = ["deny", "denied", "timeout", "blocked"];

const emptyUsage: UsageTotals = {
  prompt_tokens: 0,
  completion_tokens: 0,
  total_tokens: 0,
  estimated_cost: 0,
};

export default function App() {
  const [ready, setReady] = useState(false);
  const [status, setStatus] = useState<Status | null>(null);
  const [catalog, setCatalog] = useState<Catalog | null>(null);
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
  const [usage, setUsage] = useState<UsageTotals>(emptyUsage);
  const [fallbackNotice, setFallbackNotice] = useState("");
  const [showOnboarding, setShowOnboarding] = useState(false);

  const wsRef = useRef<WebSocket | null>(null);
  const reconnectRef = useRef<number | undefined>(undefined);
  const activeIdRef = useRef<string | null>(null);
  const noticeTimer = useRef<number | undefined>(undefined);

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

  const refreshCatalog = useCallback(async () => {
    try {
      setCatalog(await api.modelsAll(false));
    } catch (err) {
      setError(String(err));
    }
  }, []);

  const refreshApp = useCallback(async () => {
    try {
      const next = await api.status();
      setStatus(next);
    } catch (err) {
      setError(String(err));
    }
    await refreshCatalog();
  }, [refreshCatalog]);

  const showFallback = useCallback((message: string) => {
    setFallbackNotice(message);
    if (noticeTimer.current !== undefined) {
      window.clearTimeout(noticeTimer.current);
    }
    noticeTimer.current = window.setTimeout(() => setFallbackNotice(""), 9000);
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
          setFallbackNotice("");
          break;

        case "token":
          setStreaming((previous) => previous + event.text);
          break;

        case "fallback_switch": {
          const from = event.from || "the current model";
          const to = event.to || "the next model";
          const reason = event.reason ? ` — ${event.reason}` : "";
          showFallback(
            event.mid_answer
              ? `“${from}” failed mid-answer${reason}. Continuing with “${to}”.`
              : `“${from}” failed${reason}. Switched to “${to}”.`
          );
          break;
        }

        case "usage":
          if (event.session_usage) {
            setUsage(event.session_usage);
          } else {
            setUsage((previous) => ({
              prompt_tokens:
                previous.prompt_tokens + (event.usage?.prompt_tokens || 0),
              completion_tokens:
                previous.completion_tokens + (event.usage?.completion_tokens || 0),
              total_tokens:
                previous.total_tokens + (event.usage?.total_tokens || 0),
              estimated_cost: previous.estimated_cost + (event.cost || 0),
            }));
          }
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
              meta: {
                connection_id: event.connection_id,
                model: event.model,
              },
            },
          ]);
          if (event.usage) setUsage(event.usage);
          setStreaming("");
          setLiveTools([]);
          setSending(false);
          setFallbackNotice("");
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
          if (event.partial?.trim()) {
            setMessages((previous) => [
              ...previous,
              {
                id: uid(),
                session_id: event.session_id || activeIdRef.current || "",
                role: "assistant",
                content: event.partial || "",
                created_at: new Date().toISOString(),
                meta: {
                  interrupted: true,
                  error: event.code || "provider_error",
                },
              },
            ]);
          }
          setError(event.error);
          setStreaming("");
          setSending(false);
          void refreshSessions();
          void refreshAudit();
          break;
      }
    },
    [refreshAudit, refreshSessions, showFallback]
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
        setShowOnboarding(!nextStatus.settings.onboarding_complete);
        setReady(true);
        void refreshCatalog();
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
  }, [refreshCatalog]);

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
      setUsage(emptyUsage);
      return;
    }
    let cancelled = false;
    setStreaming("");
    setLiveTools([]);
    setUsage(emptyUsage);
    api
      .messages(activeId)
      .then((list) => {
        if (!cancelled) setMessages(list);
      })
      .catch((err) => {
        if (!cancelled) setError(String(err));
      });
    api
      .sessionUsage(activeId)
      .then((totals) => {
        if (!cancelled) setUsage(totals);
      })
      .catch(() => {
        /* usage is optional */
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

  useEffect(() => {
    return () => {
      if (noticeTimer.current !== undefined) {
        window.clearTimeout(noticeTimer.current);
      }
    };
  }, []);

  const catalogConnections = catalog?.connections ?? [];
  const settingsConnection =
    catalogConnections.find(
      (connection) => connection.id === status?.settings.default_connection_id
    ) ||
    (!status?.settings.default_connection_id && status?.settings.default_model
      ? catalogConnections.find((connection) =>
          connection.models.some(
            (model) => model.id === status?.settings.default_model
          )
        )
      : undefined);
  const selectedConnectionId = settingsConnection?.id || "";
  const currentModel =
    settingsConnection &&
    status?.settings.default_model &&
    settingsConnection.models.some(
      (model) => model.id === status?.settings.default_model
    )
      ? status.settings.default_model
      : "";
  const modelCost: ModelCost =
    status?.settings.default_model_cost || "any";
  // Used to disable the per-message "Direct" option when the model cannot see.
  const modelSupportsVision = Boolean(
    settingsConnection?.models.find((m) => m.id === currentModel)?.supports_vision
  );
  const defaultImageMode = status?.settings.image_input_mode || "auto";
  const hasModel = Boolean(
    settingsConnection &&
      (currentModel || settingsConnection.models.length > 0)
  );
  const localSelected = settingsConnection?.kind === "ollama";
  const modelCount = catalogConnections.reduce(
    (total, connection) => total + connection.models.length,
    0
  );
  const localModels = status?.ollama.models ?? [];
  const hasCurrentSetup = Boolean(
    status?.settings.default_connection_id || status?.settings.default_model
  );

  const saveSettings = async (patch: Partial<Settings>) => {
    const updated = await api.patchSettings(patch);
    setStatus((previous) =>
      previous ? { ...previous, settings: updated } : previous
    );
  };

  const changeModel = async (
    connectionId: string,
    model: string,
    cost: ModelCost
  ) => {
    try {
      await saveSettings({
        default_connection_id: connectionId,
        default_model: model,
        default_model_cost: cost,
      });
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
      await refreshCatalog();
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

  const sendMessage = (
    text: string,
    attachments: import("./types").ImageAttachment[] = [],
    imageMode = ""
  ) => {
    const content = text.trim();
    const readyAttachments = attachments.filter((a) => a.path && !a.path.startsWith("pending:"));
    if ((!content && readyAttachments.length === 0) || sending || !activeId) return;
    if (!hasModel) {
      setError("Choose a model in the header, or add a connection in Settings.");
      return;
    }

    setMessages((previous) => [
      ...previous,
      {
        id: uid(),
        session_id: activeId,
        role: "user",
        content,
        created_at: new Date().toISOString(),
        meta: readyAttachments.length
          ? { attachments: readyAttachments.map(({ previewUrl, status, error, ...rest }) => rest) }
          : undefined,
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
        connection_id: selectedConnectionId,
        model: currentModel,
        model_cost: modelCost,
        attachments: readyAttachments.map(({ previewUrl, status, error, ...rest }) => rest),
        image_mode: imageMode,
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

  const chooseLocal = async (model: string) => {
    await saveSettings({
      onboarding_complete: true,
      default_connection_id: "ollama-local",
      default_model: model,
      default_model_cost: "free",
    });
    setShowOnboarding(false);
    setView("chat");
    await refreshCatalog();
  };

  const chooseCloud = async () => {
    await saveSettings({ onboarding_complete: true });
    setShowOnboarding(false);
    setView("settings");
  };

  const skipOnboarding = async () => {
    await saveSettings({ onboarding_complete: true });
    setShowOnboarding(false);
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
        version={status?.version ?? "0.2.0"}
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
          catalog={catalog}
          selectedConnectionId={selectedConnectionId}
          currentModel={currentModel}
          modelCost={modelCost}
          usage={usage}
          backendDown={backendDown}
          startingOllama={startingOllama}
          onModelChange={(connectionId, model, cost) =>
            void changeModel(connectionId, model, cost)
          }
          onOpenSettings={() => setView("settings")}
          onStartOllama={() => void startOllama()}
        />
        {view === "chat" && (
          <ChatView
            messages={messages}
            streaming={streaming}
            tools={liveTools}
            sending={sending}
            error={error}
            hasModel={hasModel}
            localSelected={localSelected}
            ollamaOnline={!!status?.ollama.online}
            modelCount={modelCount}
            workspace={status?.paths.workspace ?? ""}
            startingOllama={startingOllama}
            fallbackNotice={fallbackNotice}
            modelSupportsVision={modelSupportsVision}
            defaultImageMode={defaultImageMode}
            onStartOllama={() => void startOllama()}
            onOpenSettings={() => setView("settings")}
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
            version={status.version}
            paths={status.paths}
            ollamaOnline={!!status.ollama.online}
            startingOllama={startingOllama}
            onStartOllama={startOllama}
            onSave={saveSettings}
            onRefreshApp={refreshApp}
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
      {showOnboarding && status && (
        <Onboarding
          models={localModels}
          ollamaOnline={!!status.ollama.online}
          startingOllama={startingOllama}
          error={error}
          onStartOllama={startOllama}
          onChooseLocal={chooseLocal}
          onChooseCloud={chooseCloud}
          onSkip={skipOnboarding}
          hasCurrentSetup={hasCurrentSetup}
        />
      )}
    </div>
  );
}

import type { Session, View } from "../types";

type Props = {
  sessions: Session[];
  activeId: string | null;
  view: View;
  safetyMode: string;
  backendDown: boolean;
  version: string;
  onSelect: (id: string) => void;
  onNew: () => void;
  onDelete: (id: string) => void;
  onView: (view: View) => void;
};

export function Sidebar({
  sessions,
  activeId,
  view,
  safetyMode,
  backendDown,
  version,
  onSelect,
  onNew,
  onDelete,
  onView,
}: Props) {
  return (
    <aside className="sidebar">
      <div className="brand">
        <div className="logo">A</div>
        <div>
          <div className="brand-name">ACE</div>
          <div className="brand-sub">Personal assistant</div>
        </div>
      </div>

      <button className="new-chat" onClick={onNew}>
        <span className="plus">+</span> New chat
      </button>

      <div className="session-list">
        {sessions.length === 0 && (
          <div className="session-empty">No chats yet</div>
        )}
        {sessions.map((session) => (
          <div
            key={session.id}
            role="button"
            tabIndex={0}
            className={`session ${
              activeId === session.id && view === "chat" ? "active" : ""
            }`}
            onClick={() => onSelect(session.id)}
            onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") {
                onSelect(session.id);
              }
            }}
          >
            <span className="session-title">{session.title}</span>
            <span className="session-meta">
              {session.message_count} msg
              {session.message_count === 1 ? "" : "s"}
            </span>
            <button
              type="button"
              className="session-delete"
              title="Delete chat"
              onClick={(event) => {
                event.stopPropagation();
                onDelete(session.id);
              }}
            >
              ×
            </button>
          </div>
        ))}
      </div>

      <nav className="side-nav">
        <button
          className={view === "chat" ? "active" : ""}
          onClick={() => onView("chat")}
        >
          <span className="nav-icon">▤</span> Chat
        </button>
        <button
          className={view === "activity" ? "active" : ""}
          onClick={() => onView("activity")}
        >
          <span className="nav-icon">◷</span> Activity
        </button>
        <button
          className={view === "settings" ? "active" : ""}
          onClick={() => onView("settings")}
        >
          <span className="nav-icon">◎</span> Settings
        </button>
      </nav>

      <div className="side-footer">
        <button
          type="button"
          className={`safety-chip safety-${safetyMode}`}
          onClick={() => onView("settings")}
          title={`Safety mode: ${safetyMode}. Click to change it in Settings.`}
        >
          Safety: {safetyMode}
        </button>
        {backendDown ? (
          <div className="side-warning">Backend offline</div>
        ) : (
          <div className="side-ok">Local + cloud · v{version}</div>
        )}
      </div>
    </aside>
  );
}

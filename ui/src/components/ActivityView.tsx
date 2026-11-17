import { Fragment, useState } from "react";
import type { AuditEntry } from "../types";

type Props = {
  entries: AuditEntry[];
  loading: boolean;
  onRefresh: () => void;
};

function preview(text: string | null): string {
  if (!text) return "—";
  const single = text.replace(/\s+/g, " ").trim();
  return single.length > 150 ? `${single.slice(0, 150)}…` : single;
}

function formatDetails(entry: AuditEntry): string {
  const parts: string[] = [];
  parts.push(`tool: ${entry.tool}`);
  parts.push(`decision: ${entry.decision}`);
  parts.push(`duration: ${entry.duration_ms} ms`);
  parts.push("");
  parts.push("arguments:");
  try {
    parts.push(JSON.stringify(JSON.parse(entry.args), null, 2));
  } catch {
    parts.push(entry.args || "—");
  }
  if (entry.result) {
    parts.push("");
    parts.push("result:");
    parts.push(entry.result);
  }
  if (entry.error) {
    parts.push("");
    parts.push(`error: ${entry.error}`);
  }
  return parts.join("\n");
}

export function ActivityView({ entries, loading, onRefresh }: Props) {
  const [expanded, setExpanded] = useState<number | null>(null);

  return (
    <div className="view-scroll">
      <div className="view-header">
        <div>
          <h2>Activity</h2>
          <p>Every tool call, decision and result. Click a row for details.</p>
        </div>
        <button className="btn btn-ghost" onClick={onRefresh} disabled={loading}>
          {loading ? "Refreshing…" : "Refresh"}
        </button>
      </div>

      {entries.length === 0 ? (
        <div className="empty-inline">No tool activity yet.</div>
      ) : (
        <table className="audit-table">
          <thead>
            <tr>
              <th>Time</th>
              <th>Tool</th>
              <th>Decision</th>
              <th>Duration</th>
              <th>Result</th>
            </tr>
          </thead>
          <tbody>
            {entries.map((entry) => (
              <Fragment key={entry.id}>
                <tr
                  className="audit-row"
                  onClick={() =>
                    setExpanded(expanded === entry.id ? null : entry.id)
                  }
                >
                  <td className="mono">
                    {new Date(entry.ts).toLocaleTimeString([], {
                      hour: "2-digit",
                      minute: "2-digit",
                      second: "2-digit",
                    })}
                  </td>
                  <td className="mono">{entry.tool}</td>
                  <td>
                    <span className={`decision decision-${entry.decision}`}>
                      {entry.decision}
                    </span>
                  </td>
                  <td className="mono">{entry.duration_ms} ms</td>
                  <td className="audit-summary">
                    {entry.error || preview(entry.result)}
                  </td>
                </tr>
                {expanded === entry.id && (
                  <tr className="audit-detail-row">
                    <td colSpan={5}>
                      <pre>{formatDetails(entry)}</pre>
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

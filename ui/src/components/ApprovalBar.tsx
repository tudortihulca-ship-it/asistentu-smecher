import type { Approval } from "../types";

type Props = {
  approvals: Approval[];
  onResolve: (id: string, decision: "approve" | "deny") => void;
};

function pretty(value: unknown): string {
  try {
    const text = JSON.stringify(value, null, 2);
    return text.length > 3500 ? `${text.slice(0, 3500)}\n... truncated` : text;
  } catch {
    return String(value);
  }
}

export function ApprovalBar({ approvals, onResolve }: Props) {
  if (approvals.length === 0) return null;
  const approval = approvals[0];

  return (
    <div className="approval-overlay">
      <div className="approval-card">
        <div className="approval-head">
          <span className={`tier-badge tier-${approval.tier.toLowerCase()}`}>
            {approval.tier}
          </span>
          <span className="approval-title">Approval needed</span>
          {approvals.length > 1 && (
            <span className="approval-queue">
              +{approvals.length - 1} waiting
            </span>
          )}
        </div>
        <div className="approval-tool mono">{approval.tool}</div>
        <div className="approval-reason">{approval.reason}</div>
        <pre className="approval-args">{pretty(approval.args)}</pre>
        <div className="approval-actions">
          <button
            className="btn btn-danger-ghost"
            onClick={() => onResolve(approval.id, "deny")}
          >
            Deny
          </button>
          <button
            className="btn btn-primary"
            onClick={() => onResolve(approval.id, "approve")}
          >
            Approve
          </button>
        </div>
      </div>
    </div>
  );
}

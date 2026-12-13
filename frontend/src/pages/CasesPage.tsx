import { FormEvent, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, ApiError } from "../api";
import type { AuthUser, CaseSummary, NotificationRecord } from "../types";

interface Props {
  user: AuthUser;
  onUnauthorized: () => void;
}

function statusBadge(status: string) {
  if (status === "confirmed" || status === "resolved" || status === "approved") {
    return "badge badge-green";
  }
  if (status === "needs_human" || status === "reopened") {
    return "badge badge-red";
  }
  if (status === "needs_info" || status === "prd_draft") {
    return "badge badge-amber";
  }
  return "badge badge-blue";
}

export function CasesPage({ user, onUnauthorized }: Props) {
  const navigate = useNavigate();
  const [cases, setCases] = useState<CaseSummary[]>([]);
  const [notifications, setNotifications] = useState<NotificationRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [followupRunning, setFollowupRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [infoMsg, setInfoMsg] = useState<string | null>(null);

  const [title, setTitle] = useState("");
  const [message, setMessage] = useState("");
  const [demoFault, setDemoFault] = useState(false);

  async function loadAll() {
    setLoading(true);
    setError(null);
    try {
      const [caseList, notifList] = await Promise.all([api.listCases(), api.listNotifications()]);
      setCases(caseList);
      setNotifications(notifList);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setError(err instanceof ApiError ? err.message : "Failed to load cases");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void loadAll();
  }, []);

  async function handleCreateCase(e: FormEvent) {
    e.preventDefault();
    if (!message.trim()) return;
    setSubmitting(true);
    setError(null);
    setInfoMsg(null);
    try {
      const created = await api.createCase(message.trim(), title.trim(), demoFault);
      navigate(`/cases/${created.case_id}`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setError(err instanceof ApiError ? err.message : "Failed to create case");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleRunFollowups() {
    setFollowupRunning(true);
    setError(null);
    setInfoMsg(null);
    try {
      const res = await api.runFollowups();
      setInfoMsg(
        `Follow-ups ran across ${res.cases_scanned} case(s); created ${res.notifications_created} notification(s).`
      );
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to run follow-ups");
    } finally {
      setFollowupRunning(false);
    }
  }

  return (
    <div className="container">
      {error && <div className="alert-error">{error}</div>}
      {infoMsg && <div className="alert-info">{infoMsg}</div>}

      <div className="grid-2">
        <div className="card">
          <h2>Submit a Complaint or Request</h2>
          <form onSubmit={handleCreateCase}>
            <div style={{ marginBottom: "0.7rem" }}>
              <label htmlFor="case-title">Title (optional)</label>
              <input
                id="case-title"
                type="text"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="Short summary"
              />
            </div>
            <div style={{ marginBottom: "0.7rem" }}>
              <label htmlFor="case-msg">Complaint / Request</label>
              <textarea
                id="case-msg"
                value={message}
                onChange={(e) => setMessage(e.target.value)}
                required
                placeholder="Describe what happened or what you need..."
              />
            </div>
            {(user.role === "engineer" || user.role === "admin") && (
              <div className="row" style={{ marginBottom: "0.75rem" }}>
                <input
                  id="demo-fault"
                  type="checkbox"
                  checked={demoFault}
                  onChange={(e) => setDemoFault(e.target.checked)}
                />
                <label htmlFor="demo-fault" style={{ marginBottom: 0 }}>
                  Demo flawed first patch (failure &amp; recovery)
                </label>
              </div>
            )}
            <button type="submit" disabled={submitting}>
              {submitting ? "Running intake..." : "Submit Case"}
            </button>
          </form>
        </div>

        <div className="card">
          <div className="space-between" style={{ marginBottom: "0.6rem" }}>
            <h2 style={{ marginBottom: 0 }}>Notifications ({notifications.length})</h2>
            {(user.role === "engineer" || user.role === "admin") && (
              <button
                type="button"
                className="secondary"
                disabled={followupRunning}
                onClick={handleRunFollowups}
              >
                {followupRunning ? "Running..." : "Run Follow-Ups"}
              </button>
            )}
          </div>
          {loading ? (
            <p className="muted">Loading notifications...</p>
          ) : notifications.length === 0 ? (
            <p className="muted">No notifications yet.</p>
          ) : (
            <div style={{ maxHeight: 230, overflowY: "auto" }}>
              {notifications.slice(0, 12).map((n) => (
                <div key={n.id} style={{ padding: "0.45rem 0", borderBottom: "1px solid #e2e8f0" }}>
                  <div className="row">
                    <span className="badge badge-blue">{n.notification_type}</span>
                    <Link to={`/cases/${n.case_id}`} className="muted">
                      Case {n.case_id.slice(0, 8)}
                    </Link>
                  </div>
                  <div style={{ fontSize: "0.88rem", marginTop: "0.2rem" }}>{n.message}</div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      <div className="card">
        <div className="space-between" style={{ marginBottom: "0.6rem" }}>
          <h2 style={{ marginBottom: 0 }}>
            {user.role === "requester" ? "My Cases" : "All Cases"} ({cases.length})
          </h2>
          <button type="button" className="secondary" onClick={() => void loadAll()} disabled={loading}>
            {loading ? "Refreshing..." : "Refresh"}
          </button>
        </div>

        {loading ? (
          <p className="muted">Loading cases...</p>
        ) : cases.length === 0 ? (
          <p className="muted">No cases found.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Title</th>
                <th>Status</th>
                <th>Category</th>
                <th>Turns</th>
                <th>Updated</th>
              </tr>
            </thead>
            <tbody>
              {cases.map((c) => (
                <tr key={c.id}>
                  <td>
                    <Link to={`/cases/${c.id}`}>{c.title}</Link>
                  </td>
                  <td>
                    <span className={statusBadge(c.status)}>{c.status}</span>
                  </td>
                  <td>{c.current_category || "—"}</td>
                  <td>{c.turn_count} / 5</td>
                  <td className="muted">{new Date(c.updated_at).toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

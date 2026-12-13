import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, ApiError } from "../api";
import type { AuthUser, CaseSummary, NotificationRecord } from "../types";
import {
  categoryBadgeClass,
  formatLabel,
  formatTimestamp,
  statusBadgeClass,
} from "../badges";

interface Props {
  user: AuthUser;
  onUnauthorized: () => void;
}

export function CasesPage({ user, onUnauthorized }: Props) {
  const navigate = useNavigate();
  const [cases, setCases] = useState<CaseSummary[]>([]);
  const [notifications, setNotifications] = useState<NotificationRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [title, setTitle] = useState("");
  const [message, setMessage] = useState("");
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  const [followupRunning, setFollowupRunning] = useState(false);
  const [followupMsg, setFollowupMsg] = useState<string | null>(null);

  const isPrivileged =
    user.role === "engineer" || user.role === "stakeholder" || user.role === "admin";
  const canRunFollowups = user.role === "engineer" || user.role === "admin";

  async function loadAll() {
    setLoading(true);
    setError(null);
    try {
      const [caseList, notifList] = await Promise.all([
        api.listCases(),
        api.listNotifications(),
      ]);
      setCases(caseList);
      setNotifications(notifList);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setError(err instanceof Error ? err.message : "Failed to load cases.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void loadAll();
  }, [user.id]);

  async function handleCreateCase(e: FormEvent) {
    e.preventDefault();
    if (!message.trim()) return;
    setCreating(true);
    setCreateError(null);
    try {
      const created = await api.createCase(message.trim(), title.trim() || undefined);
      setTitle("");
      setMessage("");
      navigate(`/cases/${created.case_id}`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setCreateError(err instanceof Error ? err.message : "Failed to create case.");
    } finally {
      setCreating(false);
    }
  }

  async function handleRunFollowups() {
    setFollowupRunning(true);
    setFollowupMsg(null);
    setError(null);
    try {
      const res = await api.runFollowups();
      setFollowupMsg(
        `Follow-up scan complete: scanned ${res.cases_scanned} case(s), created ${res.notifications_created} notification(s).`
      );
      await loadAll();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setError(err instanceof Error ? err.message : "Failed to run follow-ups.");
    } finally {
      setFollowupRunning(false);
    }
  }

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 style={{ fontSize: "1.4rem" }}>
            {isPrivileged ? "All Cases" : "My Cases"}
          </h1>
          <p className="muted small" style={{ marginTop: "4px", marginBottom: 0 }}>
            Signed in as <strong>{user.display_name}</strong> ({formatLabel(user.role)})
          </p>
        </div>
        <div className="flex-row">
          {canRunFollowups && (
            <button
              type="button"
              className="secondary"
              disabled={followupRunning || loading}
              onClick={handleRunFollowups}
            >
              {followupRunning ? "Running follow-ups..." : "Run Follow-Ups"}
            </button>
          )}
          <button
            type="button"
            className="secondary"
            disabled={loading}
            onClick={() => void loadAll()}
          >
            Refresh
          </button>
        </div>
      </div>

      <div className="alert alert-wake">
        Note: The server may take up to a minute to wake up on the first request if idle.
      </div>

      {followupMsg && <div className="alert alert-success">{followupMsg}</div>}
      {error && <div className="alert alert-error">{error}</div>}

      <div className="card">
        <h3>Submit a New Complaint or Request</h3>
        {createError && <div className="alert alert-error">{createError}</div>}
        <form onSubmit={handleCreateCase}>
          <div className="form-group">
            <label htmlFor="case-title">Title (optional)</label>
            <input
              id="case-title"
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="Short summary of the problem or request"
              disabled={creating}
            />
          </div>
          <div className="form-group">
            <label htmlFor="case-message">Describe the issue or business request</label>
            <textarea
              id="case-message"
              rows={3}
              value={message}
              onChange={(e) => setMessage(e.target.value)}
              placeholder="e.g. Yesterday's collections total looks wrong for agents, or we need a faster way for agents to follow up..."
              disabled={creating}
              required
            />
          </div>
          <button type="submit" disabled={creating || !message.trim()}>
            {creating ? "Analyzing..." : "Submit Case"}
          </button>
        </form>
        {creating && (
          <div className="loading-box" style={{ marginTop: "12px" }}>
            <span className="spinner" aria-hidden="true" />
            <span>Running intake and classification...</span>
          </div>
        )}
      </div>

      <div className="card">
        <div className="section-header">
          <h3 style={{ margin: 0 }}>
            Cases {!loading && cases.length > 0 ? `(${cases.length})` : ""}
          </h3>
        </div>
        {loading ? (
          <div className="loading-box">
            <span className="spinner" aria-hidden="true" />
            <span>Loading cases (first wake-up may take up to 60 seconds)...</span>
          </div>
        ) : cases.length === 0 ? (
          <div className="empty-state">
            No cases found yet. Submit a new complaint or request above to get started.
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Case</th>
                  <th>Category</th>
                  <th>Status</th>
                  <th>Confidence</th>
                  <th>Turns</th>
                  <th>Updated</th>
                </tr>
              </thead>
              <tbody>
                {cases.map((c) => (
                  <tr key={c.id}>
                    <td>
                      <Link to={`/cases/${c.id}`} style={{ fontWeight: 600 }}>
                        {c.title || c.id}
                      </Link>
                      <div className="small muted">{c.id}</div>
                    </td>
                    <td>
                      <span className={categoryBadgeClass(c.current_category)}>
                        {formatLabel(c.current_category || "pending")}
                      </span>
                    </td>
                    <td>
                      <span className={statusBadgeClass(c.status)}>
                        {formatLabel(c.status)}
                      </span>
                    </td>
                    <td className="small">
                      {c.current_confidence !== null && c.current_confidence !== undefined
                        ? `${Math.round(c.current_confidence * 100)}%`
                        : "—"}
                    </td>
                    <td className="small">{c.turn_count}</td>
                    <td className="small muted">{formatTimestamp(c.updated_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="card">
        <div className="section-header">
          <h3 style={{ margin: 0 }}>
            Notifications{" "}
            {!loading && notifications.length > 0 ? `(${notifications.length})` : ""}
          </h3>
        </div>
        {loading ? (
          <div className="loading-box">
            <span className="spinner" aria-hidden="true" />
            <span>Loading notifications...</span>
          </div>
        ) : notifications.length === 0 ? (
          <div className="empty-state">
            No notifications yet. Progress updates and approval reminders appear here.
          </div>
        ) : (
          <div className="evidence-list">
            {notifications.map((n) => (
              <div key={n.id} className="evidence-item">
                <div className="section-header" style={{ marginBottom: "6px" }}>
                  <div className="flex-row">
                    <span className={statusBadgeClass(n.notification_type)}>
                      {formatLabel(n.notification_type)}
                    </span>
                    <Link to={`/cases/${n.case_id}`} className="small" style={{ fontWeight: 600 }}>
                      {n.case_id}
                    </Link>
                  </div>
                  <span className="small muted">{formatTimestamp(n.created_at)}</span>
                </div>
                <div style={{ fontSize: "0.9rem" }}>{n.message}</div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

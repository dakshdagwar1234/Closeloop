import { useState } from "react";
import type { FormEvent } from "react";
import { api, ApiError, saveAuth } from "../api";
import type { AuthUser } from "../types";

interface Props {
  onLogin: (user: AuthUser) => void;
}

const DEMO_USERS = [
  { username: "requester1", role: "Requester" },
  { username: "requester2", role: "Requester" },
  { username: "stakeholder1", role: "Stakeholder" },
  { username: "engineer1", role: "Engineer" },
  { username: "admin1", role: "Admin" },
];

export function LoginPage({ onLogin }: Props) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const resp = await api.login(username.trim(), password);
      saveAuth(resp);
      onLogin(resp.user);
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err.message);
      } else {
        setError("Failed to sign in. Please try again.");
      }
    } finally {
      setLoading(false);
    }
  }

  return (
    <div style={{ maxWidth: "460px", margin: "40px auto" }}>
      <div className="card">
        <h2 style={{ marginBottom: "6px" }}>Sign in to CloseLoop</h2>
        <p className="muted small" style={{ marginTop: 0, marginBottom: "16px" }}>
          Turn business complaints into verified resolutions, PRDs, and engineering tickets.
        </p>

        <div className="alert alert-wake">
          The backend server may take up to a minute to wake up on the first request.
        </div>

        {error && <div className="alert alert-error">{error}</div>}

        <form onSubmit={handleSubmit}>
          <div className="form-group">
            <label htmlFor="username">Username</label>
            <input
              id="username"
              type="text"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder="e.g. requester1"
              autoComplete="username"
              disabled={loading}
              required
            />
          </div>
          <div className="form-group">
            <label htmlFor="password">Password</label>
            <input
              id="password"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Enter password"
              autoComplete="current-password"
              disabled={loading}
              required
            />
          </div>
          <button type="submit" disabled={loading} style={{ width: "100%" }}>
            {loading ? "Signing in..." : "Sign in"}
          </button>
        </form>

        {loading && (
          <div className="loading-box" style={{ marginTop: "12px" }}>
            <span className="spinner" aria-hidden="true" />
            <span>Connecting to backend (cold starts can take ~45s)...</span>
          </div>
        )}

        <div className="divider" />

        <div className="small muted">
          <strong style={{ color: "var(--text)" }}>Demo accounts:</strong>
          <div className="kv-chips" style={{ marginTop: "8px" }}>
            {DEMO_USERS.map((u) => (
              <button
                key={u.username}
                type="button"
                className="secondary small"
                disabled={loading}
                onClick={() => setUsername(u.username)}
                title={`Fill username ${u.username}`}
              >
                {u.username} ({u.role})
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

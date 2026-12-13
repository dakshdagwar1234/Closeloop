import { FormEvent, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, ApiError, saveAuth } from "../api";
import type { AuthUser } from "../types";

interface Props {
  onLogin: (user: AuthUser) => void;
}

export function LoginPage({ onLogin }: Props) {
  const navigate = useNavigate();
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
      navigate("/");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Login failed");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="container" style={{ maxWidth: 440 }}>
      <div className="card">
        <h2>Sign in to CloseLoop</h2>
        <p className="muted">Enter your assigned username and password.</p>
        {error && <div className="alert-error">{error}</div>}
        <form onSubmit={handleSubmit}>
          <div style={{ marginBottom: "0.8rem" }}>
            <label htmlFor="username">Username</label>
            <input
              id="username"
              type="text"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              required
              autoComplete="username"
              placeholder="e.g. requester1"
            />
          </div>
          <div style={{ marginBottom: "1rem" }}>
            <label htmlFor="password">Password</label>
            <input
              id="password"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
              autoComplete="current-password"
            />
          </div>
          <button type="submit" disabled={loading}>
            {loading ? "Signing in..." : "Sign In"}
          </button>
        </form>
      </div>

      <div className="card">
        <h3>Demo Accounts</h3>
        <p className="muted" style={{ marginBottom: "0.4rem" }}>
          Roles are enforced server-side (no open signup):
        </p>
        <ul className="muted" style={{ margin: 0, paddingLeft: "1.1rem" }}>
          <li><code>requester1</code>, <code>requester2</code> (requester)</li>
          <li><code>stakeholder1</code>, <code>stakeholder2</code> (stakeholder)</li>
          <li><code>engineer1</code> (engineer)</li>
          <li><code>admin1</code> (admin)</li>
        </ul>
      </div>
    </div>
  );
}

import { useEffect, useState } from "react";
import { Navigate, Route, Routes, Link, useNavigate } from "react-router-dom";
import { api, clearAuth, getStoredToken, getStoredUser, saveAuth } from "./api";
import type { AuthUser } from "./types";
import { LoginPage } from "./pages/LoginPage";
import { CasesPage } from "./pages/CasesPage";
import { CaseDetailPage } from "./pages/CaseDetailPage";
import { formatLabel } from "./badges";

export default function App() {
  const [user, setUser] = useState<AuthUser | null>(() => getStoredUser());
  const [checking, setChecking] = useState<boolean>(() => Boolean(getStoredToken()));
  const navigate = useNavigate();

  useEffect(() => {
    const token = getStoredToken();
    if (!token) {
      setChecking(false);
      return;
    }
    api
      .me()
      .then((u) => {
        setUser(u);
        saveAuth({ access_token: token, token_type: "bearer", user: u });
      })
      .catch(() => {
        clearAuth();
        setUser(null);
      })
      .finally(() => setChecking(false));
  }, []);

  function handleLogout() {
    clearAuth();
    setUser(null);
    navigate("/login");
  }

  function handleUnauthorized() {
    clearAuth();
    setUser(null);
    navigate("/login");
  }

  if (checking) {
    return (
      <div className="container" style={{ maxWidth: "520px", marginTop: "64px" }}>
        <div className="card">
          <div className="loading-box">
            <span className="spinner" aria-hidden="true" />
            <span>Checking your session...</span>
          </div>
          <div className="alert alert-wake" style={{ marginTop: "12px", marginBottom: 0 }}>
            Note: The backend server may take up to a minute to wake up on the first request.
          </div>
        </div>
      </div>
    );
  }

  return (
    <div>
      <header className="topbar">
        <div className="topbar-inner">
          <Link to="/" className="brand">
            CloseLoop
          </Link>
          {user && (
            <div className="topbar-nav">
              <span className="user-pill">
                {user.display_name} · {formatLabel(user.role)}
              </span>
              <button type="button" className="secondary small" onClick={handleLogout}>
                Sign out
              </button>
            </div>
          )}
        </div>
      </header>

      <main className="container">
        <Routes>
          <Route
            path="/login"
            element={
              user ? (
                <Navigate to="/" replace />
              ) : (
                <LoginPage
                  onLogin={(u) => {
                    setUser(u);
                    navigate("/");
                  }}
                />
              )
            }
          />
          <Route
            path="/"
            element={
              user ? (
                <CasesPage user={user} onUnauthorized={handleUnauthorized} />
              ) : (
                <Navigate to="/login" replace />
              )
            }
          />
          <Route
            path="/cases/:id"
            element={
              user ? (
                <CaseDetailPage user={user} onUnauthorized={handleUnauthorized} />
              ) : (
                <Navigate to="/login" replace />
              )
            }
          />
          <Route path="*" element={<Navigate to={user ? "/" : "/login"} replace />} />
        </Routes>
      </main>
    </div>
  );
}

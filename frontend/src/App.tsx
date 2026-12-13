import { useEffect, useState } from "react";
import { BrowserRouter, Link, Navigate, Route, Routes } from "react-router-dom";
import { api, clearAuth, getStoredToken, getStoredUser } from "./api";
import { CaseDetailPage } from "./pages/CaseDetailPage";
import { CasesPage } from "./pages/CasesPage";
import { LoginPage } from "./pages/LoginPage";
import type { AuthUser } from "./types";

export function App() {
  const [user, setUser] = useState<AuthUser | null>(() => getStoredUser());
  const [checkingAuth, setCheckingAuth] = useState(() => Boolean(getStoredToken()));

  useEffect(() => {
    const token = getStoredToken();
    if (!token) {
      setCheckingAuth(false);
      return;
    }
    api
      .me()
      .then((verified) => setUser(verified))
      .catch(() => {
        clearAuth();
        setUser(null);
      })
      .finally(() => setCheckingAuth(false));
  }, []);

  function handleLogout() {
    clearAuth();
    setUser(null);
  }

  if (checkingAuth) {
    return (
      <div className="container">
        <p className="muted">Verifying session...</p>
      </div>
    );
  }

  return (
    <BrowserRouter>
      <header className="topbar">
        <Link to="/" className="topbar-brand">
          CloseLoop
        </Link>
        {user && (
          <nav className="topbar-nav">
            <span className="muted" style={{ color: "#cbd5e1" }}>
              {user.display_name} ({user.role})
            </span>
            <button type="button" className="secondary" onClick={handleLogout}>
              Sign Out
            </button>
          </nav>
        )}
      </header>

      <Routes>
        <Route
          path="/login"
          element={user ? <Navigate to="/" replace /> : <LoginPage onLogin={setUser} />}
        />
        <Route
          path="/"
          element={
            user ? (
              <CasesPage user={user} onUnauthorized={handleLogout} />
            ) : (
              <Navigate to="/login" replace />
            )
          }
        />
        <Route
          path="/cases/:id"
          element={
            user ? (
              <CaseDetailPage user={user} onUnauthorized={handleLogout} />
            ) : (
              <Navigate to="/login" replace />
            )
          }
        />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  );
}

export default App;

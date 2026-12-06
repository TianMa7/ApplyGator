import { useEffect, useState, type FormEvent, type ReactNode } from "react";

interface AuthGateProps {
  children: ReactNode;
}

interface AuthStatusPayload {
  auth_required?: boolean;
  authenticated?: boolean;
}

export function AuthGate({ children }: AuthGateProps) {
  const [checking, setChecking] = useState(true);
  const [unlocked, setUnlocked] = useState(false);
  const [token, setToken] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    void fetch("/api/v1/auth/status", { credentials: "same-origin" })
      .then(async (res) => {
        if (cancelled) return;
        if (!res.ok) {
          // If auth endpoint is unavailable, fall through to dashboard so normal errors show
          setUnlocked(true);
          return;
        }
        const data = (await res.json()) as AuthStatusPayload;
        if (!data.auth_required || data.authenticated) {
          setUnlocked(true);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setUnlocked(true);
        }
      })
      .finally(() => {
        if (!cancelled) {
          setChecking(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, []);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    const trimmed = token.trim();
    if (!trimmed) {
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const res = await fetch("/api/v1/auth/session", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: trimmed }),
      });
      if (res.ok) {
        setToken("");
        setUnlocked(true);
      } else if (res.status === 401) {
        setError("Invalid API token.");
      } else {
        setError("Failed to authenticate. Please try again.");
      }
    } catch {
      setError("Network error while authenticating.");
    } finally {
      setSubmitting(false);
    }
  }

  if (checking) {
    return (
      <main className="auth-gate">
        <section className="auth-gate__card">
          <h1>ApplyGator</h1>
          <p className="muted-state">Checking session...</p>
        </section>
      </main>
    );
  }

  if (!unlocked) {
    return (
      <main className="auth-gate">
        <section className="auth-gate__card" aria-label="API token authentication">
          <h1>ApplyGator</h1>
          <p className="job-meta">
            This instance is protected by <code>APPLYGATOR_API_TOKEN</code>. Enter your token to
            unlock the dashboard.
          </p>
          <form className="auth-gate__form" onSubmit={(e) => void handleSubmit(e)}>
            <label className="filter-field">
              <span>API Token</span>
              <input
                type="password"
                autoComplete="current-password"
                placeholder="Enter APPLYGATOR_API_TOKEN..."
                value={token}
                onChange={(e) => setToken(e.target.value)}
                disabled={submitting}
                autoFocus
              />
            </label>
            {error && <p className="error-state">{error}</p>}
            <button
              type="submit"
              className="primary"
              disabled={submitting || !token.trim()}
            >
              {submitting ? "Unlocking..." : "Unlock Dashboard"}
            </button>
          </form>
        </section>
      </main>
    );
  }

  return <>{children}</>;
}

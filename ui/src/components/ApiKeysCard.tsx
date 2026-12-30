/* Manage API keys (public /api/v1 surface).

Create, rotate and revoke keys. The plaintext secret is shown exactly once,
in the creation dialog; it can never be read back.
*/

import { useCallback, useEffect, useState } from "react";
import { apiFetch } from "../lib/api";

interface ApiKeyRow {
  id: string;
  name: string;
  prefix: string;
  scopes: string[];
  created_at: number;
  last_used_at: number | null;
  expires_at: number | null;
  revoked_at: number | null;
}

interface CreatedKey {
  id: string;
  name: string;
  prefix: string;
  scopes: string[];
  secret: string;
}

const SCOPES = ["read", "write:clips", "publish", "admin"];

function formatWhen(ts: number | null): string {
  if (!ts) return "never";
  return new Date(ts * 1000).toLocaleDateString();
}

export default function ApiKeysCard() {
  const [keys, setKeys] = useState<ApiKeyRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [scopes, setScopes] = useState<string[]>(["read"]);
  const [busy, setBusy] = useState(false);
  const [created, setCreated] = useState<CreatedKey | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const res = await apiFetch<{ keys: ApiKeyRow[] }>("/api/v1/console/keys");
      setKeys(res.keys);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load keys.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    void apiFetch<{ keys: ApiKeyRow[] }>("/api/v1/console/keys")
      .then((res) => {
        if (!active) return;
        setKeys(res.keys);
        setError(null);
      })
      .catch((err) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : "Could not load keys.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  const toggleScope = (scope: string) =>
    setScopes((prev) =>
      prev.includes(scope) ? prev.filter((s) => s !== scope) : [...prev, scope],
    );

  const createKey = async () => {
    if (!name.trim() || scopes.length === 0 || busy) return;
    setBusy(true);
    setMessage(null);
    try {
      const key = await apiFetch<CreatedKey>("/api/v1/console/keys", {
        method: "POST",
        body: JSON.stringify({ name: name.trim(), scopes }),
      });
      setCreated(key);
      setName("");
      setScopes(["read"]);
      await load();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Could not create key.");
    } finally {
      setBusy(false);
    }
  };

  const rotateKey = async (id: string) => {
    if (busy) return;
    setBusy(true);
    setMessage(null);
    try {
      const key = await apiFetch<CreatedKey>(
        `/api/v1/console/keys/${encodeURIComponent(id)}/rotate`,
        { method: "POST" },
      );
      setCreated(key);
      await load();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Could not rotate key.");
    } finally {
      setBusy(false);
    }
  };

  const revokeKey = async (id: string) => {
    if (busy) return;
    setBusy(true);
    setMessage(null);
    try {
      await apiFetch(`/api/v1/console/keys/${encodeURIComponent(id)}`, {
        method: "DELETE",
      });
      await load();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Could not revoke key.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card stack" aria-labelledby="api-keys-title">
      <div>
        <h2 id="api-keys-title" className="card-title">
          API Keys
        </h2>
        <p className="muted small">
          Keys authenticate the public <code>/api/v1</code> API. Scopes are
          granted explicitly per key.
        </p>
      </div>

      {created && (
        <div className="notice ok" role="status">
          <strong>Copy this key now:</strong> <code>{created.secret}</code> — it
          will not be shown again.
          <div>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => {
                void navigator.clipboard?.writeText(created.secret);
              }}
            >
              Copy
            </button>
            <button
              type="button"
              className="btn-link"
              onClick={() => setCreated(null)}
            >
              Dismiss
            </button>
          </div>
        </div>
      )}

      {error && (
        <div className="notice error" role="alert">
          {error}
        </div>
      )}
      {message && (
        <div className="notice error" role="alert">
          {message}
        </div>
      )}

      <div className="field">
        <label htmlFor="api-key-name">Key name</label>
        <input
          id="api-key-name"
          className="input"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="e.g. Editor extension"
        />
      </div>

      <div className="field">
        <span className="field-label">Scopes</span>
        <div className="chip-list">
          {SCOPES.map((scope) => {
            const selected = scopes.includes(scope);
            return (
              <button
                key={scope}
                type="button"
                className={`chip${selected ? " selected" : ""}`}
                aria-pressed={selected}
                onClick={() => toggleScope(scope)}
              >
                {scope}
              </button>
            );
          })}
        </div>
      </div>

      <div className="row justify-end">
        <button
          type="button"
          className="btn-secondary"
          disabled={!name.trim() || scopes.length === 0 || busy}
          onClick={() => void createKey()}
        >
          {busy ? "Creating…" : "Create key"}
        </button>
      </div>

      {loading ? (
        <p className="muted small">Loading keys…</p>
      ) : keys.length === 0 ? (
        <p className="muted small">No API keys yet.</p>
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th>Name</th>
              <th>Prefix</th>
              <th>Scopes</th>
              <th>Last used</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {keys.map((k) => (
              <tr key={k.id}>
                <td>{k.name}</td>
                <td>
                  <code>{k.prefix}</code>
                </td>
                <td>{k.scopes.join(", ")}</td>
                <td>{formatWhen(k.last_used_at)}</td>
                <td>
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={busy}
                    onClick={() => void rotateKey(k.id)}
                  >
                    Rotate
                  </button>
                  <button
                    type="button"
                    className="btn-danger"
                    disabled={busy}
                    onClick={() => void revokeKey(k.id)}
                  >
                    Revoke
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <ApiUsagePanel />
    </section>
  );
}

function ApiUsagePanel() {
  const [usage, setUsage] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    void apiFetch<Record<string, unknown>>("/api/v1/console/usage")
      .then(setUsage)
      .catch((err) =>
        setError(err instanceof Error ? err.message : "Could not load usage."),
      );
  }, []);

  if (error) {
    return <p className="muted small">{error}</p>;
  }
  if (!usage) {
    return <p className="muted small">Loading usage…</p>;
  }
  return (
    <div className="api-usage small">
      <strong>Usage</strong>
      <span>requests used: {String(usage.requests_used ?? 0)}</span>
      <span>credits used: {String(usage.credits_used ?? 0)}</span>
      <span>in-flight jobs: {String(usage.in_flight_jobs ?? 0)}</span>
    </div>
  );
}

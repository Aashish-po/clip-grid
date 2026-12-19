import { useState, useEffect, useCallback } from "react";
import { Link } from "react-router-dom";
import { apiFetch } from "../lib/api";
import { PageHeader } from "../components/ui";

interface AdminUserRow {
  id: string;
  email: string;
  name?: string;
  is_admin?: boolean;
  disabled?: boolean;
  jobs_count?: number;
}

interface AdminOverviewResponse {
  users?: AdminUserRow[];
  stats?: Record<string, number | string>;
}

interface StorageInfoResponse {
  path?: string;
  free_gb?: number;
  used_gb?: number;
  can_open?: boolean;
}

interface SpeechModelRow {
  lang: string;
  state: string;
  size_mb: number;
}

interface SpeechResponse {
  models?: SpeechModelRow[];
}

export default function Admin() {
  const [users, setUsers] = useState<AdminUserRow[]>([]);
  const [stats, setStats] = useState<Record<string, number | string>>({});
  const [storageInfo, setStorageInfo] = useState<StorageInfoResponse | null>(
    null,
  );
  const [speechModels, setSpeechModels] = useState<SpeechModelRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [allowed, setAllowed] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [deleteConfirmEmail, setDeleteConfirmEmail] = useState<
    Record<string, string>
  >({});
  const [busyKey, setBusyKey] = useState<string | null>(null);

  const loadAdminData = useCallback(async () => {
    setRefreshing(true);
    setError("");
    try {
      const status = await apiFetch<{ user: { is_admin: boolean } }>(
        "/api/status",
      );
      setAllowed(status.user.is_admin);
      if (!status.user.is_admin) return;
      const [ov, st, sp] = await Promise.all([
        apiFetch<AdminOverviewResponse>("/api/admin/overview"),
        apiFetch<StorageInfoResponse>("/api/storage"),
        apiFetch<SpeechResponse>("/api/speech"),
      ]);
      setUsers(Array.isArray(ov.users) ? ov.users : []);
      setStats(ov.stats ?? {});
      setStorageInfo(st);
      setSpeechModels(Array.isArray(sp.models) ? sp.models : []);
    } catch (err: unknown) {
      setError(
        err instanceof Error ? err.message : "Failed to load admin overview",
      );
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    (async () => {
      await loadAdminData();
    })();
  }, [loadAdminData]);

  const handleToggleDisabled = async (u: AdminUserRow) => {
    const key = `disable:${u.id}`;
    setBusyKey(key);
    setError("");
    setNotice("");
    try {
      await apiFetch(`/api/admin/users/${encodeURIComponent(u.id)}/disabled`, {
        method: "POST",
        body: JSON.stringify({ disabled: !u.disabled }),
      });
      setNotice(
        `${u.email} has been ${!u.disabled ? "disabled" : "re-enabled"}.`,
      );
      await loadAdminData();
    } catch (err: unknown) {
      setError(
        err instanceof Error ? err.message : "Failed to update user status",
      );
    } finally {
      setBusyKey(null);
    }
  };

  const handleDeleteUser = async (u: AdminUserRow) => {
    const typed = (deleteConfirmEmail[u.id] ?? "").trim();
    if (!typed) {
      setError(`Type ${u.email} to confirm account deletion.`);
      return;
    }
    if (typed.toLowerCase() !== u.email.toLowerCase()) {
      setError("Email does not match. Account was not deleted.");
      return;
    }
    const key = `delete:${u.id}`;
    setBusyKey(key);
    setError("");
    setNotice("");
    try {
      await apiFetch(`/api/admin/users/${encodeURIComponent(u.id)}/delete`, {
        method: "POST",
        body: JSON.stringify({ confirm: typed }),
      });
      setDeleteConfirmEmail((prev) => ({ ...prev, [u.id]: "" }));
      setNotice(`Deleted account ${u.email}.`);
      await loadAdminData();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to delete user");
    } finally {
      setBusyKey(null);
    }
  };

  const handleInstallSpeech = async (lang: string) => {
    const key = `install:${lang}`;
    setBusyKey(key);
    setError("");
    setNotice("");
    try {
      await apiFetch(`/api/speech/${encodeURIComponent(lang)}`, {
        method: "POST",
      });
      setNotice(`Installed speech model (${lang}).`);
      await loadAdminData();
    } catch (err: unknown) {
      setError(
        err instanceof Error ? err.message : `Failed to install ${lang}`,
      );
    } finally {
      setBusyKey(null);
    }
  };

  const handleUninstallSpeech = async (lang: string) => {
    const key = `uninstall:${lang}`;
    setBusyKey(key);
    setError("");
    setNotice("");
    try {
      await apiFetch(`/api/speech/${encodeURIComponent(lang)}`, {
        method: "DELETE",
      });
      setNotice(`Uninstalled speech model (${lang}).`);
      await loadAdminData();
    } catch (err: unknown) {
      setError(
        err instanceof Error ? err.message : `Failed to uninstall ${lang}`,
      );
    } finally {
      setBusyKey(null);
    }
  };

  if (!allowed) {
    return (
      <main className="page stack">
        <p role="status">
          {loading
            ? "Checking access..."
            : error ||
              "Only administrators can manage this workspace. Ask your administrator for help with speech models or storage."}
        </p>
        <Link to="/app" className="btn-secondary">
          Back to dashboard
        </Link>
      </main>
    );
  }

  return (
    <div className="min-h-screen bg-bg text-fg p-6">
      <div className="page" style={{ margin: "0 auto" }}>
        <PageHeader
          title="Admin Panel"
          subtitle="Manage accounts, server storage, and local speech models."
          actions={
            <div className="row">
              <button
                type="button"
                onClick={() => void loadAdminData()}
                disabled={loading || refreshing}
                className="btn-secondary"
              >
                Refresh
              </button>
              <Link to="/app" className="btn-primary">
                Back to App
              </Link>
            </div>
          }
        />

        {error && (
          <div
            className="notice error"
            role="alert"
            style={{ maxWidth: "none" }}
          >
            {error}
          </div>
        )}

        {notice && (
          <div className="notice ok" role="status" style={{ maxWidth: "none" }}>
            {notice}
          </div>
        )}

        {/* Overview Stats */}
        {Object.keys(stats).length > 0 && (
          <section className="grid grid-cols-2 sm:grid-cols-4 gap-4">
            {Object.entries(stats).map(([k, v]) => (
              <div key={k} className="card" style={{ padding: "var(--s4)" }}>
                <p className="text-xs text-fg-secondary uppercase tracking-wider">
                  {k.replace(/_/g, " ")}
                </p>
                <p className="text-xl font-bold text-fg mt-1">{String(v)}</p>
              </div>
            ))}
          </section>
        )}

        {/* Users Section */}
        <section className="card stack">
          <h2 className="card-title">Accounts</h2>

          {loading ? (
            <p className="muted small">Loading users…</p>
          ) : users.length === 0 ? (
            <p className="muted small">No user records found.</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse text-sm">
                <thead>
                  <tr className="border-b border-line text-xs text-fg-secondary">
                    <th className="py-2.5 pr-4">User</th>
                    <th className="py-2.5 px-4">Role</th>
                    <th className="py-2.5 px-4">Status</th>
                    <th className="py-2.5 pl-4 text-right">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {users.map((u) => (
                    <tr key={u.id}>
                      <td className="py-3 pr-4">
                        <div className="font-medium text-fg">{u.email}</div>
                        <div className="text-xs text-fg-secondary">
                          {u.name ? `${u.name} • ` : ""}
                          {u.id}
                        </div>
                      </td>
                      <td className="py-3 px-4 text-xs text-fg-secondary">
                        {u.is_admin ? "Admin" : "Member"}
                      </td>
                      <td className="py-3 px-4 text-xs">
                        <span
                          className={`chip ${u.disabled ? "" : "ok"}`}
                          style={
                            u.disabled
                              ? {
                                  color: "var(--danger-text-small)",
                                  borderColor: "var(--danger)",
                                }
                              : undefined
                          }
                        >
                          {u.disabled ? "Disabled" : "Active"}
                        </span>
                      </td>
                      <td className="py-3 pl-4 text-right">
                        <div className="inline-flex flex-wrap items-center justify-end gap-2">
                          <button
                            type="button"
                            disabled={busyKey === `disable:${u.id}`}
                            onClick={() => void handleToggleDisabled(u)}
                            className="btn-secondary"
                            style={{
                              padding: "var(--s1) var(--s3)",
                              fontSize: "var(--text-xs)",
                            }}
                          >
                            {u.disabled ? "Enable" : "Disable"}
                          </button>
                          <input
                            type="text"
                            aria-label={`Confirm email for ${u.email}`}
                            placeholder="Type email to delete"
                            value={deleteConfirmEmail[u.id] ?? ""}
                            onChange={(e) =>
                              setDeleteConfirmEmail((prev) => ({
                                ...prev,
                                [u.id]: e.target.value,
                              }))
                            }
                            className="input"
                            style={{
                              width: "160px",
                              padding: "var(--s1) var(--s2)",
                              fontSize: "var(--text-xs)",
                            }}
                          />
                          <button
                            type="button"
                            disabled={busyKey === `delete:${u.id}`}
                            onClick={() => void handleDeleteUser(u)}
                            className="btn-danger"
                            style={{
                              padding: "var(--s1) var(--s3)",
                              fontSize: "var(--text-xs)",
                            }}
                          >
                            Delete
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        {/* Storage & Speech Models Grid */}
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <section className="card stack">
            <h2 className="card-title">Storage</h2>
            {storageInfo ? (
              <div className="stack tight small secondary">
                <p>
                  <span>Data Folder: </span>
                  <span
                    className="mono tiny"
                    style={{ color: "var(--text-primary)" }}
                  >
                    {storageInfo.path || "Default"}
                  </span>
                </p>
                {typeof storageInfo.used_gb === "number" && (
                  <p>
                    <span>Used: </span>
                    {storageInfo.used_gb.toFixed(2)} GB
                  </p>
                )}
                {typeof storageInfo.free_gb === "number" && (
                  <p>
                    <span>Free: </span>
                    {storageInfo.free_gb.toFixed(2)} GB
                  </p>
                )}
              </div>
            ) : (
              <p className="muted small">Storage details unavailable.</p>
            )}
          </section>

          <section className="card stack">
            <h2 className="card-title">Speech Models</h2>
            {speechModels.length === 0 ? (
              <p className="muted small">No speech models reported.</p>
            ) : (
              <div className="stack tight">
                {speechModels.map((m) => {
                  const isInstalled = m.state === "installed";
                  const isDownloading = m.state === "downloading";

                  return (
                    <div
                      key={m.lang}
                      className="flex items-center justify-between gap-3 bg-bg border border-line rounded-lg px-4 py-2.5 text-sm"
                    >
                      <div>
                        <span className="font-medium text-fg uppercase">
                          {m.lang}
                        </span>
                        <span className="text-xs text-fg-muted ml-2">
                          {m.size_mb} MB •{" "}
                          {isInstalled
                            ? "Installed"
                            : isDownloading
                              ? "Downloading…"
                              : "Not installed"}
                        </span>
                      </div>
                      <div className="flex items-center gap-2">
                        {isInstalled ? (
                          <button
                            type="button"
                            disabled={busyKey === `uninstall:${m.lang}`}
                            onClick={() => void handleUninstallSpeech(m.lang)}
                            className="btn-secondary"
                            style={{
                              padding: "var(--s1) var(--s3)",
                              fontSize: "var(--text-xs)",
                            }}
                          >
                            Remove
                          </button>
                        ) : isDownloading ? (
                          <button
                            type="button"
                            disabled
                            className="btn-secondary"
                            style={{
                              padding: "var(--s1) var(--s3)",
                              fontSize: "var(--text-xs)",
                            }}
                          >
                            Downloading…
                          </button>
                        ) : (
                          <button
                            type="button"
                            disabled={busyKey === `install:${m.lang}`}
                            onClick={() => void handleInstallSpeech(m.lang)}
                            className="btn-primary"
                            style={{
                              padding: "var(--s1) var(--s3)",
                              fontSize: "var(--text-xs)",
                            }}
                          >
                            Install
                          </button>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}

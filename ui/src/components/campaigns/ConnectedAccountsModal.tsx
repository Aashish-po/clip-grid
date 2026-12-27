/* Connected accounts modal for linking campaign networks and verifying handles via bio code. */

import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { Check, Copy, Link2, Trash2, X } from "lucide-react";
import {
  deleteConnectedAccount,
  getConnectedAccounts,
  linkConnectedAccount,
  sourceLabel,
  verifyConnectedAccount,
  type ConnectedAccount,
} from "../../api/campaigns";

interface ConnectedAccountsModalProps {
  onClose: () => void;
}

const PROVIDERS = [
  "contentrewards",
  "whop",
  "youtube",
  "twitch",
  "tiktok",
  "instagram",
  "x",
] as const;

export default function ConnectedAccountsModal({
  onClose,
}: ConnectedAccountsModalProps) {
  const [accounts, setAccounts] = useState<ConnectedAccount[]>([]);
  const [loading, setLoading] = useState(true);
  const [provider, setProvider] = useState<string>("contentrewards");
  const [handle, setHandle] = useState("");
  const [webhookSecret, setWebhookSecret] = useState("");
  const [busy, setBusy] = useState(false);
  const [copiedId, setCopiedId] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    void getConnectedAccounts(controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) setAccounts(res.accounts || []);
      })
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) {
          setError(
            reason instanceof Error
              ? reason.message
              : "Couldn't load connected accounts.",
          );
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, []);

  const handleLink = async (event: FormEvent) => {
    event.preventDefault();
    if (!handle.trim()) return;
    setBusy(true);
    setError("");
    try {
      const saved = await linkConnectedAccount({
        provider,
        external_user_id: handle.trim(),
        handle: handle.trim(),
        webhook_secret: webhookSecret.trim() || undefined,
      });
      setAccounts((prev) => [
        saved,
        ...prev.filter((item) => item.id !== saved.id),
      ]);
      setHandle("");
      setWebhookSecret("");
    } catch (reason) {
      setError(
        reason instanceof Error
          ? reason.message
          : "Couldn't link that account.",
      );
    } finally {
      setBusy(false);
    }
  };

  const handleCopyCode = async (account: ConnectedAccount) => {
    try {
      await navigator.clipboard.writeText(account.verification_code);
      setCopiedId(account.id);
      window.setTimeout(() => setCopiedId(""), 2000);
    } catch {
      setCopiedId("");
    }
  };

  const handleVerify = async (account: ConnectedAccount) => {
    setBusy(true);
    setError("");
    try {
      const updated = await verifyConnectedAccount(account.id, {
        code: account.verification_code,
        confirmed: true,
      });
      setAccounts((prev) =>
        prev.map((item) => (item.id === updated.id ? updated : item)),
      );
    } catch (reason) {
      setError(
        reason instanceof Error
          ? reason.message
          : "Couldn't verify that account.",
      );
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async (accountId: string) => {
    setBusy(true);
    setError("");
    try {
      await deleteConnectedAccount(accountId);
      setAccounts((prev) => prev.filter((item) => item.id !== accountId));
    } catch (reason) {
      setError(
        reason instanceof Error
          ? reason.message
          : "Couldn't remove that account.",
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="campaign-overlay"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !busy) onClose();
      }}
    >
      <section
        className="campaign-editor"
        role="dialog"
        aria-modal="true"
        aria-labelledby="connected-accounts-title"
      >
        <header className="campaign-drawer-head">
          <h2 id="connected-accounts-title">
            <Link2 size={16} aria-hidden="true" /> Connected accounts
          </h2>
          <button
            type="button"
            className="campaign-dismiss"
            aria-label="Close connected accounts"
            onClick={onClose}
          >
            <X size={18} />
          </button>
        </header>

        <form onSubmit={(event) => void handleLink(event)}>
          <div className="campaign-number-row">
            <label className="campaign-field">
              <span>Platform</span>
              <select
                className="input"
                value={provider}
                onChange={(event) => setProvider(event.target.value)}
              >
                {PROVIDERS.map((p) => (
                  <option key={p} value={p}>
                    {sourceLabel(p)}
                  </option>
                ))}
              </select>
            </label>
            <label className="campaign-field">
              <span>Handle or account ID</span>
              <input
                className="input"
                required
                value={handle}
                onChange={(event) => setHandle(event.target.value)}
                placeholder="@yourhandle"
              />
            </label>
          </div>
          <label className="campaign-field">
            <span>Webhook secret (optional)</span>
            <input
              className="input"
              type="password"
              value={webhookSecret}
              onChange={(event) => setWebhookSecret(event.target.value)}
              placeholder="Leave blank to verify with a bio code"
            />
          </label>
          <button
            type="submit"
            className="btn-primary"
            disabled={busy || !handle.trim()}
          >
            {busy ? "Linking…" : "Link account"}
          </button>
        </form>

        {error && (
          <p className="campaign-form-error" role="alert">
            {error}
          </p>
        )}

        <div className="campaign-accounts-list">
          <h3>Linked accounts ({accounts.length})</h3>
          {loading ? (
            <p className="campaign-muted-note">Loading accounts…</p>
          ) : accounts.length === 0 ? (
            <p className="campaign-muted-note">
              No accounts linked yet. Add a platform handle above to start
              tracking webhooks or bio verification.
            </p>
          ) : (
            accounts.map((account) => (
              <article key={account.id} className="campaign-account-row">
                <div className="campaign-account-info">
                  <div>
                    <strong>{sourceLabel(account.provider)}</strong>{" "}
                    <span className="campaign-muted-note">
                      {account.handle || account.external_user_id}
                    </span>{" "}
                    <span
                      className={`campaign-status-pill status-${
                        account.status === "connected" ? "approved" : "ready"
                      }`}
                    >
                      {account.status === "connected" ? "Verified" : "Pending"}
                    </span>
                  </div>
                  {account.status !== "connected" && account.verification_code && (
                    <div className="campaign-account-verify">
                      <code>{account.verification_code}</code>
                      <button
                        type="button"
                        className="text-button"
                        onClick={() => void handleCopyCode(account)}
                      >
                        {copiedId === account.id ? (
                          <>
                            <Check size={12} aria-hidden="true" /> Copied
                          </>
                        ) : (
                          <>
                            <Copy size={12} aria-hidden="true" /> Copy bio code
                          </>
                        )}
                      </button>
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={busy}
                        onClick={() => void handleVerify(account)}
                      >
                        Verify
                      </button>
                    </div>
                  )}
                </div>
                <button
                  type="button"
                  className="campaign-dismiss"
                  aria-label={`Remove ${account.handle || account.provider}`}
                  disabled={busy}
                  onClick={() => void handleDelete(account.id)}
                >
                  <Trash2 size={14} aria-hidden="true" />
                </button>
              </article>
            ))
          )}
        </div>
      </section>
    </div>
  );
}

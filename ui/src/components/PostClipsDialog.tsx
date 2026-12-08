import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import Dialog from "./Dialog";
import { apiFetch } from "../lib/api";
import { fetchSchedule, type PublishingAccount } from "../lib/schedule";
import { clipKey, type ClipItem } from "../lib/clips";

interface PostClipsDialogProps {
  clips: ClipItem[];
  onCancel: () => void;
  onComplete: (
    successfulKeys: string[],
    summary: string,
    failures: string[],
  ) => void;
}

export default function PostClipsDialog({
  clips,
  onCancel,
  onComplete,
}: PostClipsDialogProps) {
  const navigate = useNavigate();
  const [accounts, setAccounts] = useState<PublishingAccount[]>([]);
  const [selectedAccountIds, setSelectedAccountIds] = useState<string[]>([]);
  const [loadingAccounts, setLoadingAccounts] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    void fetchSchedule(controller.signal, 1)
      .then((response) => setAccounts(response.capabilities.accounts))
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) {
          setError(reason instanceof Error ? reason.message : "Could not load publishing accounts.");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingAccounts(false);
      });
    return () => controller.abort();
  }, []);

  const toggleAccount = (id: string) => {
    setSelectedAccountIds((previous) =>
      previous.includes(id)
        ? previous.filter((selected) => selected !== id)
        : [...previous, id],
    );
    setError("");
  };

  const submit = async () => {
    if (submitting) return;
    if (availableAccounts.length === 0) {
      setError("Connect a publishing account in Settings before posting clips.");
      return;
    }
    if (selectedAccountIds.length === 0) {
      setError("Choose at least one publishing account.");
      return;
    }

    setSubmitting(true);
    setError("");
    const successfulKeys: string[] = [];
    const failures: string[] = [];
    let queuedCount = 0;
    let reviewCount = 0;

    for (const clip of clips) {
      try {
        const result = await apiFetch<{
          queuedCount: number;
          pendingReviewCount: number;
        }>(
          `/api/jobs/${encodeURIComponent(clip.jobId)}/clips/${encodeURIComponent(clip.clipId)}/post`,
          {
            method: "POST",
            body: JSON.stringify({
              accountIds: selectedAccountIds,
              expectedClipVersion: clip.clipVersion,
            }),
          },
        );
        successfulKeys.push(clipKey(clip.jobId, clip.clipId));
        queuedCount += result.queuedCount;
        reviewCount += result.pendingReviewCount;
      } catch (reason: unknown) {
        failures.push(
          `${clip.title || "Clip"}: ${reason instanceof Error ? reason.message : "Could not queue this clip."}`,
        );
      }
    }

    const messages = [
      queuedCount ? `${queuedCount} delivery${queuedCount === 1 ? "" : "ies"} queued.` : "",
      reviewCount ? `${reviewCount} delivery${reviewCount === 1 ? "" : "ies"} need review.` : "",
    ].filter(Boolean);
    onComplete(
      successfulKeys,
      messages.join(" ") || "No clips were queued.",
      failures,
    );
    setSubmitting(false);
  };

  const availableAccounts = accounts.filter((account) => account.publishingAvailable);

  return (
    <Dialog
      title={clips.length === 1 ? "Queue clip for posting" : `Queue ${clips.length} clips`}
      description="Choose the publishing accounts. ClipGrid will apply your posting rules before each delivery is queued."
      cancelLabel="Cancel"
      confirmLabel="Queue clips"
      busy={submitting}
      confirmDisabled={availableAccounts.length === 0}
      onCancel={onCancel}
      onConfirm={() => void submit()}
    >
      {loadingAccounts ? (
        <p role="status" className="muted">Loading publishing accounts…</p>
      ) : accounts.length === 0 ? (
        <p className="muted">
          Connect a publishing account in{" "}
          <a
            onClick={(e) => {
              e.preventDefault();
              navigate("/app/settings");
            }}
            className="text-primary-400 hover:text-primary-500 underline underline-offset-4"
          >
            Settings
          </a>{" "}
          before posting clips.
        </p>
      ) : (
        <fieldset className="stack tight" disabled={submitting}>
          <legend className="small font-medium">Publishing accounts</legend>
          {accounts.map((account) => (
            <label key={account.id} className="row gap-2">
              <input
                type="checkbox"
                checked={selectedAccountIds.includes(account.id)}
                disabled={!account.publishingAvailable || submitting}
                onChange={() => toggleAccount(account.id)}
              />
              <span>
                {account.displayName} <span className="muted">({account.platform})</span>
                {!account.publishingAvailable && account.reason && (
                  <span className="block small muted">{account.reason}</span>
                )}
              </span>
            </label>
          ))}
          {availableAccounts.length === 0 && (
            <p className="small text-danger">No connected accounts are ready to publish.</p>
          )}
        </fieldset>
      )}
      {error && <p className="small text-danger" role="alert">{error}</p>}
    </Dialog>
  );
}

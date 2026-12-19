import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import Dialog from "./Dialog";
import { apiFetch } from "../lib/api";
import { fetchSchedule, type ScheduleCapabilities } from "../lib/schedule";
import PublishingAccounts from "./PublishingAccounts";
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
  const [capabilities, setCapabilities] = useState<ScheduleCapabilities>({
    accounts: [],
    platforms: [],
  });
  const [selectedAccountIds, setSelectedAccountIds] = useState<string[]>([]);
  const [loadingAccounts, setLoadingAccounts] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    void fetchSchedule(controller.signal, 1)
      .then((response) => setCapabilities(response.capabilities))
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) {
          setError(
            reason instanceof Error
              ? reason.message
              : "Could not load publishing accounts.",
          );
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingAccounts(false);
      });
    return () => controller.abort();
  }, []);

  const submit = async () => {
    if (submitting || !clips.length) return;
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
      queuedCount
        ? `${queuedCount} ${queuedCount === 1 ? "delivery" : "deliveries"} queued.`
        : "",
      reviewCount
        ? `${reviewCount} ${reviewCount === 1 ? "delivery needs" : "deliveries need"} review.`
        : "",
    ].filter(Boolean);
    onComplete(
      successfulKeys,
      messages.join(" ") || "No clips were queued.",
      failures,
    );
    setSubmitting(false);
  };

  return (
    <Dialog
      title={
        clips.length === 1
          ? "Queue clip for posting"
          : `Queue ${clips.length} clips`
      }
      description="Choose the publishing accounts. ClipGrid will apply your posting rules before each delivery is queued."
      cancelLabel="Cancel"
      confirmLabel="Queue clips"
      busy={submitting}
      confirmDisabled={!clips.length || !selectedAccountIds.length}
      onCancel={onCancel}
      onConfirm={() => void submit()}
    >
      {loadingAccounts ? (
        <p role="status" className="muted">
          Loading publishing accounts…
        </p>
      ) : capabilities.accounts.length === 0 ? (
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
        <PublishingAccounts
          capabilities={capabilities}
          selected={selectedAccountIds}
          clipCount={clips.length}
          disabled={submitting}
          onChange={setSelectedAccountIds}
        />
      )}
      {error && (
        <p className="small text-danger" role="alert">
          {error}
        </p>
      )}
    </Dialog>
  );
}

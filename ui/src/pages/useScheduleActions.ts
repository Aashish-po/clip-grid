import { useMemo, useState } from "react";
import { ApiError, apiFetch } from "../lib/api";
import {
  approveSchedule,
  cancelSchedule,
  localDatetimeToISO,
  rescheduleDelivery,
  type Delivery,
  type ScheduleCapabilities,
} from "../lib/schedule";
import { queueClips } from "./queueClips";
import type { SchedulerJob, SchedulerCreator } from "./useScheduleData";

function defaultScheduleTime() {
  return dateTimeInput(null);
}

export function displayDate(value: string | null): string {
  if (!value) return "Needs review";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? value
    : date.toLocaleString(undefined, {
        weekday: "short",
        month: "short",
        day: "numeric",
        hour: "numeric",
        minute: "2-digit",
      });
}

function dateTimeInput(value: string | null): string {
  const date = value ? new Date(value) : new Date(Date.now() + 60 * 60 * 1000);
  if (Number.isNaN(date.getTime())) return defaultScheduleTime();
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}T${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
}

export function useScheduleActions(
  jobs: SchedulerJob[],
  creators: SchedulerCreator[] | null,
  capabilities: ScheduleCapabilities,
  refresh: () => void,
) {
  const [actionError, setActionError] = useState("");
  const [statusMessage, setStatusMessage] = useState("");
  const [showDialog, setShowDialog] = useState(false);
  const [rescheduling, setRescheduling] = useState<Delivery | null>(null);
  const [selection, setSelection] = useState<string[]>([]);
  const [postNow, setPostNow] = useState(false);
  const [clipSearch, setClipSearch] = useState("");
  const [checkedIds, setAccountIds] = useState<string[]>([]);
  const [scheduledFor, setScheduledFor] = useState(defaultScheduleTime);
  const [actionLoading, setActionLoading] = useState<string | null>(null);
  const accountIds = checkedIds.filter((id) => capabilities.accounts.some(
    (account) => account.id === id && account.publishingAvailable,
  ));

  const readyClips = useMemo(
    () =>
      jobs.flatMap((job) =>
        (job.clips ?? [])
          .filter((clip) => clip.id && clip.status === "done" && !clip.rejected)
          .map((clip) => ({
            ...clip,
            key: JSON.stringify([job.id, clip.id]),
            jobId: job.id,
            jobTitle: job.title || job.id,
          })),
      ),
    [jobs],
  );
  const selectedClips = readyClips.filter((clip) =>
    selection.includes(clip.key),
  );
  const belowMinimumClips = useMemo(() => {
    // Never apply a fallback rejection threshold when creator settings failed to load.
    if (!creators) return [];
    const creatorThresholds = new Map(
      creators.map((creator) => [creator.id, creator.post_min_score ?? 75]),
    );
    return jobs.flatMap((job) => {
      const threshold = creatorThresholds.get(job.creator ?? "") ?? 75;
      return (job.clips ?? [])
        .filter(
          (clip) =>
            clip.id &&
            clip.status === "done" &&
            !clip.rejected &&
            Number(clip.score ?? 0) < threshold,
        )
        .map((clip) => ({
          jobId: job.id,
          clipId: clip.id,
          title: clip.title || clip.hook || clip.id,
        }));
    });
  }, [creators, jobs]);

  const openDialog = () => {
    setClipSearch("");
    setStatusMessage("");
    setRescheduling(null);
    setSelection([]);
    setPostNow(false);
    setAccountIds([]);
    setScheduledFor(defaultScheduleTime());
    setActionError("");
    setShowDialog(true);
  };

  const openRescheduleDialog = (item: Delivery) => {
    setRescheduling(item);
    setScheduledFor(dateTimeInput(item.scheduledFor));
    setActionError("");
    setShowDialog(true);
  };

  const submitSchedule = async () => {
    if (!rescheduling && (!selectedClips.length || !accountIds.length)) {
      setActionError(
        "Choose a ready clip and at least one publishing account.",
      );
      return;
    }
    setActionLoading(rescheduling ? "reschedule" : "create");
    setActionError("");
    setStatusMessage("");
    try {
      if (rescheduling) {
        await rescheduleDelivery(
          rescheduling.id,
          localDatetimeToISO(scheduledFor),
        );
        setStatusMessage("Delivery rescheduled.");
        setShowDialog(false);
        setRescheduling(null);
        refresh();
        return;
      }
      const time = postNow ? "" : localDatetimeToISO(scheduledFor);
      const { results, failures } = await queueClips(selectedClips, accountIds, time);
      const existing = results.filter((item) => item.replayed).length;
      const review = results.filter(
        (item) => item.state === "pending_review",
      ).length;
      const adjusted = results.find(
        (item) =>
          !item.replayed &&
          item.scheduledFor &&
          Date.parse(item.scheduledFor) >
            (time ? Date.parse(time) : Date.now()) + 60000,
      );
      const added = results.length - existing;
      setStatusMessage(
        [
          `${added} new ${added === 1 ? "delivery" : "deliveries"}.`,
          existing && `${existing} already in Scheduler.`,
          review && `${review} need review.`,
          adjusted &&
            `Posting rules delayed a delivery until ${displayDate(adjusted.scheduledFor)}.`,
        ]
          .filter(Boolean)
          .join(" "),
      );
      setSelection([...failures.keys()]);
      setClipSearch("");
      setActionError([...failures.values()].join(" "));
      setShowDialog(failures.size > 0);
      refresh();
    } catch (reason: unknown) {
      setActionError(
        reason instanceof Error
          ? reason.message
          : "Could not create the schedule.",
      );
    } finally {
      setActionLoading(null);
    }
  };

  const approveItem = async (item: Delivery) => {
    setActionLoading(`approve:${item.id}`);
    setActionError("");
    setStatusMessage("");
    try {
      try {
        await approveSchedule(item.id);
      } catch (reason: unknown) {
        const isLowScoreBlock =
          reason instanceof ApiError &&
          (reason.code === "LOW_SCORE_CONFIRMATION_REQUIRED" ||
            (reason.code === "POLICY_BLOCKED" &&
              typeof reason.meta === "object" &&
              reason.meta !== null &&
              "reason" in reason.meta &&
              reason.meta.reason === "score below minimum"));
        if (!isLowScoreBlock) {
          throw reason;
        }
        if (
          !window.confirm(
            "This clip is below the minimum score. Do you want to post it anyway?",
          )
        ) {
          setStatusMessage("Delivery was not approved.");
          return;
        }
        await approveSchedule(item.id, true);
      }
      setStatusMessage("Delivery approved and queued.");
      refresh();
    } catch (reason: unknown) {
      setActionError(
        reason instanceof Error
          ? reason.message
          : "Could not approve this delivery.",
      );
    } finally {
      setActionLoading(null);
    }
  };

  const cancelItem = async (item: Delivery) => {
    setActionLoading(item.id);
    setActionError("");
    setStatusMessage("");
    try {
      await cancelSchedule(item.id);
      setStatusMessage("Scheduled delivery cancelled.");
      refresh();
    } catch (reason: unknown) {
      setActionError(
        reason instanceof Error
          ? reason.message
          : "Could not cancel this delivery.",
      );
    } finally {
      setActionLoading(null);
    }
  };

  const deleteClip = async (item: Delivery) => {
    if (
      !window.confirm(
        `Permanently delete ${item.clipId} from the Library and remove it from review for all accounts? The original video will stay.`,
      )
    ) {
      return;
    }
    setActionLoading(`delete:${item.id}`);
    setActionError("");
    setStatusMessage("");
    try {
      await apiFetch(
        `/api/jobs/${encodeURIComponent(item.jobId)}/clips/${encodeURIComponent(item.clipId)}`,
        { method: "DELETE" },
      );
      setStatusMessage(
        "Clip deleted from the Library and removed from review.",
      );
      refresh();
    } catch (reason: unknown) {
      setActionError(
        reason instanceof Error
          ? reason.message
          : "Could not delete this clip.",
      );
    } finally {
      setActionLoading(null);
    }
  };

  const rejectBelowMinimum = async () => {
    if (!belowMinimumClips.length || actionLoading) return;
    const confirmed = window.confirm(
      `Reject ${belowMinimumClips.length} clip${belowMinimumClips.length === 1 ? "" : "s"} below the minimum score? Clips scoring at or above their creator's minimum will not be changed.`,
    );
    if (!confirmed) return;

    setActionLoading("reject-below-minimum");
    setActionError("");
    setStatusMessage("");
    let rejectedCount = 0;
    const failures: string[] = [];
    for (const clip of belowMinimumClips) {
      try {
        await apiFetch(
          `/api/jobs/${encodeURIComponent(clip.jobId)}/clips/${encodeURIComponent(clip.clipId)}/reject`,
          {
            method: "POST",
            body: JSON.stringify({}),
          },
        );
        rejectedCount += 1;
      } catch (reason: unknown) {
        failures.push(
          `${clip.title}: ${reason instanceof Error ? reason.message : "Could not reject this clip."}`,
        );
      }
    }
    setStatusMessage(
      `Rejected ${rejectedCount} below-minimum clip${rejectedCount === 1 ? "" : "s"}.`,
    );
    if (failures.length) {
      setActionError(failures.join(" "));
    }
    refresh();
    setActionLoading(null);
  };

  const clipQuery = clipSearch.trim().toLowerCase();
  const choices = readyClips.filter((clip) =>
    `${clip.title ?? ""} ${clip.hook ?? ""} ${clip.jobTitle} ${clip.id}`
      .toLowerCase()
      .includes(clipQuery),
  );
  return {
    readyClips, belowMinimumClips, selectedClips, choices,
    actionLoading, actionError, statusMessage, showDialog, rescheduling,
    openDialog, openRescheduleDialog,
    closeDialog: () => {
      setShowDialog(false);
      setRescheduling(null);
    },
    approveItem, cancelItem, deleteClip, rejectBelowMinimum, submitSchedule,
    clipSearch, setClipSearch, selection, setSelection, postNow, setPostNow,
    accountIds, setAccountIds, scheduledFor, setScheduledFor,
  };
}

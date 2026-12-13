import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, apiFetch } from "../lib/api";
import {
  approveSchedule,
  cancelSchedule,
  createSchedule,
  fetchSchedule,
  localDatetimeToISO,
  rescheduleDelivery,
  type Delivery,
  type PublishingAccount,
} from "../lib/schedule";
import Dialog from "../components/Dialog";
import { EmptyState, PageHeader } from "../components/ui";

interface SchedulerClip {
  id: string;
  title?: string;
  hook?: string;
  status?: string;
  rejected?: boolean;
  version?: number;
  score?: number;
}

interface SchedulerJob {
  id: string;
  title?: string;
  creator?: string | null;
  clips?: SchedulerClip[];
}

interface SchedulerCreator {
  id: string;
  post_min_score?: number;
}

type DeliveryView = "list" | "grouped";

function defaultScheduleTime(): string {
  const date = new Date(Date.now() + 60 * 60 * 1000);
  date.setSeconds(0, 0);
  const datePart = [
    date.getFullYear(),
    String(date.getMonth() + 1).padStart(2, "0"),
    String(date.getDate()).padStart(2, "0"),
  ].join("-");
  return `${datePart}T${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
}

function displayDate(value: string | null): string {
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

const STATE_LABELS: Record<Delivery["state"], string> = {
  pending_review: "Needs review",
  scheduled: "Scheduled",
  uploading: "Uploading",
  processing: "Processing",
  published: "Published",
  failed: "Failed",
  retry_wait: "Waiting to retry",
  cancelled: "Cancelled",
  deleted: "Deleted",
};

export default function SchedulerPage() {
  const [items, setItems] = useState<Delivery[]>([]);
  const [accounts, setAccounts] = useState<PublishingAccount[]>([]);
  const [jobs, setJobs] = useState<SchedulerJob[]>([]);
  const [creators, setCreators] = useState<SchedulerCreator[]>([]);
  const [deliveryView, setDeliveryView] = useState<DeliveryView>("list");
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [actionError, setActionError] = useState("");
  const [statusMessage, setStatusMessage] = useState("");
  const [showDialog, setShowDialog] = useState(false);
  const [rescheduling, setRescheduling] = useState<Delivery | null>(null);
  const [jobId, setJobId] = useState("");
  const [clipId, setClipId] = useState("");
  const [accountIds, setAccountIds] = useState<string[]>([]);
  const [scheduledFor, setScheduledFor] = useState(defaultScheduleTime);
  const [actionLoading, setActionLoading] = useState<string | null>(null);

  const loadData = useCallback(async (signal?: AbortSignal) => {
    try {
      const [firstPage, currentJobs, currentCreators] = await Promise.all([
        fetchSchedule(signal, 200),
        apiFetch<SchedulerJob[]>("/api/jobs", { signal }),
        apiFetch<SchedulerCreator[]>("/api/creators", { signal }),
      ]);
      const deliveries = [...firstPage.items];
      let nextCursor = firstPage.nextCursor;
      while (nextCursor) {
        const page = await fetchSchedule(signal, 200, nextCursor);
        deliveries.push(...page.items);
        nextCursor = page.nextCursor;
      }
      setItems(deliveries);
      setAccounts(firstPage.capabilities.accounts);
      setJobs(currentJobs);
      setCreators(currentCreators);
      setLoadError("");
    } catch (reason: unknown) {
      if (!signal?.aborted) {
        setLoadError(
          reason instanceof Error
            ? reason.message
            : "Could not load the schedule.",
        );
      }
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    (async () => {
      await loadData(controller.signal);
    })();
    const timer = window.setInterval(() => void loadData(), 15000);
    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, [loadData]);

  const readyClips = useMemo(
    () =>
      jobs.flatMap((job) =>
        (job.clips ?? [])
          .filter((clip) => clip.id && clip.status === "done" && !clip.rejected)
          .map((clip) => ({
            ...clip,
            jobId: job.id,
            jobTitle: job.title || job.id,
          })),
      ),
    [jobs],
  );
  const selectedClip = readyClips.find(
    (clip) => clip.jobId === jobId && clip.id === clipId,
  );
  const availableAccounts = accounts.filter(
    (account) => account.publishingAvailable,
  );
  const belowMinimumClips = useMemo(() => {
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
    const first = readyClips[0];
    setRescheduling(null);
    setJobId(first?.jobId ?? "");
    setClipId(first?.id ?? "");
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
    if (!rescheduling && (!selectedClip || !accountIds.length)) {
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
        await loadData();
        return;
      }
      if (!selectedClip || !accountIds.length) {
        throw new Error(
          "Choose a ready clip and at least one publishing account.",
        );
      }
      const response = await createSchedule({
        jobId,
        clipId,
        expectedClipVersion: selectedClip.version ?? 0,
        accountIds,
        scheduledFor: localDatetimeToISO(scheduledFor),
      });
      const effectiveTime = response.items[0]?.scheduledFor;
      const selectedTime = new Date(scheduledFor).getTime();
      const effectiveTimestamp = effectiveTime
        ? new Date(effectiveTime).getTime()
        : NaN;
      setStatusMessage(
        Number.isFinite(effectiveTimestamp) &&
          Math.abs(effectiveTimestamp - selectedTime) > 60_000
          ? `Scheduled for ${displayDate(effectiveTime)}. Posting rules adjusted the requested time.`
          : `Added ${response.createdCount} delivery${response.createdCount === 1 ? "" : "ies"} to the Scheduler.`,
      );
      setShowDialog(false);
      await loadData();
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
      await loadData();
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
      await loadData();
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
      await loadData();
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
    await loadData();
    setActionLoading(null);
  };

  const sortedItems = [...items].sort((a, b) => {
    if (!a.scheduledFor) return b.scheduledFor ? 1 : a.id.localeCompare(b.id);
    if (!b.scheduledFor) return -1;
    return a.scheduledFor.localeCompare(b.scheduledFor);
  });
  const groupedItems = sortedItems.reduce<Record<string, Delivery[]>>(
    (groups, item) => {
      (groups[item.state] ??= []).push(item);
      return groups;
    },
    {},
  );
  const deliveryGroups =
    deliveryView === "list"
      ? [{ heading: "All deliveries", deliveries: sortedItems }]
      : Object.entries(groupedItems).map(([state, deliveries]) => ({
          heading: STATE_LABELS[state as Delivery["state"]] || state,
          deliveries,
        }));

  return (
    <div className="page">
      <PageHeader
        title="Scheduler"
        subtitle="Choose a clip, destination, and time. Posting rules still apply."
        actions={
          <div className="row gap-2">
            <button
              type="button"
              className="btn-secondary"
              disabled={!belowMinimumClips.length || actionLoading !== null}
              onClick={() => void rejectBelowMinimum()}
            >
              {actionLoading === "reject-below-minimum"
                ? "Rejecting…"
                : `Reject below minimum (${belowMinimumClips.length})`}
            </button>
            <button type="button" className="btn-primary" onClick={openDialog}>
              Schedule a clip
            </button>
          </div>
        }
      />

      {actionError && !showDialog && (
        <div className="notice error" role="alert">
          {actionError}
        </div>
      )}
      {statusMessage && (
        <div className="notice ok" role="status">
          {statusMessage}
        </div>
      )}
      {loadError && (
        <div className="notice error" role="alert">
          <p>
            {items.length
              ? `Could not refresh the schedule: ${loadError}`
              : `Could not load the schedule: ${loadError}`}
          </p>
          <button
            type="button"
            className="btn-secondary mt-2"
            onClick={() => {
              setLoading(true);
              void loadData();
            }}
          >
            Retry
          </button>
        </div>
      )}

      <section className="card stack">
        <div className="row-between gap-3">
          <div>
            <h2 className="card-title">Deliveries</h2>
            <p className="small muted">
              {items.length} deliveries · {belowMinimumClips.length} clips below
              minimum
            </p>
          </div>
          <div className="row gap-1" role="group" aria-label="Delivery layout">
            <button
              type="button"
              className={
                deliveryView === "list" ? "btn-primary" : "btn-secondary"
              }
              aria-pressed={deliveryView === "list"}
              onClick={() => setDeliveryView("list")}
            >
              List
            </button>
            <button
              type="button"
              className={
                deliveryView === "grouped" ? "btn-primary" : "btn-secondary"
              }
              aria-pressed={deliveryView === "grouped"}
              onClick={() => setDeliveryView("grouped")}
            >
              Group by status
            </button>
          </div>
        </div>
        {loading ? (
          <p className="muted" role="status">
            Loading scheduled deliveries…
          </p>
        ) : !items.length && !loadError ? (
          <EmptyState
            title="Nothing scheduled yet"
            action={
              <button
                type="button"
                className="btn-primary"
                onClick={openDialog}
              >
                Schedule a clip
              </button>
            }
          >
            Scheduled posts and their delivery status will appear here.
          </EmptyState>
        ) : (
          <div className="stack">
            {deliveryGroups.map(({ heading, deliveries }) => (
              <section key={heading} className="stack tight">
                {deliveryView === "grouped" && (
                  <h3 className="small font-medium">
                    {heading} · {deliveries.length}
                  </h3>
                )}
                {deliveries.map((item) => (
                  <article
                    key={item.id}
                    className="grid grid-cols-1 md:grid-cols-[minmax(0,1fr)_auto] items-center gap-3 border-b border-line-soft py-3"
                  >
                    <div className="min-w-0">
                      <p className="font-medium text-fg">
                        {item.platform}{" "}
                        <span className="muted">
                          ·{" "}
                          {jobs.find((job) => job.id === item.jobId)?.title ||
                            item.jobId}
                        </span>
                      </p>
                      <p className="small muted">
                        Clip {item.clipId} · Account{" "}
                        {accounts.find(
                          (account) => account.id === item.accountId,
                        )?.displayName || item.accountId}
                      </p>
                      <p className="small muted">
                        {displayDate(item.scheduledFor)} ·{" "}
                        {STATE_LABELS[item.state] || item.state}
                      </p>
                      {(item.state === "pending_review" ||
                        item.state === "failed") && (
                        <p className="small text-danger">
                          {item.decision.message}
                        </p>
                      )}
                    </div>
                    <div className="row gap-2">
                      {item.state === "pending_review" && (
                        <>
                          <button
                            type="button"
                            className="btn-primary"
                            disabled={actionLoading !== null}
                            onClick={() => void approveItem(item)}
                          >
                            {actionLoading === `approve:${item.id}`
                              ? "Approving…"
                              : "Approve"}
                          </button>
                          <button
                            type="button"
                            className="btn-secondary"
                            disabled={actionLoading !== null}
                            onClick={() => void deleteClip(item)}
                          >
                            {actionLoading === `delete:${item.id}`
                              ? "Deleting…"
                              : "Delete clip"}
                          </button>
                        </>
                      )}
                      {item.state === "scheduled" && (
                        <>
                          <button
                            type="button"
                            className="btn-secondary"
                            onClick={() => openRescheduleDialog(item)}
                          >
                            Reschedule
                          </button>
                          <button
                            type="button"
                            className="btn-secondary"
                            disabled={actionLoading === item.id}
                            onClick={() => void cancelItem(item)}
                          >
                            {actionLoading === item.id
                              ? "Cancelling…"
                              : "Cancel"}
                          </button>
                        </>
                      )}
                    </div>
                  </article>
                ))}
              </section>
            ))}
          </div>
        )}
      </section>

      {showDialog && (
        <Dialog
          title={rescheduling ? "Reschedule delivery" : "Schedule a clip"}
          description={
            rescheduling
              ? "Choose a new time in your local timezone. Posting rules still apply."
              : "Pick a ready clip, connected publishing accounts, and a time in your local timezone."
          }
          cancelLabel="Cancel"
          confirmLabel={rescheduling ? "Save time" : "Schedule"}
          busy={actionLoading === "create" || actionLoading === "reschedule"}
          onCancel={() => {
            setShowDialog(false);
            setRescheduling(null);
          }}
          onConfirm={() => void submitSchedule()}
        >
          {rescheduling ? (
            <div>
              <label htmlFor="schedule-time" className="block small mb-1">
                Local date and time
              </label>
              <input
                id="schedule-time"
                type="datetime-local"
                className="input"
                value={scheduledFor}
                onChange={(event) => setScheduledFor(event.target.value)}
                required
              />
            </div>
          ) : !readyClips.length ? (
            <p className="muted">There are no ready clips to schedule.</p>
          ) : (
            <>
              <div>
                <label htmlFor="schedule-clip" className="block small mb-1">
                  Ready clip
                </label>
                <select
                  id="schedule-clip"
                  className="input"
                  value={selectedClip ? JSON.stringify([jobId, clipId]) : ""}
                  onChange={(event) => {
                    const selected = readyClips.find(
                      (clip) =>
                        JSON.stringify([clip.jobId, clip.id]) ===
                        event.target.value,
                    );
                    if (selected) {
                      setJobId(selected.jobId);
                      setClipId(selected.id);
                    }
                  }}
                >
                  {readyClips.map((clip) => (
                    <option
                      key={`${clip.jobId}:${clip.id}`}
                      value={JSON.stringify([clip.jobId, clip.id])}
                    >
                      {clip.title || clip.hook || "Untitled clip"} ·{" "}
                      {clip.jobTitle}
                    </option>
                  ))}
                </select>
              </div>
              <fieldset className="stack tight">
                <legend className="small font-medium">
                  Publishing accounts
                </legend>
                {accounts.map((account) => (
                  <label key={account.id} className="row gap-2">
                    <input
                      type="checkbox"
                      checked={accountIds.includes(account.id)}
                      disabled={!account.publishingAvailable}
                      onChange={() =>
                        setAccountIds((previous) =>
                          previous.includes(account.id)
                            ? previous.filter((id) => id !== account.id)
                            : [...previous, account.id],
                        )
                      }
                    />
                    <span>
                      {account.displayName}{" "}
                      <span className="muted">({account.platform})</span>
                      {!account.publishingAvailable && account.reason && (
                        <span className="block small muted">
                          {account.reason}
                        </span>
                      )}
                    </span>
                  </label>
                ))}
                {!accounts.length && (
                  <p className="small muted">
                    Connect a publishing account in Settings first.
                  </p>
                )}
                {accounts.length > 0 && availableAccounts.length === 0 && (
                  <p className="small text-danger">
                    No connected accounts are ready to publish.
                  </p>
                )}
              </fieldset>
              <div>
                <label htmlFor="schedule-time" className="block small mb-1">
                  Local date and time
                </label>
                <input
                  id="schedule-time"
                  type="datetime-local"
                  className="input"
                  value={scheduledFor}
                  onChange={(event) => setScheduledFor(event.target.value)}
                  required
                />
              </div>
            </>
          )}
          {actionError && (
            <p className="small text-danger" role="alert">
              {actionError}
            </p>
          )}
        </Dialog>
      )}
    </div>
  );
}

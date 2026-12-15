/* Plan and monitor clip deliveries.

Creators can filter the queue, browse history and retry individual failures from
a batch. */

import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, apiFetch } from "../lib/api";
import { fetchSchedule, type Delivery, type ScheduleCapabilities, type ScheduleResponse } from "../lib/schedule";
import PublishingAccounts from "../components/PublishingAccounts";
import { accountNames } from "../components/publishingAccountNames";
import Dialog from "../components/Dialog";
import {
  CalendarClock,
  Film,
  List,
  ListTree,
  Plus,
  Search,
  Send,
} from "lucide-react";
import "../styles/scheduler.css";
import { EmptyState, PageHeader } from "../components/ui";

interface ScheduleCreateRequest {
  jobId: string;
  clipId: string;
  expectedClipVersion: number;
  accountIds: string[];
  scheduledFor: string;
}

function createSchedule(
  request: ScheduleCreateRequest,
): Promise<{ items: Delivery[]; createdCount: number; replayedCount: number }> {
  return apiFetch("/api/schedule", {
    method: "POST",
    body: JSON.stringify(request),
  });
}

function cancelSchedule(id: string): Promise<void> {
  return apiFetch<void>(`/api/schedule/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
}

function approveSchedule(
  id: string,
  allowBelowMinimum = false,
): Promise<Delivery> {
  return apiFetch<Delivery>(`/api/schedule/${encodeURIComponent(id)}/approve`, {
    method: "POST",
    body: JSON.stringify({ allowBelowMinimum }),
  });
}

function rescheduleDelivery(
  id: string,
  scheduledFor: string,
): Promise<Delivery> {
  return apiFetch<Delivery>(`/api/schedule/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify({ scheduledFor }),
  });
}

function localDatetimeToISO(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    throw new Error("Choose a valid date and time.");
  }
  const toLocalValue = (instant: Date) =>
    [
      instant.getFullYear(),
      String(instant.getMonth() + 1).padStart(2, "0"),
      String(instant.getDate()).padStart(2, "0"),
    ].join("-") +
    `T${String(instant.getHours()).padStart(2, "0")}:${String(instant.getMinutes()).padStart(2, "0")}`;
  const localValue = toLocalValue(date);
  if (localValue !== value) {
    throw new Error("That local time does not exist because the clocks change. Choose another time.");
  }
  for (let offset = 15; offset <= 180; offset += 15) {
    if (
      toLocalValue(new Date(date.getTime() - offset * 60_000)) === value ||
      toLocalValue(new Date(date.getTime() + offset * 60_000)) === value
    ) {
      throw new Error("That local time occurs twice because the clocks change. Choose another time.");
    }
  }
  return date.toISOString();
}

interface Clip {
  key: string;
  id: string;
  jobId: string;
  version?: number;
  title?: string;
  hook?: string;
}

type Outcome = { items: Delivery[] } | { error: string };
const batchSize = 20;

async function submit(clips: Clip[], accountIds: string[], time: string): Promise<Outcome[]> {
  const selection = clips.map(({ jobId, id, version }) => ({
    jobId, clipId: id, expectedClipVersion: version ?? 0,
  }));
  if (selection.length > 1) {
    const response = await apiFetch<{ outcomes: Outcome[] }>("/api/schedule/batch", {
      method: "POST",
      body: JSON.stringify({ clips: selection, accountIds, scheduledFor: time || null }),
    });
    return response.outcomes;
  }
  const clip = selection[0];
  if (time) return [await createSchedule({ ...clip, accountIds, scheduledFor: time })];
  const { deliveries } = await apiFetch<{ deliveries: Delivery[] }>(
    `/api/jobs/${encodeURIComponent(clip.jobId)}/clips/${encodeURIComponent(clip.clipId)}/post`,
    { method: "POST", body: JSON.stringify({ accountIds, expectedClipVersion: clip.expectedClipVersion }) },
  );
  return [{ items: deliveries }];
}

// oxlint-disable-next-line react/only-export-components -- Exported only for direct queueing tests in Scheduler.test.tsx.
export async function queueClips(clips: Clip[], accountIds: string[], time: string) {
  const results: Delivery[] = [];
  const failures = new Map<string, string>();
  for (let i = 0; i < clips.length; i += batchSize) {
    const batch = clips.slice(i, i + batchSize);
    let outcomes: Outcome[];
    try {
      outcomes = await submit(batch, accountIds, time);
    } catch (error) {
      const message = error instanceof Error ? error.message : "Check the schedule before retrying.";
      outcomes = batch.map(() => ({ error: message }));
    }
    batch.forEach((clip, index) => {
      const outcome = outcomes[index];
      if (outcome && "items" in outcome) results.push(...outcome.items);
      else failures.set(clip.key, [clip.title || clip.hook || clip.id,
        outcome?.error || "Check the schedule before retrying."].join(": "));
    });
  }
  return { results, failures };
}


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

// Schedule the next read only after the previous one settles. A new read
// function (filter, cursor or manual refresh) invalidates outstanding reads.
function useRefresh<T>(read: (signal: AbortSignal) => Promise<T>, ms: number) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let timer: number | undefined;
    let current: AbortController | undefined;
    let complete = false;
    function stop() {
      window.clearTimeout(timer);
      current?.abort();
    }
    async function start() {
      stop();
      if (document.hidden || (complete && !ms)) return;
      current = new AbortController();
      const { signal } = current;
      try {
        const result = await read(signal);
        if (!signal.aborted) {
          setData(result);
          setError("");
        }
      } catch (reason) {
        if (!signal.aborted) setError(reason instanceof Error ? reason.message : "Please try again.");
      } finally {
        if (!signal.aborted) {
          complete = true;
          if (ms) timer = window.setTimeout(start, ms);
        }
      }
    }
    document.addEventListener("visibilitychange", start);
    void start();
    return () => {
      document.removeEventListener("visibilitychange", start);
      stop();
    };
  }, [read, ms, revision]);
  return { data, error, reload: () => setRevision((n) => n + 1) };
}

const readJobs = (signal: AbortSignal) => apiFetch<SchedulerJob[]>("/api/jobs", { signal });
const readCreators = (signal: AbortSignal) => apiFetch<SchedulerCreator[]>("/api/creator-profiles", { signal });

function useScheduleData() {
  const jobs = useRefresh(readJobs, 60_000);
  const creators = useRefresh(readCreators, 300_000);
  const [request, setRequest] = useState<{ filter: string; previous?: ScheduleResponse }>({ filter: "" });
  const { filter, previous } = request;
  const readPage = useCallback(async (signal: AbortSignal) => {
    const result = await fetchSchedule(signal, 200, previous?.nextCursor ?? undefined, {
      view: "priority", state: filter,
    });
    if (!previous) return { ...result, filter, expanded: false };
    // A delivery can move across a page boundary between requests.
    const rows = new Map(previous.items.map((item) => [item.id, item]));
    for (const item of result.items) rows.set(item.id, item);
    return { ...result, filter, items: [...rows.values()], expanded: true };
  }, [filter, previous]);
  // Freeze the expanded list while browsing. Refreshing only its first page
  // could silently lose a delivery when rows move across a page boundary.
  const schedule = useRefresh(readPage, previous ? 0 : 15_000);
  const page = schedule.data?.filter === filter ? schedule.data : null;

  return {
    filter,
    setFilter: (state: string) => setRequest({ filter: state }),
    items: page?.items ?? [],
    counts: schedule.data?.counts,
    capabilities: schedule.data?.capabilities ?? { accounts: [], platforms: [] },
    jobs: jobs.data ?? [],
    creators: jobs.error || creators.error ? null : creators.data,
    jobsError: jobs.error,
    creatorsError: creators.error,
    retryJobs: jobs.reload,
    retryCreators: creators.reload,
    loadError: schedule.error,
    loading: !page && !schedule.error,
    loadingMore: previous === page && !schedule.error,
    expanded: page?.expanded || (!!previous && !!schedule.error),
    hasMore: !!page?.nextCursor,
    loadMore: () => {
      if (previous === page) schedule.reload();
      else if (page?.nextCursor) setRequest({ filter, previous: page });
    },
    retry: schedule.reload,
    refresh: () => {
      setRequest((current) => ({ filter: current.filter }));
      schedule.reload();
      jobs.reload();
    },
  };
}


function defaultScheduleTime() {
  return dateTimeInput(null);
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

function useScheduleActions(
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



type DeliveryView = "list" | "grouped";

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
  const [deliveryView, setDeliveryView] = useState<DeliveryView>("list");
  const [search, setSearch] = useState("");
  const {
    filter, setFilter, items, capabilities, jobs, creators, counts: totals, loading, loadError,
    jobsError, creatorsError, retryJobs, retryCreators,
    retry, refresh, expanded, hasMore, loadingMore, loadMore,
  } = useScheduleData();
  const {
    readyClips, belowMinimumClips, selectedClips, choices,
    actionLoading, actionError, statusMessage, showDialog, rescheduling,
    openDialog, openRescheduleDialog, closeDialog,
    approveItem, cancelItem, deleteClip, rejectBelowMinimum, submitSchedule,
    clipSearch, setClipSearch, selection, setSelection, postNow, setPostNow,
    accountIds, setAccountIds, scheduledFor, setScheduledFor,
  } = useScheduleActions(jobs, creators, capabilities, refresh);

  const titles = new Map(
    readyClips.map((clip) => [clip.key, clip.title || clip.hook || clip.id]),
  );
  const names = accountNames(capabilities.accounts);
  const platformNames = new Map(capabilities.platforms.map(({ id, label }) => [id, label]));
  const destination = (item: Delivery) =>
    `${names.get(item.accountId) || item.accountId} · ${platformNames.get(item.platform) || item.platform}`;
  const priority = {
    uploading: 0,
    processing: 0,
    pending_review: 1,
    failed: 1,
    scheduled: 2,
    retry_wait: 2,
    published: 3,
    cancelled: 4,
    deleted: 4,
  };
  const query = search.trim().toLowerCase();
  const titleFor = (item: Delivery) =>
    titles.get(JSON.stringify([item.jobId, item.clipId])) ||
    `Clip ${item.clipId}`;
  const matches = query
    ? items.filter((item) =>
        `${titleFor(item)} ${names.get(item.accountId) || item.accountId} ${item.platform}`
          .toLowerCase()
          .includes(query),
      )
    : items;
  const counts = totals ?? items.reduce<Record<string, number>>((result, item) => {
    result[item.state] = (result[item.state] ?? 0) + 1;
    return result;
  }, {});
  const total = Object.values(counts).reduce((sum, count) => sum + count, 0);
  const sortedItems = matches
    .filter((item) => !filter || item.state === filter)
    .sort((a, b) => {
      const difference = priority[a.state] - priority[b.state];
      if (difference) return difference;
      if (a.publishedAt && b.publishedAt)
        return b.publishedAt.localeCompare(a.publishedAt);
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
    <div className="page scheduler-page">
      <PageHeader
        title="Scheduler"
        subtitle={`Plan posts and review deliveries. Times shown in ${Intl.DateTimeFormat().resolvedOptions().timeZone.replaceAll("_", " ")}.`}
        actions={
          <div className="sch-actions">
            {belowMinimumClips.length > 0 && (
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
            )}
            <button
              type="button"
              className="btn-primary"
              disabled={!!actionLoading}
              onClick={openDialog}
            >
              <Plus size={17} aria-hidden /> Schedule clips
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
      {jobsError && (
        <div className="notice error" role="alert">
          Could not refresh clip titles and ready clips. {jobsError}{" "}
          <button className="btn-secondary" type="button" onClick={retryJobs}>Retry clips</button>
        </div>
      )}
      {creatorsError && (
        <div className="notice error" role="alert">
          Could not refresh creator score settings. Bulk rejection is paused. {creatorsError}{" "}
          <button className="btn-secondary" type="button" onClick={retryCreators}>Retry creators</button>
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
            onClick={retry}
          >
            Retry
          </button>
        </div>
      )}

      <section className="card sch-board" aria-label="Deliveries">
        <div className="sch-tabs" role="group" aria-label="Quick filters">
          {(
            ["", "pending_review", "scheduled", "published", "failed"] as const
          ).map((state) => (
            <button
              key={state}
              type="button"
              aria-pressed={filter === state}
              onClick={() => setFilter(state)}
            >
              {state ? STATE_LABELS[state] : "All deliveries"}{" "}
              <span>{state ? (counts[state] ?? 0) : total}</span>
            </button>
          ))}
        </div>
        <div className="sch-toolbar">
          <label className="sch-search">
            <Search size={16} aria-hidden />
            <input
              type="search"
              className="input"
              aria-label="Search deliveries"
              placeholder="Search clips, accounts or platforms"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
            />
          </label>
          <select
            className="input"
            aria-label="Filter by status"
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
          >
            <option value="">All statuses</option>
            {Object.entries(STATE_LABELS).filter(([state]) => state !== "deleted").map(([state, label]) => (
              <option key={state} value={state}>
                {label} ({counts[state] ?? 0})
              </option>
            ))}
          </select>
          <div className="sch-switch" role="group" aria-label="Delivery layout">
            <button
              type="button"
              aria-pressed={deliveryView === "list"}
              onClick={() => setDeliveryView("list")}
            >
              <List size={16} aria-hidden /> List
            </button>
            <button
              type="button"
              aria-pressed={deliveryView === "grouped"}
              onClick={() => setDeliveryView("grouped")}
            >
              <ListTree size={16} aria-hidden /> Group by status
            </button>
          </div>
        </div>
        {loading ? (
          <p className="muted" role="status">
            Loading scheduled deliveries…
          </p>
        ) : !items.length && !loadError && !filter && !query ? (
          <EmptyState
            title="Nothing scheduled yet"
            action={
              <button
                type="button"
                className="btn-primary"
                onClick={openDialog}
              >
                Schedule clips
              </button>
            }
          >
            Scheduled posts and their delivery status will appear here.
          </EmptyState>
        ) : !sortedItems.length ? (
          <div className="sch-empty">
            <p>{hasMore ? "No matches in the deliveries loaded so far." : "No deliveries match these filters."}</p>
            <button
              className="btn-secondary"
              type="button"
              onClick={() => {
                setFilter("");
                setSearch("");
              }}
            >
              Clear filters
            </button>
          </div>
        ) : (
          <div>
            <div className="sch-columns" aria-hidden="true">
              <span>Clip and destination</span>
              <span>Status</span>
              <span>Local time</span>
              <span>Actions</span>
            </div>
            {deliveryGroups.map(({ heading, deliveries }) => (
              <section key={heading}>
                {deliveryView === "grouped" && (
                  <h3 className="sch-heading">
                    {heading} · {deliveries.length}
                  </h3>
                )}
                {deliveries.map((item) => (
                  <article
                    key={item.id}
                    aria-label={`${titleFor(item)} · ${destination(item)}`}
                    className="sch-delivery"
                    data-state={item.state}
                  >
                    <div className="sch-clip">
                      <span className="sch-film">
                        <Film size={19} aria-hidden />
                      </span>
                      <div>
                        <p className="font-medium text-fg wrap-break-word">
                          {titleFor(item)}
                        </p>
                        <p className="small muted wrap-break-word">
                          {destination(item)}
                        </p>
                        {(item.state === "pending_review" ||
                          item.state === "failed") && (
                          <p className="small sch-reason">
                            {item.decision.message === "posting too soon"
                              ? "Approve to post without the automatic wait."
                              : item.decision.message}
                          </p>
                        )}
                      </div>
                    </div>
                    <span className="sch-status">
                      {STATE_LABELS[item.state]}
                    </span>
                    <span className="sch-time small muted tabular-nums">
                      {item.publishedAt || item.scheduledFor ? (
                        <time
                          dateTime={
                            item.publishedAt || item.scheduledFor || undefined
                          }
                        >
                          {displayDate(item.publishedAt || item.scheduledFor)}
                        </time>
                      ) : (
                        "No time set"
                      )}
                    </span>
                    <div className="sch-actions">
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
                            disabled={!!actionLoading}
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
        {(hasMore || expanded) && (
          <div className="sch-toolbar">
            <p className="small muted" role="status">
              {hasMore && <>Search covers the {items.length} deliveries loaded so far. </>}
              {expanded && "Live updates paused while browsing history."}
            </p>
            {hasMore && (
              <button type="button" className="btn-secondary" disabled={loadingMore} onClick={loadMore}>
                {loadingMore ? "Loading…" : "Load more deliveries"}
              </button>
            )}
            {expanded && (
              <button type="button" className="btn-secondary" onClick={refresh}>Resume live updates</button>
            )}
          </div>
        )}
      </section>

      {showDialog && (
        <Dialog
          title={rescheduling ? "Reschedule delivery" : "Schedule clips"}
          description={
            rescheduling
              ? `${destination(rescheduling)}. Choose a new time in your local timezone. Posting rules still apply.`
              : "Each clip goes to every checked account. Daily limits and review rules still apply."
          }
          cancelLabel="Cancel"
          confirmDisabled={
            !rescheduling && (!selectedClips.length || !accountIds.length)
          }
          confirmLabel={
            rescheduling
              ? "Save time"
              : `${postNow ? "Post now" : "Schedule"} (${selectedClips.length * accountIds.length})`
          }
          busy={actionLoading === "create" || actionLoading === "reschedule"}
          onCancel={closeDialog}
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
              <fieldset disabled={!!actionLoading} className="min-w-0">
                <legend className="small font-medium">
                  Ready clips · {selectedClips.length} selected
                </legend>
                <input
                  type="search"
                  className="input"
                  aria-label="Search ready clips"
                  placeholder="Find a clip or source video"
                  value={clipSearch}
                  onChange={(event) => setClipSearch(event.target.value)}
                />
                <div className="sch-choices">
                  {!choices.length && (
                    <p className="small muted">No matching clips.</p>
                  )}
                  {choices.map((clip) => (
                    <label
                      key={clip.key}
                      className="row gap-3 py-2 border-b border-line-soft cursor-pointer"
                    >
                      <input
                        type="checkbox"
                        checked={selection.includes(clip.key)}
                        onChange={(event) =>
                          setSelection(
                            event.target.checked
                              ? [...selection, clip.key]
                              : selection.filter((key) => key !== clip.key),
                          )
                        }
                      />
                      <span className="min-w-0 wrap-break-word">
                        {clip.title || clip.hook || clip.id}
                        <span className="block small muted truncate">
                          {clip.jobTitle}
                        </span>
                      </span>
                    </label>
                  ))}
                </div>
              </fieldset>
              <PublishingAccounts
                capabilities={capabilities}
                selected={accountIds}
                clipCount={selectedClips.length}
                disabled={!!actionLoading}
                onChange={setAccountIds}
              />
              <div
                className="sch-switch"
                role="group"
                aria-label="Posting time"
              >
                <button
                  type="button"
                  disabled={!!actionLoading}
                  aria-pressed={!postNow}
                  onClick={() => setPostNow(false)}
                >
                  <CalendarClock size={16} aria-hidden /> Schedule later
                </button>
                <button
                  type="button"
                  disabled={!!actionLoading}
                  aria-pressed={postNow}
                  onClick={() => setPostNow(true)}
                >
                  <Send size={16} aria-hidden /> Post now
                </button>
              </div>
              <div hidden={postNow}>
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
          {statusMessage && actionError && (
            <p className="small" role="status">
              {statusMessage}
            </p>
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

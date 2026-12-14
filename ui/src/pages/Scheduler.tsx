import { useState } from "react";
import type { Delivery } from "../lib/schedule";
import { useScheduleData } from "./useScheduleData";
import { displayDate, useScheduleActions } from "./useScheduleActions";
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

/* Review finished clips before publishing.

A clip link can open while processing is underway, so the page waits for polling
to return the requested clip. */

import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { apiFetch, usePoll } from "../lib/api";
import {
  type ClipItem,
  type SourcedClip,
  clipKey,
  formatDuration,
  clipDownloadUrl,
  clipScore,
  groupClipsBySource,
} from "../lib/clips";
import { JobFailure, type FailedJob } from "../components/JobFailure";
import PostClipsDialog from "../components/PostClipsDialog";
import { EmptyState, PageHeader } from "../components/ui";
import ClipFilterPanel from "../components/ClipFilterPanel";
import {
  FILTER_KEYS,
  type FilterState,
  isSupportedFilter,
  readFilters,
} from "../lib/clipFilters";
import { ClipDetailModal, ClipMediaPreview } from "../components/ClipDetailModal";

interface InboxResponse {
  failures?: FailedJob[];
  clips?: SourcedClip[];
}

export function InboxPage() {
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [grouped, setGrouped] = useState(true);
  const [actionLoading, setActionLoading] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string>("");
  const [statusMsg, setStatusMsg] = useState<string>("");
  const [postTargets, setPostTargets] = useState<ClipItem[] | null>(null);
  const [previewClip, setPreviewClip] = useState<ClipItem | null>(null);
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const targetClipId = searchParams.get("clipId");
  const consumedTargetRef = useRef<string | null>(null);
  const clipCardRefs = useRef<Record<string, HTMLElement | null>>({});

  const {
    data: pollData,
    loading: pollIsLoading,
    error: loadError,
    reload,
  } = usePoll(
    (signal) => apiFetch<InboxResponse>("/api/inbox", { signal }),
    5000,
  );

  const displayedClips = useMemo(
    () => (Array.isArray(pollData?.clips) ? pollData.clips : []),
    [pollData],
  );

  const filters: FilterState = readFilters(searchParams);

  const updateFilter = useCallback(
    <K extends keyof FilterState>(key: K, value: FilterState[K]) => {
      setSearchParams(
        (current) => {
          const next = new URLSearchParams(current);
          if (value === "all") next.delete(key);
          else next.set(key, value);
          return next;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );

  const resetFilters = useCallback(() => {
    setSearchParams(
      (current) => {
        const next = new URLSearchParams(current);
        for (const key of FILTER_KEYS) next.delete(key);
        return next;
      },
      { replace: true },
    );
  }, [setSearchParams]);

  useEffect(() => {
    const next = new URLSearchParams(searchParams);
    let changed = false;
    for (const key of FILTER_KEYS) {
      const value = next.get(key);
      if (value !== null && !isSupportedFilter(key, value)) {
        next.delete(key);
        changed = true;
      }
    }
    if (changed) setSearchParams(next, { replace: true });
  }, [searchParams, setSearchParams]);

  const visibleClips = useMemo(() => {
    return displayedClips.filter((item) => {
      if (filters.status !== "all") {
        const status = (item.clip.status || "").toLowerCase();
        if (status && status !== filters.status) return false;
      }
      if (filters.source !== "all") {
        if (
          item.sourceKind &&
          !item.sourceKind.startsWith(`${filters.source}_`)
        )
          return false;
      }
      if (filters.ratio !== "all" && item.clip.ratio) {
        if (item.clip.ratio !== filters.ratio) return false;
      }
      if (filters.tag !== "all") {
        const tags = (item.clip.tags ?? []).map((tag: string) =>
          tag.toLowerCase(),
        );
        const haystack =
          `${item.title} ${item.clip.hook ?? ""} ${tags.join(" ")}`.toLowerCase();
        if (!haystack.includes(filters.tag.toLowerCase())) return false;
      }
      return true;
    });
  }, [displayedClips, filters]);

  const clipGroups = useMemo(
    () => groupClipsBySource(visibleClips, grouped),
    [visibleClips, grouped],
  );

  const validKeys = useMemo(
    () => new Set(displayedClips.map((c) => clipKey(c.jobId, c.clipId))),
    [displayedClips],
  );

  const effectiveSelectedIds = useMemo(
    () => selectedIds.filter((id) => validKeys.has(id)),
    [selectedIds, validKeys],
  );

  const toggleSelect = (key: string) => {
    setSelectedIds((prev) =>
      prev.includes(key)
        ? prev.filter((itemKey) => itemKey !== key)
        : [...prev, key],
    );
  };

  const selectAll = () => {
    if (
      visibleClips.length > 0 &&
      effectiveSelectedIds.length === visibleClips.length
    ) {
      setSelectedIds([]);
    } else {
      setSelectedIds(visibleClips.map((c) => clipKey(c.jobId, c.clipId)));
    }
  };

  const handleAction = async (
    jobId: string,
    clipId: string,
    action: "reject" | "post",
  ) => {
    if (action === "post") {
      const target = displayedClips.find(
        (item) => item.jobId === jobId && item.clipId === clipId,
      );
      if (target) setPostTargets([target]);
      return;
    }
    const key = clipKey(jobId, clipId);
    setActionLoading(`${key}-${action}`);
    setErrorMsg("");
    setStatusMsg("");
    try {
      await apiFetch(
        `/api/jobs/${encodeURIComponent(jobId)}/clips/${encodeURIComponent(clipId)}/${action}`,
        { method: "POST" },
      );
      setSelectedIds((prev) => prev.filter((id) => id !== key));
      setStatusMsg("Clip rejected.");
      reload();
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "Action failed");
    } finally {
      setActionLoading(null);
    }
  };

  const handleBulkAction = async (action: "reject" | "post") => {
    if (effectiveSelectedIds.length === 0) return;
    const targets = displayedClips.filter((c) =>
      effectiveSelectedIds.includes(clipKey(c.jobId, c.clipId)),
    );
    if (action === "post") {
      setPostTargets(targets);
      return;
    }
    setActionLoading(`bulk-${action}`);
    setErrorMsg("");
    setStatusMsg("");
    const succeeded: string[] = [];
    const failures: string[] = [];
    for (const item of targets) {
      try {
        await apiFetch(
          `/api/jobs/${encodeURIComponent(item.jobId)}/clips/${encodeURIComponent(item.clipId)}/${action}`,
          { method: "POST", body: JSON.stringify({}) },
        );
        succeeded.push(clipKey(item.jobId, item.clipId));
      } catch (err: unknown) {
        failures.push(
          `${item.title || "Clip"}: ${err instanceof Error ? err.message : "Action failed"}`,
        );
      }
    }
    setSelectedIds((previous) =>
      previous.filter((id) => !succeeded.includes(id)),
    );
    if (succeeded.length) setStatusMsg(`Rejected ${succeeded.length} clip(s).`);
    if (failures.length) setErrorMsg(failures.join(" "));
    reload();
    setActionLoading(null);
  };

  const handleShare = async (e: React.MouseEvent, item: ClipItem) => {
    e.stopPropagation();
    const shareUrl = `${window.location.origin}/app/studio?job=${encodeURIComponent(item.jobId)}&clip=${encodeURIComponent(item.clipId)}`;
    if (navigator.share) {
      try {
        await navigator.share({
          title: item.title || "Clip",
          text: "Check out this clip from ClipGrid",
          url: shareUrl,
        });
        return;
      } catch {
        // Fall back to clipboard.
      }
    }
    try {
      await navigator.clipboard.writeText(shareUrl);
      setStatusMsg("Link copied to clipboard.");
    } catch {
      setErrorMsg("Could not copy link to clipboard.");
    }
  };

  const matchedTarget = useMemo(() => {
    if (pollIsLoading || !targetClipId) return null;
    return displayedClips.find((item) => item.clipId === targetClipId) ?? null;
  }, [pollIsLoading, targetClipId, displayedClips]);

  useEffect(() => {
    if (!matchedTarget || !targetClipId) return;
    const key = clipKey(matchedTarget.jobId, matchedTarget.clipId);
    if (consumedTargetRef.current === key) return;
    consumedTargetRef.current = key;

    const frame = requestAnimationFrame(() => {
      setSelectedIds((prev) => (prev.includes(key) ? prev : [...prev, key]));
      setStatusMsg(
        `Highlighted clip "${matchedTarget.title || matchedTarget.clipId}" from Live Console.`,
      );
      const el = clipCardRefs.current[key];
      el?.scrollIntoView({ behavior: "smooth", block: "center" });
      el?.focus({ preventScroll: true });

      const nextParams = new URLSearchParams(searchParams);
      nextParams.delete("clipId");
      setSearchParams(nextParams, { replace: true });
    });

    return () => cancelAnimationFrame(frame);
  }, [matchedTarget, targetClipId, searchParams, setSearchParams]);

  const waitingForDeepLinkedClip =
    Boolean(targetClipId) && !pollIsLoading && !matchedTarget;
  const activeStatusMsg =
    statusMsg ||
    (waitingForDeepLinkedClip
      ? `Waiting for clip "${targetClipId}" to finish processing… The inbox refreshes automatically.`
      : "");

  if (pollIsLoading) {
    return (
      <div className="p-10 text-sm text-fg-muted" role="status">
        Loading inbox…
      </div>
    );
  }

  return (
    <div className="max-w-6xl mx-auto px-6 py-6 text-left w-full box-border space-y-6">
      <PageHeader
        title="Inbox"
        subtitle="Review ready clips generated from your source videos."
        actions={
          <div className="flex items-center gap-3">
            <button
              type="button"
              aria-pressed={grouped}
              onClick={() => setGrouped((value) => !value)}
              className="btn-secondary"
            >
              Group by source
            </button>
            <button
              type="button"
              onClick={resetFilters}
              className="btn-secondary"
            >
              Reset Filters
            </button>
            {visibleClips.length > 0 && effectiveSelectedIds.length > 0 && (
              <button type="button" onClick={selectAll} className="btn-secondary">
                {effectiveSelectedIds.length === visibleClips.length
                  ? "Deselect All"
                  : "Select All"}
              </button>
            )}
          </div>
        }
      />

      {errorMsg && (
        <div className="notice error" role="alert" style={{ maxWidth: "none" }}>
          {errorMsg}
        </div>
      )}

      {activeStatusMsg && !errorMsg && (
        <div className="notice ok" role="status" style={{ maxWidth: "none" }}>
          {activeStatusMsg}
        </div>
      )}

      {loadError && (
        <div className="notice error" role="alert" style={{ maxWidth: "none" }}>
          <p>
            {displayedClips.length
              ? `Could not refresh the inbox: ${loadError}`
              : `Could not load inbox: ${loadError}`}
          </p>
          <button
            type="button"
            className="btn-secondary mt-2"
            onClick={() => {
              void reload();
            }}
          >
            Retry inbox
          </button>
        </div>
      )}

      <ClipFilterPanel filters={filters} onChange={updateFilter} />

      {pollData?.failures?.map((job) => <JobFailure key={job.id} job={job} />)}
      {displayedClips.length === 0 && (loadError || pollData?.failures?.length) ? null : visibleClips.length ===
        0 ? (
        <EmptyState
          title={
            displayedClips.length === 0
              ? "Inbox is empty"
              : "No clips match these filters"
          }
          action={
            displayedClips.length === 0 ? (
              <button
                type="button"
                onClick={() => navigate("/app/dashboard")}
                className="btn-primary"
              >
                Paste a link
              </button>
            ) : (
              <button
                type="button"
                onClick={resetFilters}
                className="btn-secondary"
              >
                Reset Filters
              </button>
            )
          }
        >
          {displayedClips.length === 0
            ? "No clips waiting for review. Add a video link or process jobs to generate clips."
            : "Try changing or resetting the filters above."}
        </EmptyState>
      ) : (
        <div className="space-y-8 pb-24">
          {clipGroups.map((group) => (
            <section key={group.key} aria-label={group.label || "Clips"}>
              {group.label && (
                <h2 className="mb-3 text-xs font-semibold uppercase tracking-wider text-fg-secondary">
                  {group.label}{" "}
                  <span className="text-fg-muted">({group.items.length})</span>
                </h2>
              )}
              <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5">
                {group.items.map((item) => {
            const key = clipKey(item.jobId, item.clipId);
            const isSelected = effectiveSelectedIds.includes(key);
            const durationSec = Math.round(
              item.duration || (item.end ?? item.start) - item.start,
            );
            const downloadUrl = clipDownloadUrl(item);

            return (
              <article
                key={key}
                ref={(el) => {
                  clipCardRefs.current[key] = el;
                }}
                aria-label={item.title || "Clip"}
                className={`bg-surface-2 border-2 rounded-xl overflow-hidden flex flex-col transition-colors focus-visible:border-primary-500 focus-visible:outline-none ${
                  isSelected ? "border-primary-500" : "border-line"
                }`}
                tabIndex={0}
              >
                <ClipMediaPreview
                  item={item}
                  onOpenModal={(c) => setPreviewClip(c)}
                >
                  <div className="absolute bottom-2 left-2 flex items-center gap-1.5">
                    <button
                      type="button"
                      onClick={(e: React.MouseEvent) => {
                        e.stopPropagation();
                        navigate(
                          `/app/studio?job=${encodeURIComponent(item.jobId)}&clip=${encodeURIComponent(item.clipId)}`,
                        );
                      }}
                      className="px-2.5 py-1 bg-surface-1/90 border border-line rounded-md text-primary-400 text-xs font-medium hover:bg-primary-500 hover:text-ink transition-colors"
                    >
                      Edit
                    </button>
                    {downloadUrl && (
                      <a
                        href={downloadUrl}
                        download
                        onClick={(e) => e.stopPropagation()}
                        title="Download"
                        aria-label={`Download ${item.title || "clip"}`}
                        className="px-2.5 py-1 bg-surface-1/90 border border-line rounded-md text-fg text-xs font-medium hover:border-line-input transition-colors"
                      >
                        ↓
                      </a>
                    )}
                    <button
                      type="button"
                      onClick={(e) => void handleShare(e, item)}
                      title="Share"
                      aria-label={`Share ${item.title || "clip"}`}
                      className="px-2.5 py-1 bg-surface-1/90 border border-line rounded-md text-fg text-xs font-medium hover:border-line-input transition-colors"
                    >
                      →
                    </button>
                  </div>
                </ClipMediaPreview>

                <div className="p-4 flex flex-col flex-1 justify-between">
                  <div>
                    <label className="mb-2 inline-flex items-center gap-2 text-xs text-fg-secondary">
                      <input
                        type="checkbox"
                        aria-label={`Select ${item.title || "clip"}`}
                        checked={isSelected}
                        onChange={() => toggleSelect(key)}
                      />
                      Select clip
                    </label>
                    <div className="flex items-center justify-between text-xs text-fg-secondary mb-1">
                      <span className="uppercase tracking-wider">
                        {item.creator ? `Creator: ${item.creator}` : "General"}
                      </span>
                      <span className="bg-primary-400 text-ink font-semibold text-xs px-2 py-0.5 rounded">
                        {formatDuration(Math.max(0, durationSec))} • AI Score{" "}
                        {clipScore(item)}
                      </span>
                    </div>
                    <h3
                      onClick={() => setPreviewClip(item)}
                      className="text-base font-semibold text-fg leading-snug cursor-pointer hover:text-primary-400 transition-colors"
                    >
                      {item.title || "Untitled Clip"}
                    </h3>
                  </div>

                  <div className="flex gap-2 mt-4">
                    <button
                      type="button"
                      disabled={actionLoading === `${key}-reject`}
                      onClick={() =>
                        void handleAction(item.jobId, item.clipId, "reject")
                      }
                      className="flex-1 py-2 px-3 bg-transparent border border-line rounded-md text-fg-secondary hover:border-line hover:text-danger text-xs font-medium disabled:opacity-50 transition-colors"
                    >
                      Reject
                    </button>
                    <button
                      type="button"
                      disabled={actionLoading === `${key}-post`}
                      onClick={() =>
                        void handleAction(item.jobId, item.clipId, "post")
                      }
                      className="flex-1 py-2 px-3 bg-primary-400 border-none rounded-md text-ink hover:bg-primary-hover text-xs font-semibold disabled:opacity-50 transition-colors"
                    >
                      Post
                    </button>
                  </div>
                </div>
              </article>
            );
          })}
              </div>
            </section>
          ))}
        </div>
      )}

      {effectiveSelectedIds.length > 0 && (
        <div className="fixed bottom-8 left-1/2 -translate-x-1/2 bg-surface-1 border border-line text-fg px-6 py-3 rounded-full flex items-center gap-6 z-50">
          <span className="text-sm font-medium">
            {effectiveSelectedIds.length} clip
            {effectiveSelectedIds.length > 1 ? "s" : ""} selected
          </span>
          <div className="flex items-center gap-3">
            <button
              type="button"
              disabled={actionLoading === "bulk-reject"}
              onClick={() => void handleBulkAction("reject")}
              className="btn-danger"
              style={{
                padding: "var(--s1) var(--s3)",
                fontSize: "var(--text-xs)",
                borderRadius: "var(--r-pill)",
              }}
            >
              Reject Selected
            </button>
            <button
              type="button"
              disabled={actionLoading === "bulk-post"}
              onClick={() => void handleBulkAction("post")}
              className="btn-primary"
              style={{
                padding: "var(--s1) var(--s3)",
                fontSize: "var(--text-xs)",
                borderRadius: "var(--r-pill)",
              }}
            >
              Post Selected
            </button>
            <button
              type="button"
              onClick={() => setSelectedIds([])}
              className="text-xs text-fg-secondary hover:text-fg"
            >
              Clear
            </button>
          </div>
        </div>
      )}
      {postTargets && (
        <PostClipsDialog
          clips={postTargets}
          onCancel={() => setPostTargets(null)}
          onComplete={(successfulKeys, summary, failures) => {
            setSelectedIds((previous) =>
              previous.filter((id) => !successfulKeys.includes(id)),
            );
            if (successfulKeys.length) setStatusMsg(summary);
            setErrorMsg(failures.join(" "));
            setPostTargets(null);
            reload();
          }}
        />
      )}

      <ClipDetailModal
        item={previewClip}
        onClose={() => setPreviewClip(null)}
        onPost={(clip) => setPostTargets([clip])}
        onReject={(clip) => void handleAction(clip.jobId, clip.clipId, "reject")}
        onCopySaved={() => reload()}
      />
    </div>
  );
}

export default InboxPage;

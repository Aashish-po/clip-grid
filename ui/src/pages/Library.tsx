import React, { useState, useEffect, useCallback } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { Video } from "lucide-react";
import { apiFetch, usePoll } from "../lib/api";
import {
  type ClipItem,
  clipKey,
  formatDuration,
  clipDownloadUrl,
  groupClipsBySource,
} from "../lib/clips";
import { EmptyState, PageHeader } from "../components/ui";
import PostClipsDialog from "../components/PostClipsDialog";
import ClipFilterPanel from "../components/ClipFilterPanel";
import {
  FILTER_KEYS,
  type FilterState,
  isSupportedFilter,
  readFilters,
} from "../lib/clipFilters";
import {
  ClipDetailModal,
  ClipMediaPreview,
} from "../components/ClipDetailModal";

interface LibraryClip extends ClipItem {
  status?: string;
  ratio?: string;
  tags?: string[];
  sourceUrl?: string;
  sourceKind?: string;
}

interface LibraryResponse {
  clips: LibraryClip[];
  unaddressableCount: number;
}

type TimelineExportFormat = "otio" | "premiere_xml" | "fcpxml";
type SubtitleExportFormat = "srt" | "vtt";
type ExportFormat = TimelineExportFormat | SubtitleExportFormat;

function isSubtitleFormat(
  format: ExportFormat,
): format is SubtitleExportFormat {
  return format === "srt" || format === "vtt";
}

function triggerDownload(url: string, filename: string): void {
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
}

export default function LibraryPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [grouped, setGrouped] = useState(true);
  const [removedKeys, setRemovedKeys] = useState<string[]>([]);
  const [actionLoading, setActionLoading] = useState<string | null>(null);
  const [exportingKeys, setExportingKeys] = useState<Record<string, boolean>>(
    {},
  );
  const [errorMsg, setErrorMsg] = useState<string>("");
  const [statusMsg, setStatusMsg] = useState<string>("");
  const [postTargets, setPostTargets] = useState<LibraryClip[] | null>(null);
  const [previewClip, setPreviewClip] = useState<LibraryClip | null>(null);
  const [exportMenuKey, setExportMenuKey] = useState<string | null>(null);
  const filters: FilterState = readFilters(searchParams);
  const {
    data: pollData,
    loading,
    error: loadError,
    reload,
  } = usePoll(async (signal) => {
    return apiFetch<LibraryResponse>("/api/library", {
      signal,
      cache: "no-store",
    });
  }, 5000);
  const clips = (pollData?.clips ?? []).filter(
    (item) =>
      !item.clip?.rejected &&
      !removedKeys.includes(clipKey(item.jobId, item.clipId)),
  );
  const unaddressableCount = pollData?.unaddressableCount ?? 0;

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

  // Remove unsupported filters while preserving valid query parameters.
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

  const applyFilter = (item: LibraryClip): boolean => {
    if (filters.status !== "all") {
      const normalized = (item.status || "").toLowerCase();
      if (normalized && normalized !== filters.status) return false;
    }
    if (filters.source !== "all") {
      if (item.sourceKind) {
        if (!item.sourceKind.startsWith(`${filters.source}_`)) return false;
      } else {
        const combined =
          `${item.sourceUrl ?? ""} ${item.clip.file ?? ""}`.toLowerCase();
        if (!combined.includes(filters.source)) return false;
      }
    }
    if (filters.ratio !== "all") {
      if (item.ratio && item.ratio !== filters.ratio) return false;
    }
    if (filters.tag !== "all") {
      const tags = (item.tags ?? []).map((t) => t.toLowerCase());
      const haystack =
        `${item.title} ${item.clip.hook ?? ""} ${tags.join(" ")}`.toLowerCase();
      if (!haystack.includes(filters.tag.toLowerCase())) return false;
    }
    return true;
  };

  const visibleClips = clips.filter(applyFilter);
  const clipGroups = groupClipsBySource(visibleClips, grouped);
  const fallbackClips = visibleClips.filter((item) =>
    String(item.clip.reason || "").includes("AI was unavailable"),
  );
  const visibleKeys = visibleClips.map((item) =>
    clipKey(item.jobId, item.clipId),
  );
  const allVisibleSelected =
    visibleKeys.length > 0 &&
    visibleKeys.every((key) => selectedIds.includes(key));
  const toggleVisibleSelection = () => {
    setSelectedIds((previous) => {
      const next = new Set(previous);
      for (const key of visibleKeys) {
        if (allVisibleSelected) next.delete(key);
        else next.add(key);
      }
      return [...next];
    });
  };

  const toggleSelect = (key: string) => {
    setSelectedIds((prev) =>
      prev.includes(key) ? prev.filter((id) => id !== key) : [...prev, key],
    );
  };

  const handleExport = async (item: LibraryClip, format: ExportFormat) => {
    const key = clipKey(item.jobId, item.clipId);
    if (exportingKeys[key]) return;
    setExportMenuKey(null);
    setExportingKeys((prev) => ({ ...prev, [key]: true }));
    setErrorMsg("");
    setStatusMsg("");
    try {
      if (isSubtitleFormat(format)) {
        const safeBase =
          (item.title || item.clipId).replace(/[^\w.\- ]+/g, "").trim() ||
          item.clipId;
        const filename = `${safeBase}.${format}`;
        const url = `/api/jobs/${encodeURIComponent(item.jobId)}/clips/${encodeURIComponent(item.clipId)}/subtitle?format=${encodeURIComponent(format)}`;
        const resp = await fetch(url, { credentials: "same-origin" });
        if (!resp.ok) {
          let detail = "";
          try {
            const body = (await resp.json()) as { detail?: string };
            detail = body?.detail ? String(body.detail) : "";
          } catch {
            detail = "";
          }
          throw new Error(detail || `Could not export ${filename} (${resp.status}).`);
        }
        const blob = await resp.blob();
        const blobUrl = URL.createObjectURL(blob);
        try {
          triggerDownload(blobUrl, filename);
        } finally {
          window.setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
        }
        setStatusMsg(`Exported ${filename}.`);
        return;
      }

      const res = await apiFetch<{
        filename: string;
        url: string;
        handleS?: number;
      }>(
        `/api/jobs/${encodeURIComponent(item.jobId)}/clips/${encodeURIComponent(item.clipId)}/export`,
        {
          method: "POST",
          body: JSON.stringify({ format }),
        },
      );
      setStatusMsg(
        res.handleS && res.handleS > 0
          ? `Exported ${res.filename} with ${res.handleS}s handles.`
          : `Exported ${res.filename}.`,
      );
      triggerDownload(res.url, res.filename);
    } catch (err) {
      setErrorMsg(
        err instanceof Error ? err.message : "Could not export this clip.",
      );
    } finally {
      setExportingKeys((prev) => {
        if (!prev[key]) return prev;
        const next = { ...prev };
        delete next[key];
        return next;
      });
    }
  };

  const handleAction = async (
    jobId: string,
    clipId: string,
    action: "reject" | "post" | "remake",
  ) => {
    if (action === "post") {
      const target = clips.find(
        (item) => item.jobId === jobId && item.clipId === clipId,
      );
      if (target) setPostTargets([target]);
      return;
    }
    if (actionLoading) return;
    const key = clipKey(jobId, clipId);
    setActionLoading(`${key}-${action}`);
    setErrorMsg("");
    setStatusMsg("");
    try {
      const path = `/api/jobs/${encodeURIComponent(jobId)}/clips/${encodeURIComponent(clipId)}`;
      if (action === "remake") {
        const target = clips.find(
          (item) => item.jobId === jobId && item.clipId === clipId,
        );
        if (!target || target.clip.status !== "error") return;
        await apiFetch(path, {
          method: "PATCH",
          body: JSON.stringify({ start: target.start }),
        });
      } else if (action === "reject") {
        await apiFetch(
          `/api/library/${encodeURIComponent(jobId)}/${encodeURIComponent(clipId)}`,
          { method: "DELETE" },
        );
      } else {
        await apiFetch(`${path}/${action}`, { method: "POST" });
      }
      setSelectedIds((prev) => prev.filter((id) => id !== key));
      if (action === "reject") {
        setRemovedKeys((prev) => [...new Set([...prev, key])]);
      }
      setStatusMsg(
        action === "remake" ? "Making this clip again." : "Clip removed.",
      );
      reload();
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "Action failed");
    } finally {
      setActionLoading(null);
    }
  };

  const handleBulkAction = async (action: "reject" | "post") => {
    if (selectedIds.length === 0) return;
    const targets = clips.filter((c) =>
      selectedIds.includes(clipKey(c.jobId, c.clipId)),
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
        if (action === "reject") {
          await apiFetch(
            `/api/library/${encodeURIComponent(item.jobId)}/${encodeURIComponent(item.clipId)}`,
            { method: "DELETE" },
          );
        } else {
          await apiFetch(
            `/api/jobs/${encodeURIComponent(item.jobId)}/clips/${encodeURIComponent(item.clipId)}/${action}`,
            { method: "POST", body: JSON.stringify({}) },
          );
        }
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
    if (action === "reject" && succeeded.length) {
      setRemovedKeys((previous) => [...new Set([...previous, ...succeeded])]);
    }
    if (succeeded.length) setStatusMsg(`Removed ${succeeded.length} clip(s).`);
    if (failures.length) setErrorMsg(failures.join(" "));
    reload();
    setActionLoading(null);
  };

  const handleShare = async (e: React.MouseEvent, item: LibraryClip) => {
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
        // Fallback to clipboard copy.
      }
    }
    try {
      await navigator.clipboard.writeText(shareUrl);
      setStatusMsg("Link copied to clipboard.");
    } catch {
      setErrorMsg("Could not copy link to clipboard.");
    }
  };

  if (loading) {
    return (
      <div className="page muted small" role="status">
        Loading library…
      </div>
    );
  }

  return (
    <div className="page">
      <PageHeader
        title="Library"
        subtitle="Browse, filter, and publish generated clips."
        actions={
          <div className="flex items-center gap-2">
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
              onClick={toggleVisibleSelection}
              className="btn-secondary"
              disabled={visibleKeys.length === 0}
            >
              {allVisibleSelected ? "Deselect visible" : "Select visible"}
            </button>
            <button
              type="button"
              onClick={resetFilters}
              className="btn-secondary"
            >
              Reset Filters
            </button>
          </div>
        }
      />

      {unaddressableCount > 0 && (
        <div className="notice error" role="status">
          {unaddressableCount} clip
          {unaddressableCount === 1 ? " was" : "s were"} omitted because a
          stable clip ID is missing.
        </div>
      )}

      {loadError && (
        <div className="notice error" role="alert" style={{ maxWidth: "none" }}>
          <p>
            {clips.length
              ? `Could not refresh the library: ${loadError}`
              : `Could not load library: ${loadError}`}
          </p>
          {/* Polling-driven auto-retry: usePoll keeps retrying; reload() re-fetches immediately */}
          {loadError && (
            <button
              type="button"
              className="btn-secondary mt-2"
              onClick={() => {
                void reload();
              }}
            >
              Retry library
            </button>
          )}
        </div>
      )}

      {errorMsg && (
        <div className="notice error" role="alert" style={{ maxWidth: "none" }}>
          {errorMsg}
        </div>
      )}

      {statusMsg && !errorMsg && (
        <div className="notice ok" role="status" style={{ maxWidth: "none" }}>
          {statusMsg}
        </div>
      )}

      {fallbackClips.length > 0 && (
        <div className="notice warn" role="status" style={{ maxWidth: "none" }}>
          {fallbackClips.length} clip
          {fallbackClips.length === 1 ? " was" : "s were"} picked by loudness
          because the AI was unavailable. They are marked below.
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
        onPost={(clip) => setPostTargets([clip as LibraryClip])}
        onReject={(clip) =>
          void handleAction(clip.jobId, clip.clipId, "reject")
        }
        onCopySaved={() => reload()}
      />

      <ClipFilterPanel filters={filters} onChange={updateFilter} />

      {selectedIds.length > 0 && (
        <div
          className="flex flex-wrap items-center gap-2 p-4"
          role="toolbar"
          aria-label="Selected clip actions"
        >
          <span className="small muted">
            {selectedIds.length} clip{selectedIds.length === 1 ? "" : "s"}{" "}
            selected
          </span>
          <button
            type="button"
            className="btn-secondary"
            disabled={actionLoading === "bulk-reject"}
            onClick={() => void handleBulkAction("reject")}
          >
            Reject selected
          </button>
          <button
            type="button"
            className="btn-primary"
            disabled={actionLoading === "bulk-post"}
            onClick={() => void handleBulkAction("post")}
          >
            Post selected
          </button>
          <button
            type="button"
            className="btn-secondary"
            onClick={() => setSelectedIds([])}
          >
            Clear selection
          </button>
        </div>
      )}

      {visibleClips.length === 0 && loadError ? null : visibleClips.length ===
        0 ? (
        <div className="p-6">
          <EmptyState
            icon={<Video size={20} />}
            title={
              clips.length === 0
                ? "No clips yet"
                : "No clips match these filters"
            }
            action={
              <button
                type="button"
                onClick={resetFilters}
                className="btn-secondary"
              >
                Reset Filters
              </button>
            }
          >
            {clips.length === 0
              ? "Generated clips will appear here."
              : "Try changing or resetting the filters above."}
          </EmptyState>
        </div>
      ) : (
        <div className="space-y-6 p-5 pb-24">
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
                  const isSelected = selectedIds.includes(key);
                  const isFallback = String(item.clip.reason || "").includes(
                    "AI was unavailable",
                  );
                  const durationSec = Math.round(
                    item.duration || item.end - item.start,
                  );
                  const downloadUrl = clipDownloadUrl(item);

                  return (
                    <article
                      key={key}
                      aria-label={item.title || "Clip"}
                      className={`bg-surface-2 border-2 rounded-xl overflow-hidden flex flex-col justify-between transition-colors focus-visible:border-primary-500 focus-visible:outline-none ${
                        isSelected ? "border-primary-500" : "border-line"
                      }`}
                      tabIndex={0}
                    >
                      <div>
                        <ClipMediaPreview
                          item={item}
                          onOpenModal={(clipItem) => setPreviewClip(clipItem)}
                        >
                          <div
                            className="absolute bottom-2 left-2 z-10 flex items-center gap-1.5"
                            onClick={(e) => e.stopPropagation()}
                          >
                            <button
                              type="button"
                              onClick={() =>
                                navigate(
                                  `/app/studio?job=${encodeURIComponent(item.jobId)}&clip=${encodeURIComponent(item.clipId)}`,
                                )
                              }
                              className="px-2.5 py-1 bg-surface-1/90 border border-line rounded-md text-primary-400 text-xs font-medium hover:bg-primary-500 hover:text-ink transition-colors"
                            >
                              Edit
                            </button>
                            {downloadUrl && (
                              <a
                                href={downloadUrl}
                                download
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
                            <div className="relative">
                              <button
                                type="button"
                                aria-label={`Export ${item.title || "clip"}`}
                                aria-expanded={exportMenuKey === key}
                                disabled={Boolean(exportingKeys[key])}
                                onClick={() =>
                                  setExportMenuKey((cur) =>
                                    cur === key ? null : key,
                                  )
                                }
                                className="px-2.5 py-1 bg-surface-1/90 border border-line rounded-md text-fg text-xs font-medium hover:border-line-input transition-colors"
                              >
                                Export
                              </button>
                              {exportMenuKey === key && (
                                <div
                                  role="menu"
                                  className="absolute bottom-full left-0 mb-1 min-w-36 rounded-md border border-line bg-surface-2 py-1 z-20"
                                >
                                  {(
                                    [
                                      ["otio", "OTIO timeline"],
                                      ["premiere_xml", "Premiere XML"],
                                      ["fcpxml", "FCPXML"],
                                      ["srt", "SRT sidecar"],
                                      ["vtt", "VTT sidecar"],
                                    ] as const
                                  ).map(([fmt, label]) => (
                                    <button
                                      key={fmt}
                                      type="button"
                                      role="menuitem"
                                      onClick={() =>
                                        void handleExport(item, fmt)
                                      }
                                      className="block w-full px-3 py-1.5 text-left text-xs text-fg hover:bg-surface-1 transition-colors"
                                    >
                                      {label}
                                    </button>
                                  ))}
                                </div>
                              )}
                            </div>
                          </div>
                        </ClipMediaPreview>

                        <div className="p-4 pb-2 space-y-2">
                          {item.clip.status === "error" && (
                            <div className="space-y-2">
                              <p className="text-xs text-red">
                                {item.clip.error ||
                                  "Clip could not be created. Try making it again."}
                              </p>
                              <button
                                type="button"
                                className="btn-secondary w-full"
                                disabled={actionLoading !== null}
                                onClick={() =>
                                  void handleAction(
                                    item.jobId,
                                    item.clipId,
                                    "remake",
                                  )
                                }
                              >
                                {actionLoading === `${key}-remake`
                                  ? "Queuing clip..."
                                  : "Save and re-make"}
                              </button>
                            </div>
                          )}
                          <div className="flex items-center justify-between gap-2">
                            <label className="inline-flex items-center gap-2 text-xs text-fg-secondary cursor-pointer">
                              <input
                                type="checkbox"
                                aria-label={`Select ${item.title || "clip"}`}
                                checked={isSelected}
                                onChange={() => toggleSelect(key)}
                              />
                              Select clip
                            </label>
                            <span className="text-xs font-medium text-primary-400">
                              {formatDuration(Math.max(0, durationSec))} • Score{" "}
                              {Math.round(item.clip.score ?? item.score ?? 0)}
                            </span>
                          </div>

                          <div className="flex items-center justify-between text-[11px] text-fg-muted uppercase tracking-wider">
                            <span className="truncate">
                              {item.creator
                                ? `Creator: ${item.creator}`
                                : "General"}
                            </span>
                            {isFallback && (
                              <span className="text-danger font-medium shrink-0">
                                ⚠ Loudness
                              </span>
                            )}
                          </div>

                          <h3
                            onClick={() => setPreviewClip(item)}
                            className="text-base font-semibold text-fg leading-snug line-clamp-2 min-h-11 cursor-pointer hover:text-primary-400 transition-colors"
                          >
                            {item.title}
                          </h3>
                        </div>
                      </div>

                      <div className="p-4 pt-2 flex gap-2">
                        <button
                          type="button"
                          disabled={actionLoading === `${key}-reject`}
                          onClick={() =>
                            void handleAction(item.jobId, item.clipId, "reject")
                          }
                          className="btn-secondary flex-1"
                          style={{
                            padding: "var(--s2) var(--s3)",
                            fontSize: "var(--text-xs)",
                          }}
                        >
                          Reject
                        </button>
                        <button
                          type="button"
                          disabled={actionLoading === `${key}-post`}
                          onClick={() =>
                            void handleAction(item.jobId, item.clipId, "post")
                          }
                          className="btn-primary flex-1"
                          style={{
                            padding: "var(--s2) var(--s3)",
                            fontSize: "var(--text-xs)",
                          }}
                        >
                          Post
                        </button>
                      </div>
                    </article>
                  );
                })}
              </div>
            </section>
          ))}
        </div>
      )}
    </div>
  );
}

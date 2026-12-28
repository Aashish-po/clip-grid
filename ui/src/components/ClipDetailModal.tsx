import React, { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  Check,
  Copy,
  Download,
  Pencil,
  Scissors,
  Share2,
  Sparkles,
  X,
} from "lucide-react";
import {
  type ClipItem,
  clipDownloadUrl,
  clipScore,
  clipVideoUrl,
  formatDuration,
  resolveClipPoster,
} from "../lib/clips";
import { apiFetch } from "../lib/api";

interface ClipMediaPreviewProps {
  item: ClipItem;
  onOpenModal: (item: ClipItem) => void;
  heightClass?: string;
  children?: React.ReactNode;
}

export function ClipMediaPreview({
  item,
  onOpenModal,
  heightClass = "h-44",
  children,
}: ClipMediaPreviewProps) {
  const posterUrl = resolveClipPoster(item);
  const fallbackThumb = `/media/${item.jobId}/thumb.jpg`;
  const videoUrl = clipVideoUrl(item);
  const previewKey = `${item.jobId}:${item.clipId}:${item.clipVersion}:${posterUrl}`;
  const [imageFailure, setImageFailure] = useState({
    key: previewKey,
    count: 0,
  });
  const failures = imageFailure.key === previewKey ? imageFailure.count : 0;
  const imageUrl = failures === 0 ? posterUrl : fallbackThumb;
  const imageMissing = failures >= (posterUrl === fallbackThumb ? 1 : 2);
  const status = item.clip.status;
  const unavailableLabel =
    status === "error"
      ? "Clip could not be created"
      : status === "queued" || status === "rendering"
        ? "Clip is being created"
        : "Preview unavailable";

  return (
    <div
      role="button"
      tabIndex={0}
      aria-label={`Preview ${item.title || "clip"}`}
      onClick={() => onOpenModal(item)}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onOpenModal(item);
        }
      }}
      onMouseEnter={(e) => {
        const video = e.currentTarget.querySelector("video");
        if (video) {
          video.currentTime = 0;
          void video.play().catch(() => {});
        }
      }}
      onMouseLeave={(e) => {
        const video = e.currentTarget.querySelector("video");
        if (video) {
          video.pause();
          video.currentTime = 0;
        }
      }}
      className={`relative ${heightClass} w-full bg-black overflow-hidden cursor-pointer group select-none`}
    >
      {imageMissing ? (
        <div className="absolute inset-0 flex items-center justify-center text-sm text-muted">
          {unavailableLabel}
        </div>
      ) : (
        <img
          key={`${previewKey}:${imageUrl}`}
          src={imageUrl}
          alt={item.title || "Clip thumbnail"}
          loading="lazy"
          onError={() =>
            setImageFailure({ key: previewKey, count: failures + 1 })
          }
          className={`absolute inset-0 w-full h-full object-cover opacity-95 ${videoUrl ? "group-hover:opacity-0" : ""} transition-opacity duration-200`}
        />
      )}

      {/* Muted video preview — only loads and plays on hover */}
      {videoUrl && (
        <video
          src={videoUrl}
          poster={imageMissing ? undefined : imageUrl}
          preload="none"
          playsInline
          muted
          loop
          className="absolute inset-0 w-full h-full object-cover opacity-0 group-hover:opacity-100 transition-opacity duration-200 pointer-events-none"
        />
      )}

      {children}
    </div>
  );
}

interface ClipDetailModalProps {
  item: ClipItem | null;
  onClose: () => void;
  onPost?: (item: ClipItem) => void;
  onReject?: (item: ClipItem) => void;
  onCopySaved?: () => void;
}

export function ClipDetailModal({
  item,
  onClose,
  onPost,
  onReject,
  onCopySaved,
}: ClipDetailModalProps) {
  const navigate = useNavigate();
  const [copiedField, setCopiedField] = useState<string | null>(null);
  const [aiGenerating, setAiGenerating] = useState(false);
  const [aiError, setAiError] = useState<string | null>(null);
  const [editingCopy, setEditingCopy] = useState(false);
  const [savingCopy, setSavingCopy] = useState(false);
  const [manualError, setManualError] = useState<string | null>(null);
  const [savedMsg, setSavedMsg] = useState<string | null>(null);
  const [draftTitle, setDraftTitle] = useState("");
  const [draftHook, setDraftHook] = useState("");
  const [draftDescription, setDraftDescription] = useState("");
  const [draftHashtags, setDraftHashtags] = useState("");
  const [generatedOverride, setGeneratedOverride] = useState<{
    title?: string;
    hook?: string;
    description?: string;
    hashtags?: string[];
    transcript?: string;
  } | null>(null);
  const [prevItemKey, setPrevItemKey] = useState<string | null>(null);
  const requestAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => requestAbortRef.current?.abort();
  }, []);

  useEffect(() => {
    if (!item) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [item, onClose]);

  // Reset generated copy when a different clip is opened (render-adjust pattern,
  // so no state is set from an effect).
  const itemKey = item ? `${item.jobId}:${item.clipId}` : null;
  if (itemKey !== prevItemKey) {
    setPrevItemKey(itemKey);
    setGeneratedOverride(null);
    setAiError(null);
    setEditingCopy(false);
    setManualError(null);
    setSavedMsg(null);
  }

  if (!item) return null;

  const videoUrl = clipVideoUrl(item);
  const posterUrl = resolveClipPoster(item);
  const downloadUrl = clipDownloadUrl(item);
  const durationSec = Math.max(
    0,
    Math.round(item.duration || (item.end ?? 0) - (item.start ?? 0)),
  );
  const score = clipScore(item);

  const title =
    generatedOverride?.title ||
    item.title ||
    item.clip.title ||
    item.clip.hook ||
    "Untitled Clip";
  const hook = generatedOverride?.hook || item.clip.hook || "";
  const description =
    generatedOverride?.description ||
    item.clip.description ||
    item.clip.summary ||
    "Click 'Generate with AI' to create a summary description for this clip.";
  const caption =
    generatedOverride?.transcript ||
    item.clip.transcript ||
    item.clip.caption ||
    item.clip.text ||
    "No transcript available yet.";

  const rawTags: string[] = Array.isArray(generatedOverride?.hashtags)
    ? generatedOverride.hashtags
    : Array.isArray(item.clip.hashtags)
      ? item.clip.hashtags
      : Array.isArray(item.clip.tags)
        ? item.clip.tags
        : typeof item.clip.hashtags === "string"
          ? item.clip.hashtags.split(/\s+/).filter(Boolean)
          : [];
  const hashtags = rawTags.map((t) => (t.startsWith("#") ? t : `#${t}`));

  const copyText = async (label: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedField(label);
      setTimeout(() => setCopiedField(null), 1800);
    } catch {
      // Ignore clipboard failure
    }
  };

  const handleGenerateWithAi = async () => {
    if (!item || aiGenerating) return;
    setAiGenerating(true);
    setAiError(null);
    requestAbortRef.current?.abort();
    const controller = new AbortController();
    requestAbortRef.current = controller;
    try {
      const data = await apiFetch<{
        title?: string;
        hook?: string;
        description?: string;
        hashtags?: string[];
        transcript?: string;
      }>(
        `/api/jobs/${encodeURIComponent(item.jobId)}/clips/${encodeURIComponent(item.clipId)}/generate-copy`,
        { method: "POST", signal: controller.signal },
      );
      setGeneratedOverride({
        title: data.title,
        hook: data.hook,
        description: data.description,
        hashtags: data.hashtags,
        transcript: data.transcript,
      });
      setEditingCopy(false);
      setSavedMsg("New copy saved.");
      onCopySaved?.();
    } catch (err) {
      setAiError(
        err instanceof Error ? err.message : "Failed to generate AI copy",
      );
    } finally {
      setAiGenerating(false);
    }
  };

  const startEditingCopy = () => {
    setDraftTitle(title);
    setDraftHook(hook);
    setDraftDescription(
      description.startsWith("Click 'Generate with AI'") ? "" : description,
    );
    setDraftHashtags(hashtags.join(" "));
    setManualError(null);
    setSavedMsg(null);
    setEditingCopy(true);
  };

  const handleSaveCopy = async () => {
    if (!item || savingCopy) return;
    setSavingCopy(true);
    setManualError(null);
    setSavedMsg(null);
    requestAbortRef.current?.abort();
    const controller = new AbortController();
    requestAbortRef.current = controller;
    try {
      const data = await apiFetch<{
        title?: string;
        hook?: string;
        description?: string;
        hashtags?: string[];
        transcript?: string;
      }>(
        `/api/jobs/${encodeURIComponent(item.jobId)}/clips/${encodeURIComponent(item.clipId)}/text`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: controller.signal,
          body: JSON.stringify({
            title: draftTitle.trim(),
            hook: draftHook.trim(),
            description: draftDescription.trim(),
            hashtags: draftHashtags
              .split(/[\s,]+/)
              .map((t) => t.replace(/^#/, ""))
              .filter(Boolean),
          }),
        },
      );
      setGeneratedOverride({
        title: data.title,
        hook: data.hook,
        description: data.description,
        hashtags: data.hashtags,
        transcript: data.transcript || undefined,
      });
      setEditingCopy(false);
      setSavedMsg("Saved.");
      onCopySaved?.();
    } catch (err) {
      setManualError(
        err instanceof Error ? err.message : "Failed to save copy",
      );
    } finally {
      setSavingCopy(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onClick={onClose}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-xs p-4 md:p-6"
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-5xl max-h-[90vh] bg-surface-1 border border-line rounded-2xl overflow-hidden grid grid-cols-1 lg:grid-cols-12"
      >
        {/* Left: Video Player */}
        <div className="lg:col-span-6 bg-black flex flex-col justify-between border-b lg:border-b-0 lg:border-r border-line">
          <div className="relative flex-1 flex items-center justify-center min-h-70 lg:min-h-120 bg-black">
            {videoUrl ? (
              <video
                src={videoUrl}
                poster={posterUrl}
                controls
                autoPlay
                playsInline
                className="w-full h-full max-h-[75vh] object-contain"
              />
            ) : (
              <img
                src={posterUrl}
                alt={title}
                className="w-full h-full max-h-[75vh] object-contain"
              />
            )}
          </div>

          <div className="p-3 bg-surface-2 border-t border-line flex items-center justify-between gap-2">
            <button
              type="button"
              onClick={() => {
                onClose();
                navigate(
                  `/app/studio?job=${encodeURIComponent(item.jobId)}&clip=${encodeURIComponent(item.clipId)}`,
                );
              }}
              className="btn-secondary inline-flex items-center gap-1.5 text-xs"
            >
              <Scissors size={14} />
              Open in Studio
            </button>
            <div className="flex items-center gap-2">
              {downloadUrl && (
                <a
                  href={downloadUrl}
                  download
                  className="btn-secondary inline-flex items-center gap-1.5 text-xs"
                >
                  <Download size={14} />
                  Download
                </a>
              )}
              <button
                type="button"
                onClick={() =>
                  void copyText(
                    "link",
                    `${window.location.origin}/app/studio?job=${encodeURIComponent(item.jobId)}&clip=${encodeURIComponent(item.clipId)}`,
                  )
                }
                className="btn-secondary inline-flex items-center gap-1.5 text-xs"
              >
                {copiedField === "link" ? (
                  <Check size={14} />
                ) : (
                  <Share2 size={14} />
                )}
                {copiedField === "link" ? "Copied" : "Share"}
              </button>
            </div>
          </div>
        </div>

        {/* Right: Title, Description, Caption, Hashtags & Metadata */}
        <div className="lg:col-span-6 flex flex-col max-h-[90vh] min-w-0">
          <div className="p-5 border-b border-line space-y-3">
            {/* Top Row: Creator / Duration / Score + Action Buttons */}
            <div className="flex items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2 text-xs text-fg-secondary min-w-0">
                <span className="uppercase tracking-wider font-semibold truncate">
                  {item.creator ? item.creator : "General"}
                </span>
                <span>•</span>
                <span>{formatDuration(durationSec)}</span>
                <span>•</span>
                <span className="inline-flex items-center gap-1 text-primary-400 font-semibold">
                  <Sparkles size={12} /> Score {score}
                </span>
              </div>

              <div className="flex items-center gap-2 shrink-0">
                {!editingCopy && (
                  <button
                    type="button"
                    onClick={startEditingCopy}
                    className="px-3 py-1.5 rounded-lg border border-line bg-surface-2 text-fg-secondary hover:text-fg text-xs font-semibold inline-flex items-center gap-1.5 transition-colors whitespace-nowrap"
                  >
                    <Pencil size={13} />
                    Edit copy
                  </button>
                )}
                <button
                  type="button"
                  disabled={aiGenerating || editingCopy}
                  onClick={() => void handleGenerateWithAi()}
                  className="px-3 py-1.5 rounded-lg bg-primary-400 hover:bg-primary-hover text-ink text-xs font-semibold inline-flex items-center gap-1.5 disabled:opacity-50 transition-colors whitespace-nowrap"
                >
                  <Sparkles size={13} />
                  {aiGenerating ? "Generating..." : "Generate with AI"}
                </button>
                <button
                  type="button"
                  onClick={onClose}
                  aria-label="Close modal"
                  className="p-1.5 rounded-lg border border-line bg-surface-2 text-fg-secondary hover:text-fg shrink-0"
                >
                  <X size={16} />
                </button>
              </div>
            </div>

            {/* Full-Width Title & Hook Badge */}
            {editingCopy ? (
              <div className="space-y-2">
                <label
                  className="block text-xs font-semibold uppercase tracking-wider text-fg-muted"
                  htmlFor="clip-copy-title"
                >
                  Title
                </label>
                <input
                  id="clip-copy-title"
                  className="input w-full"
                  value={draftTitle}
                  onChange={(e) => setDraftTitle(e.target.value)}
                  maxLength={100}
                />
                <label
                  className="block text-xs font-semibold uppercase tracking-wider text-fg-muted"
                  htmlFor="clip-copy-hook"
                >
                  Hook
                </label>
                <input
                  id="clip-copy-hook"
                  className="input w-full"
                  value={draftHook}
                  onChange={(e) => setDraftHook(e.target.value)}
                  maxLength={80}
                />
                <div className="flex items-center gap-2 pt-1">
                  <button
                    type="button"
                    disabled={savingCopy}
                    onClick={() => void handleSaveCopy()}
                    className="btn-primary inline-flex items-center gap-1.5 text-xs disabled:opacity-50"
                  >
                    {savingCopy ? "Saving..." : "Save copy"}
                  </button>
                  <button
                    type="button"
                    disabled={savingCopy}
                    onClick={() => {
                      setEditingCopy(false);
                      setManualError(null);
                    }}
                    className="btn-secondary text-xs disabled:opacity-50"
                  >
                    Cancel
                  </button>
                </div>
              </div>
            ) : (
              <div className="space-y-1.5">
                <h2 className="text-lg font-bold text-fg leading-snug wrap-break-word">
                  {title}
                </h2>
                {hook && (
                  <div className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-md bg-surface-2 border border-line text-[11px] font-semibold uppercase tracking-wide text-primary-400">
                    Hook: {hook}
                  </div>
                )}
              </div>
            )}

            {/* Full-Width Error Banner (never squishes title) */}
            {aiError && (
              <div className="rounded-lg border border-danger/60 bg-surface-2 px-3 py-2 text-xs text-danger leading-relaxed">
                {aiError}
              </div>
            )}
            {manualError && (
              <div className="rounded-lg border border-danger/60 bg-surface-2 px-3 py-2 text-xs text-danger leading-relaxed">
                {manualError}
              </div>
            )}
            {savedMsg && !editingCopy && (
              <div
                className="rounded-lg border border-primary-400/60 bg-surface-2 px-3 py-2 text-xs text-primary-400 leading-relaxed"
                role="status"
              >
                {savedMsg}
              </div>
            )}
          </div>

          <div className="p-5 overflow-y-auto space-y-5 flex-1 text-sm">
            {/* Description */}
            {editingCopy ? (
              <div className="space-y-1.5">
                <label
                  className="block text-xs font-semibold uppercase tracking-wider text-fg-muted"
                  htmlFor="clip-copy-desc"
                >
                  Description
                </label>
                <textarea
                  id="clip-copy-desc"
                  className="input w-full min-h-20"
                  value={draftDescription}
                  onChange={(e) => setDraftDescription(e.target.value)}
                  maxLength={2000}
                  rows={4}
                />
              </div>
            ) : (
              <div className="space-y-1.5">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
                    Description
                  </span>
                  <button
                    type="button"
                    onClick={() => void copyText("desc", description)}
                    className="text-xs text-primary-400 hover:underline inline-flex items-center gap-1"
                  >
                    {copiedField === "desc" ? (
                      <Check size={12} />
                    ) : (
                      <Copy size={12} />
                    )}
                    {copiedField === "desc" ? "Copied" : "Copy"}
                  </button>
                </div>
                <p className="text-fg-secondary bg-surface-2 border border-line rounded-xl p-3 leading-relaxed">
                  {description}
                </p>
              </div>
            )}

            {/* Caption / Transcript */}
            <div className="space-y-1.5">
              <div className="flex items-center justify-between">
                <span className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
                  Caption / Transcript
                </span>
                <button
                  type="button"
                  onClick={() => void copyText("caption", caption)}
                  className="text-xs text-primary-400 hover:underline inline-flex items-center gap-1"
                >
                  {copiedField === "caption" ? (
                    <Check size={12} />
                  ) : (
                    <Copy size={12} />
                  )}
                  {copiedField === "caption" ? "Copied" : "Copy"}
                </button>
              </div>
              <p className="text-fg-secondary bg-surface-2 border border-line rounded-xl p-3 leading-relaxed whitespace-pre-wrap">
                {caption}
              </p>
            </div>

            {/* Hashtags */}
            {editingCopy ? (
              <div className="space-y-1.5">
                <label
                  className="block text-xs font-semibold uppercase tracking-wider text-fg-muted"
                  htmlFor="clip-copy-tags"
                >
                  Hashtags (space or comma separated, no # needed)
                </label>
                <input
                  id="clip-copy-tags"
                  className="input w-full"
                  value={draftHashtags}
                  onChange={(e) => setDraftHashtags(e.target.value)}
                  maxLength={300}
                  placeholder="#shorts #clips #viral"
                />
              </div>
            ) : (
              <div className="space-y-1.5">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
                    Hashtags
                  </span>
                  {hashtags.length > 0 && (
                    <button
                      type="button"
                      onClick={() => void copyText("tags", hashtags.join(" "))}
                      className="text-xs text-primary-400 hover:underline inline-flex items-center gap-1"
                    >
                      {copiedField === "tags" ? (
                        <Check size={12} />
                      ) : (
                        <Copy size={12} />
                      )}
                      {copiedField === "tags" ? "Copied" : "Copy all"}
                    </button>
                  )}
                </div>
                {hashtags.length > 0 ? (
                  <div className="flex flex-wrap gap-1.5">
                    {hashtags.map((tag) => (
                      <span
                        key={tag}
                        className="px-2.5 py-1 rounded-full text-xs font-medium bg-surface-2 border border-line text-primary-400"
                      >
                        {tag}
                      </span>
                    ))}
                  </div>
                ) : (
                  <p className="text-xs text-fg-muted">
                    #shorts #clips #viral #highlights
                  </p>
                )}
              </div>
            )}

            {/* Clip Details Grid */}
            <div className="grid grid-cols-2 gap-3 pt-1">
              <div className="bg-surface-2 border border-line rounded-xl p-3">
                <div className="text-[11px] uppercase text-fg-muted">
                  Status
                </div>
                <div className="text-xs font-semibold text-fg mt-0.5 capitalize">
                  {item.clip.status || "Ready"}
                </div>
              </div>
              <div className="bg-surface-2 border border-line rounded-xl p-3">
                <div className="text-[11px] uppercase text-fg-muted">
                  Aspect Ratio
                </div>
                <div className="text-xs font-semibold text-fg mt-0.5">
                  {item.clip.ratio || "9:16"}
                </div>
              </div>
              <div className="bg-surface-2 border border-line rounded-xl p-3">
                <div className="text-[11px] uppercase text-fg-muted">
                  Time Range
                </div>
                <div className="text-xs font-semibold text-fg mt-0.5 font-mono">
                  {Math.round(item.start ?? 0)}s – {Math.round(item.end ?? 0)}s
                </div>
              </div>
              <div className="bg-surface-2 border border-line rounded-xl p-3">
                <div className="text-[11px] uppercase text-fg-muted">
                  Clip ID
                </div>
                <div className="text-xs font-semibold text-fg mt-0.5 font-mono truncate">
                  {item.clipId}
                </div>
              </div>
            </div>
          </div>

          {(onPost || onReject) && (
            <div className="p-4 border-t border-line bg-surface-2 flex items-center gap-3">
              {onReject && (
                <button
                  type="button"
                  onClick={() => {
                    onClose();
                    onReject(item);
                  }}
                  className="btn-secondary flex-1"
                >
                  Reject
                </button>
              )}
              {onPost && (
                <button
                  type="button"
                  onClick={() => {
                    onClose();
                    onPost(item);
                  }}
                  className="btn-primary flex-1"
                >
                  Post Clip
                </button>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

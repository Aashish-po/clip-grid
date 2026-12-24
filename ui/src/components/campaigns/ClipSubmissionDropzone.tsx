/* Dual-source clip submission adder: direct upload with client-side video metadata probe, or existing ClipGrid render picker. */

import { useEffect, useMemo, useRef, useState } from "react";
import type { DragEvent } from "react";
import { Check, Film, Upload } from "lucide-react";
import {
  formatClipDuration,
  getCompletedJobs,
  type CompletedJobRecord,
} from "../../api/campaigns";

export interface SelectedClipMetadata {
  width?: number;
  height?: number;
  duration?: number;
  label?: string;
}

interface ClipSubmissionDropzoneProps {
  maxClipMb: number;
  uploadProgress: Record<string, number>;
  busy?: boolean;
  onUploadFile: (file: File, tempId: string) => Promise<void>;
  onAttachJobClip: (jobId: string, clipId: string) => Promise<void>;
  onMetadataChange?: (meta: SelectedClipMetadata | null) => void;
  onSubModalChange?: (active: boolean) => void;
}

interface RenderOption {
  jobId: string;
  jobTitle: string;
  clipId: string;
  title: string;
  duration?: number;
  width?: number;
  height?: number;
  thumb?: string;
}

const ALLOWED_VIDEO_MIMES = new Set([
  "video/mp4",
  "video/quicktime",
  "video/webm",
]);

function probeLocalVideo(file: File): Promise<SelectedClipMetadata> {
  return new Promise((resolve) => {
    if (!(file instanceof Blob) || !ALLOWED_VIDEO_MIMES.has(file.type)) {
      resolve({ label: file.name });
      return;
    }

    const objectUrl = URL.createObjectURL(file);
    const video = document.createElement("video");
    video.preload = "metadata";

    const cleanup = () => {
      video.pause();
      video.removeAttribute("src");
      video.load();
      URL.revokeObjectURL(objectUrl);
    };

    const timeout = window.setTimeout(() => {
      cleanup();
      resolve({ label: file.name });
    }, 4000);

    video.onloadedmetadata = () => {
      window.clearTimeout(timeout);
      const result: SelectedClipMetadata = {
        width: video.videoWidth || undefined,
        height: video.videoHeight || undefined,
        duration: Number.isFinite(video.duration)
          ? Math.round(video.duration * 10) / 10
          : undefined,
        label: file.name,
      };
      cleanup();
      resolve(result);
    };

    video.onerror = () => {
      window.clearTimeout(timeout);
      cleanup();
      resolve({ label: file.name });
    };

    try {
      const parsed = new URL(objectUrl);
      if (parsed.protocol === "blob:") {
        video.src = parsed.href; // codeql[js/xss-through-dom]
      }
    } catch {
      cleanup();
      resolve({ label: file.name });
    }
  });
}

export default function ClipSubmissionDropzone({
  maxClipMb,
  uploadProgress,
  busy = false,
  onUploadFile,
  onAttachJobClip,
  onMetadataChange,
  onSubModalChange,
}: ClipSubmissionDropzoneProps) {
  const [mode, setMode] = useState<"upload" | "library">("upload");
  const [dragging, setDragging] = useState(false);
  const [pendingFile, setPendingFile] = useState<File | null>(null);
  const [localError, setLocalError] = useState("");
  const [jobsList, setJobsList] = useState<CompletedJobRecord[]>([]);
  const [jobsLoading, setJobsLoading] = useState(false);
  const [jobsLoaded, setJobsLoaded] = useState(false);
  const [attachingKey, setAttachingKey] = useState("");
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    onSubModalChange?.(Boolean(pendingFile) || mode === "library");
  }, [mode, onSubModalChange, pendingFile]);

  useEffect(() => {
    if (mode !== "library" || jobsLoaded) return;
    const controller = new AbortController();
    let active = true;
    const loadJobs = async () => {
      setJobsLoading(true);
      setLocalError("");
      try {
        const rows = await getCompletedJobs(20, controller.signal);
        if (active && !controller.signal.aborted) {
          setJobsList(Array.isArray(rows) ? rows : []);
          setJobsLoaded(true);
        }
      } catch (reason: unknown) {
        if (active && !controller.signal.aborted) {
          setLocalError(
            reason instanceof Error
              ? reason.message
              : "Couldn't load your completed clips.",
          );
        }
      } finally {
        if (active && !controller.signal.aborted) setJobsLoading(false);
      }
    };
    const timer = window.setTimeout(() => void loadJobs(), 0);
    return () => {
      active = false;
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [jobsLoaded, mode]);

  const clipOptions = useMemo<RenderOption[]>(() => {
    const out: RenderOption[] = [];
    for (const job of jobsList) {
      for (const clip of job.clips || []) {
        if (clip.status !== "done" || clip.rejected) continue;
        const duration =
          clip.duration ??
          (clip.start !== undefined && clip.end !== undefined
            ? Math.max(0, clip.end - clip.start)
            : undefined);
        const rawMedia = clip.cover || clip.thumb || "clip.jpg";
        const safeJobId = /^[A-Za-z0-9_-]+$/.test(job.id) ? job.id : "";
        const safeMedia =
          typeof rawMedia === "string" &&
          /^[A-Za-z0-9_./-]+$/.test(rawMedia) &&
          !rawMedia.includes("..")
            ? rawMedia.replace(/^\/+/, "")
            : "clip.jpg";
        const thumb = safeJobId ? `/media/${safeJobId}/${safeMedia}` : "";
        out.push({
          jobId: job.id,
          jobTitle: job.title || job.source?.name || "ClipGrid video",
          clipId: clip.id,
          title: clip.title || clip.hook || "Rendered clip",
          duration,
          width: clip.width,
          height: clip.height,
          thumb,
        });
      }
    }
    return out;
  }, [jobsList]);

  const activeUploads = Object.entries(uploadProgress);

  const stageFile = async (file: File) => {
    setLocalError("");
    const ext = file.name.split(".").pop()?.toLowerCase() || "";
    if (!["mp4", "mov", "webm"].includes(ext)) {
      setLocalError("Choose an .mp4 or .mov video file.");
      return;
    }
    if (file.size > maxClipMb * 1024 * 1024) {
      setLocalError(`That clip is too large. The limit is ${maxClipMb} MB.`);
      return;
    }
    setPendingFile(file);
    const meta = await probeLocalVideo(file);
    onMetadataChange?.(meta);
  };

  const handleConfirmUpload = async () => {
    if (!pendingFile) return;
    const file = pendingFile;
    const tempId = `${file.name}-${Date.now()}`;
    setPendingFile(null);
    setLocalError("");
    await onUploadFile(file, tempId);
  };

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragging(false);
    const file = event.dataTransfer.files?.[0];
    if (file) void stageFile(file);
  };

  const handleAttach = async (option: RenderOption) => {
    const key = `${option.jobId}:${option.clipId}`;
    setAttachingKey(key);
    setLocalError("");
    onMetadataChange?.({
      width: option.width,
      height: option.height,
      duration: option.duration,
      label: option.title,
    });
    try {
      await onAttachJobClip(option.jobId, option.clipId);
    } finally {
      setAttachingKey("");
    }
  };

  return (
    <div className="campaign-dropzone-wrap">
      <div
        className="campaign-subtabs"
        role="tablist"
        aria-label="Add clip source"
      >
        <button
          type="button"
          role="tab"
          aria-selected={mode === "upload"}
          onClick={() => setMode("upload")}
        >
          <Upload size={14} aria-hidden="true" /> Upload file
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={mode === "library"}
          onClick={() => setMode("library")}
        >
          <Film size={14} aria-hidden="true" /> Pick from ClipGrid renders
        </button>
      </div>

      {mode === "upload" ? (
        <div
          className={`campaign-dropzone${dragging ? " is-dragging" : ""}`}
          onDragOver={(event) => {
            event.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={handleDrop}
        >
          <Upload size={20} aria-hidden="true" />
          <p>
            Drop an <strong>.mp4</strong> or <strong>.mov</strong> clip here
          </p>
          <small>Up to {maxClipMb} MB per clip</small>
          <input
            ref={inputRef}
            type="file"
            accept=".mp4,.mov,.webm,video/mp4,video/quicktime,video/webm"
            className="sr-only"
            aria-label="Upload clip video file"
            disabled={busy}
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) void stageFile(file);
              event.currentTarget.value = "";
            }}
          />
          <button
            type="button"
            className="btn-secondary"
            disabled={busy}
            onClick={() => inputRef.current?.click()}
          >
            Choose video
          </button>

          {pendingFile && (
            <div className="campaign-upload-confirm">
              <span>Ready to upload: {pendingFile.name}</span>
              <div className="campaign-upload-confirm-actions">
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => {
                    setPendingFile(null);
                    onMetadataChange?.(null);
                  }}
                >
                  Cancel
                </button>
                <button
                  type="button"
                  className="btn-primary"
                  onClick={() => void handleConfirmUpload()}
                >
                  Upload clip
                </button>
              </div>
            </div>
          )}
        </div>
      ) : (
        <div className="campaign-render-picker">
          {jobsLoading ? (
            <p className="campaign-muted-note">Loading completed clips…</p>
          ) : clipOptions.length === 0 ? (
            <p className="campaign-muted-note">
              No completed ClipGrid renders yet. Upload a clip or render one in
              Studio first.
            </p>
          ) : (
            <div className="campaign-render-list">
              {clipOptions.map((option) => {
                const key = `${option.jobId}:${option.clipId}`;
                const attaching = attachingKey === key;
                return (
                  <div className="campaign-render-item" key={key}>
                    <img src={option.thumb} alt="" loading="lazy" />
                    <div className="campaign-render-copy">
                      <strong>{option.title}</strong>
                      <span>
                        {option.jobTitle} ·{" "}
                        {formatClipDuration(option.duration)}
                      </span>
                    </div>
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={busy || Boolean(attachingKey)}
                      onClick={() => void handleAttach(option)}
                    >
                      <Check size={14} aria-hidden="true" />{" "}
                      {attaching ? "Adding…" : "Attach"}
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {activeUploads.length > 0 && (
        <div className="campaign-upload-progress-list" aria-live="polite">
          {activeUploads.map(([tempId, pct]) => {
            const safePct = Math.max(
              0,
              Math.min(100, Math.round(Number(pct) || 0)),
            );
            return (
              <div className="campaign-upload-progress" key={tempId}>
                <span>Uploading… {safePct}%</span>
                <div className="campaign-progress">
                  <span style={{ width: `${safePct}%` }} />
                </div>
              </div>
            );
          })}
        </div>
      )}

      {localError && (
        <p className="campaign-form-error" role="alert">
          {localError}
        </p>
      )}
    </div>
  );
}

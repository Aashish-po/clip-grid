export interface ClipItem {
  /** Job identity (full key = jobId:clipId) */
  jobId: string;
  /** Clip identity within a job */
  clipId: string;
  /** Clip version from the server */
  clipVersion: number;
  /** Full clip metadata from the source */
  clip: {
    id: string;
    start: number;
    end: number;
    file?: string;
    thumb?: string;
    cover?: string;
    hook?: string;
    title?: string;
    score?: number;
    [key: string]: any;
  };
  /** Creator user ID from the owning job */
  creator: string | null;
  /** Display title */
  title: string;
  /** AI quality score */
  score: number;
  /** Computed duration in seconds */
  duration: number;
  /** Source media file path */
  file?: string;
  /** Clip start timestamp (seconds) */
  start: number;
  /** Clip end timestamp (seconds) */
  end: number;
}

/** Full identity key: "jobId:clipId" */
export const clipKey = (jobId: string, clipId: string): string =>
  `${jobId}:${clipId}`;

/** Format seconds as "Mm Ss" or "Ss" */
export const formatDuration = (secs: number): string => {
  const m = Math.floor(secs / 60);
  const s = Math.round(secs % 60);
  return m > 0 ? `${m}m ${s}s` : `${s}s`;
};

/** Thumbnail URL — prefers the clip's cover frame (clip.jpg), falls back to job-level thumb */
export const clipThumbUrl = (item: ClipItem): string =>
  item.clip.cover
    ? `/media/${item.jobId}/${item.clip.cover}`
    : item.clip.thumb
      ? `/media/${item.jobId}/${item.clip.thumb}`
      : `/media/${item.jobId}/clip.jpg`;

/** Resolves clip.jpg reliably even if item.clip.cover is unset */
export function resolveClipPoster(item: ClipItem): string {
  if (item.clip?.cover) {
    return item.clip.cover.startsWith("/") || item.clip.cover.startsWith("http")
      ? item.clip.cover
      : `/media/${item.jobId}/${item.clip.cover}`;
  }
  if (item.clip?.thumb) {
    return item.clip.thumb.startsWith("/") || item.clip.thumb.startsWith("http")
      ? item.clip.thumb
      : `/media/${item.jobId}/${item.clip.thumb}`;
  }
  return `/media/${item.jobId}/clip.jpg`;
}

/** Download URL for the source media file, or null if unavailable */
export const clipDownloadUrl = (item: ClipItem): string | null => {
  if (!item.clip.file) return null;
  const filename = item.clip.file.split("/").pop();
  if (!filename) return null;
  return `/media/${item.jobId}/${filename}?download=1`;
};

/** Video URL for preview playback */
export const clipVideoUrl = (item: ClipItem): string | null => {
  if (!item.clip.file) return null;
  if (item.clip.file.startsWith("/") || item.clip.file.startsWith("http")) {
    return item.clip.file;
  }
  return `/media/${item.jobId}/${item.clip.file}`;
};

/** Rounded AI score (default 0) */
export const clipScore = (item: ClipItem): number =>
  Math.round(item.clip.score || 0);

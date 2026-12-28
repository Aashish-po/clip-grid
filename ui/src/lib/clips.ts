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

/** Video URL for preview playback. Absolute URLs are blocked by the page CSP, so only same-origin paths are returned. */
export const clipVideoUrl = (item: ClipItem): string | null => {
  if (!item.clip.file) return null;
  if (item.clip.file.startsWith("/")) return item.clip.file;
  if (/^https?:\/\//i.test(item.clip.file)) return null;
  return `/media/${item.jobId}/${item.clip.file}`;
};

/** Rounded AI score (default 0) */
export const clipScore = (item: ClipItem): number =>
  Math.round(item.clip.score || 0);

/** Clip with the coarse source category reported by the API. */
export type SourcedClip = ClipItem & { sourceKind?: string };

const SOURCE_KIND_LABELS: Record<string, string> = {
  youtube_video: "YouTube videos",
  youtube_live: "YouTube live",
  twitch_video: "Twitch videos",
  twitch_live: "Twitch live",
  kick_video: "Kick videos",
  kick_live: "Kick live",
  tiktok_video: "TikTok videos",
  tiktok_live: "TikTok live",
  instagram_video: "Instagram videos",
  instagram_live: "Instagram live",
  facebook_video: "Facebook videos",
  facebook_live: "Facebook live",
  x_video: "X videos",
  x_live: "X live",
  rumble_video: "Rumble videos",
  rumble_live: "Rumble live",
  vimeo_video: "Vimeo videos",
  vimeo_live: "Vimeo live",
  trovo_video: "Trovo videos",
  trovo_live: "Trovo live",
  dlive_video: "DLive videos",
  dlive_live: "DLive live",
  bilibili_video: "Bilibili videos",
  bilibili_live: "Bilibili live",
  upload: "Uploaded files",
  live: "Other live streams",
  other: "Other links",
};

const SOURCE_KIND_ORDER = Object.keys(SOURCE_KIND_LABELS);

export const sourceKindLabel = (kind?: string): string => {
  if (!kind) return SOURCE_KIND_LABELS.other;
  const known = SOURCE_KIND_LABELS[kind];
  if (known) return known;
  const [platform, mode] = kind.split("_");
  if (!platform || !mode) return SOURCE_KIND_LABELS.other;
  const name = platform.charAt(0).toUpperCase() + platform.slice(1);
  return mode === "live" ? `${name} live` : `${name} videos`;
};

export interface ClipGroup<T> {
  key: string;
  label: string;
  items: T[];
}

/** Group clips by source kind, or return one unlabeled group when off. */
export function groupClipsBySource<T extends SourcedClip>(
  clips: T[],
  grouped: boolean,
): ClipGroup<T>[] {
  if (!grouped) return [{ key: "all", label: "", items: clips }];
  const groups = new Map<string, T[]>();
  for (const clip of clips) {
    const key = clip.sourceKind || "other";
    const bucket = groups.get(key);
    if (bucket) bucket.push(clip);
    else groups.set(key, [clip]);
  }
  const rank = (key: string) => {
    const index = SOURCE_KIND_ORDER.indexOf(key);
    return index === -1 ? SOURCE_KIND_ORDER.length : index;
  };
  return [...groups.entries()]
    .sort(([a], [b]) => rank(a) - rank(b))
    .map(([key, items]) => ({ key, label: sourceKindLabel(key), items }));
}

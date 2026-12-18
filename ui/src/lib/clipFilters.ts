/* Status, source, ratio, and tag filter definitions shared by Inbox and Library. */

export type StatusFilter = "all" | "draft" | "ready" | "scheduled" | "published";
export type SourceFilter =
  | "all"
  | "youtube"
  | "twitch"
  | "kick"
  | "tiktok"
  | "instagram"
  | "facebook"
  | "x"
  | "rumble"
  | "vimeo";
export type RatioFilter = "all" | "9:16" | "1:1";

export interface FilterState {
  status: StatusFilter;
  source: SourceFilter;
  ratio: RatioFilter;
  tag: string;
}

export type FilterKey = keyof FilterState;

export const FILTER_KEYS: FilterKey[] = ["status", "source", "ratio", "tag"];

const STATUS_FILTERS = new Set<StatusFilter>([
  "all",
  "draft",
  "ready",
  "scheduled",
  "published",
]);
const SOURCE_FILTERS = new Set<SourceFilter>([
  "all",
  "youtube",
  "twitch",
  "kick",
  "tiktok",
  "instagram",
  "facebook",
  "x",
  "rumble",
  "vimeo",
]);
const RATIO_FILTERS = new Set<RatioFilter>(["all", "9:16", "1:1"]);
const TAG_FILTERS = new Set([
  "all",
  "viral",
  "energy",
  "funny",
  "tutorial",
  "highlight",
  "trending",
]);

export function parseFilter<T extends string>(
  value: string | null,
  allowed: Set<T>,
  fallback: T,
): T {
  return value && allowed.has(value as T) ? (value as T) : fallback;
}

export function readFilters(params: URLSearchParams): FilterState {
  return {
    status: parseFilter(params.get("status"), STATUS_FILTERS, "all"),
    source: parseFilter(params.get("source"), SOURCE_FILTERS, "all"),
    ratio: parseFilter(params.get("ratio"), RATIO_FILTERS, "all"),
    tag: parseFilter(params.get("tag"), TAG_FILTERS, "all"),
  };
}

export function isSupportedFilter(key: FilterKey, value: string): boolean {
  switch (key) {
    case "status":
      return STATUS_FILTERS.has(value as StatusFilter);
    case "source":
      return SOURCE_FILTERS.has(value as SourceFilter);
    case "ratio":
      return RATIO_FILTERS.has(value as RatioFilter);
    case "tag":
      return TAG_FILTERS.has(value);
  }
}

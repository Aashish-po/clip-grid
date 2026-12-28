/* Typed API client and shared contracts for Campaigns, participation, submissions, and earnings. */

import { ApiError, apiFetch } from "../lib/api";

export type CampaignTab = "find" | "mine" | "joined" | "earnings";

export type MembershipStatus = "joined" | "submitted" | "approved" | "paid";

export type SubmissionPlatform = "youtube" | "instagram" | "tiktok";

export type SubmissionStatus =
  | "draft"
  | "ready"
  | "posted"
  | "verified"
  | "rejected";

export type EarningsStatus =
  | "estimated"
  | "pending_review"
  | "payable"
  | "paid";

export type EarningsSource = "manual" | "connector" | "webhook";

export interface CampaignMembershipSummary {
  status: MembershipStatus;
  joined_at: string;
  submission_count?: number;
}

export interface Campaign {
  key: string;
  source: "contentrewards" | "own" | string;
  id: string;
  title: string;
  brand: string;
  category: string;
  about: string;
  brief: string;
  rate: number;
  cpm_cents?: number;
  pool: boolean;
  budget: number;
  spent: number;
  left: number;
  creators: number;
  platforms: string[];
  verified: boolean;
  apply: boolean;
  launched: number;
  thumb: string;
  logo: string;
  url: string;
  mine: boolean;
  ready: boolean;
  hashtags: string[];
  allowed_channels?: AllowedChannel[];
  alt_sources?: string[];
  sources_list?: string[];
  color: number;
  imported_id: string;
  pay?: {
    platform: string;
    rate: number;
    min_payout: number;
    max_payout: number;
  }[];
  membership?: CampaignMembershipSummary;
}

export interface CampaignSubmission {
  id: string;
  campaign_key: string;
  source_kind: "upload" | "job_clip" | "auto";
  job_id?: string | null;
  clip_id?: string | null;
  video_url: string;
  platform?: SubmissionPlatform | string | null;
  post_url?: string | null;
  source_url?: string | null;
  status: SubmissionStatus;
  earnings_status?: EarningsStatus;
  earnings_source?: EarningsSource;
  width?: number | null;
  height?: number | null;
  duration?: number | null;
  views: number;
  estimated_cents: number;
  created_at: string;
  updated_at?: string;
}

export interface CampaignRequirements {
  min_duration_sec?: number;
  max_duration_sec?: number;
  aspect_ratio?: "9:16";
  required_hashtags: string[];
}

export interface CampaignDetail extends Campaign {
  membership?: {
    status: MembershipStatus;
    joined_at: string;
    submissions: CampaignSubmission[];
  };
  requirements?: CampaignRequirements;
}

export interface CampaignList {
  campaigns: Campaign[];
  source: string;
  sources?: Record<string, boolean>;
  own: number;
  public: boolean;
}

export interface AllowedChannel {
  platform: "youtube" | "twitch" | string;
  id: string;
  label?: string;
}

export interface CuratedStream {
  id: string;
  platform: string;
  channel_id: string;
  channel_name: string;
  title: string;
  url: string;
  thumb: string;
  is_live: boolean;
  viewers: number;
  duration_sec: number;
  published_at: string;
}

export interface CampaignStreamsResponse {
  campaign_key: string;
  channels: AllowedChannel[];
  streams: CuratedStream[];
  notes: string[];
}

export interface EarningsDailyPoint {
  date: string;
  amount_cents: number;
  estimated_cents: number;
}

export interface EarningsByCampaign {
  campaign_key: string;
  campaign_title: string;
  brand: string;
  amount_cents: number;
  estimated_cents: number;
  views: number;
  clips: number;
}

export interface EarningsEntry {
  id: string;
  campaign_key: string;
  campaign_title: string;
  brand: string;
  submission_id: string;
  platform: string;
  post_url?: string;
  views: number;
  rpm_cents?: number;
  amount_cents: number;
  currency?: string;
  status: EarningsStatus;
  source: EarningsSource;
  estimated?: boolean;
  updated_at: string;
}

export interface EarningsSummary {
  total_estimated_cents: number;
  total_earned_cents?: number;
  pending_cents: number;
  payable_cents: number;
  available_cents?: number;
  paid_cents: number;
  effective_rpm_cents?: number;
  currency: string;
  daily_series?: EarningsDailyPoint[];
  by_campaign?: EarningsByCampaign[];
  entries: EarningsEntry[];
}

export interface EarningsFilters {
  status?: "" | "all" | EarningsStatus;
  campaign_key?: string;
  from?: string;
  to?: string;
}

export interface JoinCampaignResponse {
  campaign_key: string;
  campaign?: CampaignDetail;
  membership: {
    status: MembershipStatus;
    joined_at: string;
    submissions: CampaignSubmission[];
  };
}

export interface CreatorProfile {
  id: string;
  name: string;
}

export interface JobClipRecord {
  id: string;
  title?: string;
  hook?: string;
  status?: string;
  file?: string;
  cover?: string;
  thumb?: string;
  start?: number;
  end?: number;
  duration?: number;
  width?: number;
  height?: number;
  score?: number;
  version?: number;
  rejected?: boolean;
}

export interface CompletedJobRecord {
  id: string;
  title?: string;
  status?: string;
  created_at?: number;
  source?: {
    name?: string;
    url?: string;
  };
  clips?: JobClipRecord[];
}

export interface ServerLimits {
  max_clip_mb: number;
  max_logo_mb?: number;
}

export function getCampaigns(signal?: AbortSignal) {
  return apiFetch<CampaignList>("/api/campaigns", { signal });
}

export function getCampaign(key: string, signal?: AbortSignal) {
  return apiFetch<CampaignDetail>(`/api/campaigns/${encodeURIComponent(key)}`, {
    signal,
  });
}

export interface ConnectedAccount {
  id: string;
  provider: string;
  external_user_id: string;
  handle: string;
  has_token: boolean;
  has_webhook_secret: boolean;
  verification_code: string;
  status: "pending" | "connected" | "revoked" | string;
  created_at: string;
  updated_at: string;
}

export function getConnectedAccounts(signal?: AbortSignal) {
  return apiFetch<{ accounts: ConnectedAccount[] }>("/api/campaigns/accounts", {
    signal,
  });
}

export function linkConnectedAccount(payload: {
  provider: string;
  external_user_id: string;
  handle?: string;
  webhook_secret?: string;
}) {
  return apiFetch<ConnectedAccount>("/api/campaigns/accounts", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function verifyConnectedAccount(
  accountId: string,
  payload: { code?: string; confirmed?: boolean },
) {
  return apiFetch<ConnectedAccount>(
    `/api/campaigns/accounts/${encodeURIComponent(accountId)}/verify`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  );
}

export function deleteConnectedAccount(accountId: string) {
  return apiFetch<{ ok: boolean }>(
    `/api/campaigns/accounts/${encodeURIComponent(accountId)}`,
    { method: "DELETE" },
  );
}

export function getCampaignStreams(key: string, signal?: AbortSignal) {
  return apiFetch<CampaignStreamsResponse>(
    `/api/campaigns/${encodeURIComponent(key)}/streams`,
    { signal },
  );
}

export function saveCampaign(
  data: Partial<Campaign> & { name?: string; imported_id?: string },
  key?: string,
) {
  return apiFetch<Campaign>(
    key ? `/api/campaigns/${encodeURIComponent(key)}` : "/api/campaigns",
    {
      method: key ? "PUT" : "POST",
      body: JSON.stringify(data),
    },
  );
}

export function deleteCampaign(key: string) {
  return apiFetch<{ ok: boolean }>(
    `/api/campaigns/${encodeURIComponent(key)}`,
    { method: "DELETE" },
  );
}

export function applyCampaign(key: string, creatorId: string) {
  return apiFetch<{ campaign: Campaign; creator: { id: string } }>(
    `/api/campaigns/${encodeURIComponent(key)}/use`,
    {
      method: "POST",
      body: JSON.stringify({ creator_id: creatorId }),
    },
  );
}

export async function uploadCampaignLogo(key: string, file: File) {
  const form = new FormData();
  form.set("file", file);
  return apiFetch<Campaign>(`/api/campaigns/${encodeURIComponent(key)}/logo`, {
    method: "POST",
    body: form,
  });
}

export function joinCampaign(key: string, options?: { auto_import?: boolean }) {
  return apiFetch<JoinCampaignResponse>(
    `/api/campaigns/${encodeURIComponent(key)}/join`,
    {
      method: "POST",
      body: JSON.stringify({ auto_import: options?.auto_import ?? true }),
    },
  );
}

export function leaveCampaign(key: string) {
  return apiFetch<void>(`/api/campaigns/${encodeURIComponent(key)}/join`, {
    method: "DELETE",
  });
}

export function uploadCampaignSubmission(
  key: string,
  file: File,
  meta: {
    platform?: string;
    post_url?: string;
    source_url?: string;
    render_vertical?: boolean;
  } = {},
  onProgress?: (percent: number) => void,
  signal?: AbortSignal,
): Promise<CampaignSubmission> {
  const form = new FormData();
  form.set("file", file);
  if (meta.platform) form.set("platform", meta.platform);
  if (meta.post_url) form.set("post_url", meta.post_url);
  if (meta.source_url) form.set("source_url", meta.source_url);
  if (meta.render_vertical !== undefined) {
    form.set("render_vertical", meta.render_vertical ? "true" : "false");
  }

  return new Promise<CampaignSubmission>((resolve, reject) => {
    if (signal?.aborted) {
      reject(new ApiError("Upload cancelled.", 0));
      return;
    }
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/campaigns/${encodeURIComponent(key)}/submissions`);
    xhr.withCredentials = true;

    const onAbort = () => xhr.abort();
    signal?.addEventListener("abort", onAbort, { once: true });
    const cleanup = () => signal?.removeEventListener("abort", onAbort);

    xhr.upload.addEventListener("progress", (event) => {
      if (event.lengthComputable && onProgress) {
        onProgress(Math.min(100, Math.round((event.loaded / event.total) * 100)));
      }
    });

    xhr.addEventListener("load", () => {
      cleanup();
      let body: unknown;
      try {
        body = xhr.responseText ? JSON.parse(xhr.responseText) : undefined;
      } catch {
        body = undefined;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        onProgress?.(100);
        resolve(body as CampaignSubmission);
        return;
      }
      const record =
        body && typeof body === "object"
          ? (body as Record<string, unknown>)
          : {};
      const message =
        [record.detail, record.error].find(
          (value): value is string => typeof value === "string",
        ) ||
        xhr.statusText ||
        `HTTP ${xhr.status}`;
      reject(new ApiError(message, xhr.status));
    });

    xhr.addEventListener("error", () => {
      cleanup();
      reject(new ApiError("Upload failed. Check your connection and try again.", 0));
    });

    xhr.addEventListener("abort", () => {
      cleanup();
      reject(new ApiError("Upload cancelled.", 0));
    });

    xhr.send(form);
  });
}

export function attachJobClipSubmission(
  key: string,
  payload: {
    job_id: string;
    clip_id: string;
    platform?: string;
    post_url?: string;
  },
) {
  return apiFetch<CampaignSubmission>(
    `/api/campaigns/${encodeURIComponent(key)}/submissions`,
    {
      method: "POST",
      body: JSON.stringify({
        source_kind: "job_clip",
        ...payload,
      }),
    },
  );
}

export function updateCampaignSubmission(
  key: string,
  subId: string,
  patch: {
    platform?: string;
    post_url?: string;
    views?: number;
    status?: "draft" | "ready" | "posted";
  },
) {
  return apiFetch<CampaignSubmission>(
    `/api/campaigns/${encodeURIComponent(key)}/submissions/${encodeURIComponent(subId)}`,
    {
      method: "PATCH",
      body: JSON.stringify(patch),
    },
  );
}

export function deleteCampaignSubmission(key: string, subId: string) {
  return apiFetch<{ ok: boolean }>(
    `/api/campaigns/${encodeURIComponent(key)}/submissions/${encodeURIComponent(subId)}`,
    { method: "DELETE" },
  );
}

function buildEarningsQuery(filters?: EarningsFilters): string {
  const params = new URLSearchParams();
  if (filters?.status && filters.status !== "all") {
    params.set("status", filters.status);
  }
  if (filters?.campaign_key) {
    params.set("campaign_key", filters.campaign_key);
  }
  if (filters?.from) params.set("from", filters.from);
  if (filters?.to) params.set("to", filters.to);
  const qs = params.toString();
  return qs ? `?${qs}` : "";
}

export function getCampaignEarnings(
  filters?: EarningsFilters,
  signal?: AbortSignal,
) {
  return apiFetch<EarningsSummary>(
    `/api/campaigns/earnings${buildEarningsQuery(filters)}`,
    { signal },
  );
}

export function getCampaignEarningsCsvUrl(filters?: EarningsFilters): string {
  return `/api/campaigns/earnings.csv${buildEarningsQuery(filters)}`;
}

export function getCompletedJobs(limit = 20, signal?: AbortSignal) {
  const params = new URLSearchParams({
    status: "done",
    limit: String(limit),
  });
  return apiFetch<CompletedJobRecord[]>(`/api/jobs?${params.toString()}`, {
    signal,
  });
}

export function getCreatorProfiles(signal?: AbortSignal) {
  return apiFetch<CreatorProfile[]>("/api/creator-profiles", { signal });
}

export function getServerLimits(signal?: AbortSignal) {
  return apiFetch<ServerLimits>("/api/status", { signal });
}

export function money(value: number, currency = "USD") {
  return new Intl.NumberFormat(undefined, {
    style: "currency",
    currency,
    maximumFractionDigits: value < 10 ? 2 : 0,
    notation: value >= 10_000 ? "compact" : "standard",
  }).format(value || 0);
}

export function moneyFromCents(cents: number, currency = "USD") {
  const amount = (cents || 0) / 100;
  return new Intl.NumberFormat(undefined, {
    style: "currency",
    currency,
    minimumFractionDigits: amount > 0 && amount < 10 ? 2 : 0,
    maximumFractionDigits: 2,
  }).format(amount);
}

export function payLabel(campaign: Campaign) {
  return campaign.pool
    ? `${money(campaign.budget)} prize pool`
    : `${money(campaign.rate)} per 1K views`;
}

export function sourceLabel(source: string): string {
  if (source === "own") return "My Campaign";
  if (source === "contentrewards") return "Content Rewards";
  if (source === "whop") return "Whop";
  if (!source) return "Campaign";
  return source
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

export function membershipLabel(status: MembershipStatus, count = 0): string {
  if (status === "paid") return count > 0 ? `Paid · ${count} clip${count === 1 ? "" : "s"}` : "Paid";
  if (status === "approved") return count > 0 ? `Approved · ${count} clip${count === 1 ? "" : "s"}` : "Approved";
  if (status === "submitted") return count > 0 ? `Submitted · ${count} clip${count === 1 ? "" : "s"}` : "Submitted";
  return "Joined";
}

export function formatClipDuration(seconds?: number | null): string {
  if (!seconds || !Number.isFinite(seconds)) return "—";
  const total = Math.max(0, Math.round(seconds));
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return mins > 0 ? `${mins}m ${secs}s` : `${secs}s`;
}

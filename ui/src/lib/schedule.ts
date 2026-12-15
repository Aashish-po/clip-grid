/* Describe the data exchanged with the scheduling API.

The client fetches deliveries alongside available publishing accounts and
platform capabilities.
*/
import { apiFetch } from "./api";

export type DeliveryState =
  | "pending_review"
  | "scheduled"
  | "uploading"
  | "processing"
  | "published"
  | "failed"
  | "retry_wait"
  | "cancelled"
  | "deleted";

export interface Delivery {
  id: string;
  jobId: string;
  clipId: string;
  clipVersion: number;
  accountId: string;
  platform: string;
  state: DeliveryState;
  scheduledFor: string | null;
  publishedAt: string | null;
  decision: {
    allowed: boolean;
    code: string;
    message: string;
  };
  replayed: boolean;
}

export interface PublishingAccount {
  id: string;
  platform: string;
  displayName: string;
  publishingAvailable: boolean;
  reason: string;
}

export interface ScheduleCapabilities {
  platforms: { id: string; label: string; enabled: boolean }[];
  accounts: PublishingAccount[];
}

export interface ScheduleResponse {
  items: Delivery[];
  nextCursor: string | null;
  counts?: Record<string, number>;
  capabilities: ScheduleCapabilities;
}

export async function fetchSchedule(
  signal?: AbortSignal,
  limit = 100,
  cursor?: string,
  options?: { view: "priority"; state?: string },
): Promise<ScheduleResponse> {
  const query = new URLSearchParams({ limit: String(limit) });
  if (options) query.set("view", options.view);
  if (options?.state) query.set("state", options.state);
  if (cursor) query.set("cursor", cursor);
  return apiFetch<ScheduleResponse>(`/api/schedule?${query}`, { signal });
}

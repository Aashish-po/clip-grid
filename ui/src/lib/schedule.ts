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

export interface ScheduleCreateRequest {
  jobId: string;
  clipId: string;
  expectedClipVersion: number;
  accountIds: string[];
  scheduledFor: string;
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

export function createSchedule(
  request: ScheduleCreateRequest,
): Promise<{ items: Delivery[]; createdCount: number; replayedCount: number }> {
  return apiFetch("/api/schedule", {
    method: "POST",
    body: JSON.stringify(request),
  });
}

export function cancelSchedule(id: string): Promise<void> {
  return apiFetch<void>(`/api/schedule/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
}

export function approveSchedule(
  id: string,
  allowBelowMinimum = false,
): Promise<Delivery> {
  return apiFetch<Delivery>(`/api/schedule/${encodeURIComponent(id)}/approve`, {
    method: "POST",
    body: JSON.stringify({ allowBelowMinimum }),
  });
}

export function rescheduleDelivery(
  id: string,
  scheduledFor: string,
): Promise<Delivery> {
  return apiFetch<Delivery>(`/api/schedule/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify({ scheduledFor }),
  });
}

export function localDatetimeToISO(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    throw new Error("Choose a valid date and time.");
  }
  const toLocalValue = (instant: Date) =>
    [
      instant.getFullYear(),
      String(instant.getMonth() + 1).padStart(2, "0"),
      String(instant.getDate()).padStart(2, "0"),
    ].join("-") +
    `T${String(instant.getHours()).padStart(2, "0")}:${String(instant.getMinutes()).padStart(2, "0")}`;
  const localValue = toLocalValue(date);
  if (localValue !== value) {
    throw new Error("That local time does not exist because the clocks change. Choose another time.");
  }
  for (let offset = 15; offset <= 180; offset += 15) {
    if (
      toLocalValue(new Date(date.getTime() - offset * 60_000)) === value ||
      toLocalValue(new Date(date.getTime() + offset * 60_000)) === value
    ) {
      throw new Error("That local time occurs twice because the clocks change. Choose another time.");
    }
  }
  return date.toISOString();
}

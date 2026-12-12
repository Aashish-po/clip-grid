import { apiFetch } from "./api";

export type ManualRequestState = "queued" | "processing" | "completed" | "failed";

export interface LiveVerdict {
  /** Stream time (seconds) the check judged. */
  t: number;
  /** e.g. "Clipped: both judges agreed", "Skipped: nobody talking". */
  result: string;
  /** Words-judge score (0-100), when the check got that far. */
  transcript?: number | null;
  /** Reaction-judge score (0-100), when the check got that far. */
  reaction?: number | null;
  trigger?: string | null;
}

export interface LiveManualRequest {
  requestId: string;
  seconds: number;
  state: ManualRequestState;
  clipId: string | null;
  error?: string | null;
}

export interface LiveStatus {
  jobId: string;
  state: "recording" | "stopped" | "ended";
  isRecording: boolean;
  observedAt: string;
  elapsedSeconds: number;
  bufferSeconds: number;
  analysisEveryMin: number;
  autoClip?: boolean;
  pendingClips: number;
  level: number[];
  chat: number[];
  verdicts: LiveVerdict[];
  manualRequests: LiveManualRequest[];
  checks: number;
  skipped: number;
  tokens: number;
  words: number;
  limits: {
    maxClipSeconds: number;
    analysisEveryMinOptions: number[];
  };
}

export function fetchLiveStatus(
  streamId: string,
  signal?: AbortSignal,
): Promise<LiveStatus> {
  return apiFetch(`/api/live/streams/${encodeURIComponent(streamId)}/status`, {
    signal,
  });
}

export function requestLiveClip(
  jobId: string,
  seconds: number,
  requestId: string,
): Promise<{
  jobId: string;
  requestId: string;
  state: ManualRequestState;
  clipId: string | null;
  replayed: boolean;
}> {
  return apiFetch(`/api/live/streams/${encodeURIComponent(jobId)}/clip`, {
    method: "POST",
    body: JSON.stringify({ duration_sec: seconds, request_id: requestId }),
  }).then((data: any) => ({
    jobId: data?.job_id ?? data?.jobId ?? jobId,
    requestId,
    state: data?.status ?? data?.state ?? "queued",
    clipId: data?.clip_id ?? data?.clipId ?? null,
    replayed: Boolean(data?.replayed),
  }));
}

export function updateLiveSettings(
  jobId: string,
  analysisEveryMin: number,
): Promise<{ jobId: string; analysisEveryMin: number }> {
  return apiFetch(`/api/live/${encodeURIComponent(jobId)}/settings`, {
    method: "PATCH",
    body: JSON.stringify({ analysisEveryMin }),
  });
}

export interface LiveAiSettings {
  ai_every_min: number;
  auto_clip: boolean;
  min_score: number;
}

export function updateLiveAiSettings(
  streamId: string,
  patch: Partial<LiveAiSettings>,
): Promise<{ ok: boolean; settings: LiveAiSettings }> {
  return apiFetch(`/api/live/streams/${encodeURIComponent(streamId)}/ai-settings`, {
    method: "PATCH",
    body: JSON.stringify(patch),
  });
}

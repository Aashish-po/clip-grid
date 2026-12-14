import { apiFetch } from "../lib/api";
import { createSchedule, type Delivery } from "../lib/schedule";

interface Clip {
  key: string;
  id: string;
  jobId: string;
  version?: number;
  title?: string;
  hook?: string;
}

type Outcome = { items: Delivery[] } | { error: string };
const batchSize = 20;

async function submit(clips: Clip[], accountIds: string[], time: string): Promise<Outcome[]> {
  const selection = clips.map(({ jobId, id, version }) => ({
    jobId, clipId: id, expectedClipVersion: version ?? 0,
  }));
  if (selection.length > 1) {
    const response = await apiFetch<{ outcomes: Outcome[] }>("/api/schedule/batch", {
      method: "POST",
      body: JSON.stringify({ clips: selection, accountIds, scheduledFor: time || null }),
    });
    return response.outcomes;
  }
  const clip = selection[0];
  if (time) return [await createSchedule({ ...clip, accountIds, scheduledFor: time })];
  const { deliveries } = await apiFetch<{ deliveries: Delivery[] }>(
    `/api/jobs/${encodeURIComponent(clip.jobId)}/clips/${encodeURIComponent(clip.clipId)}/post`,
    { method: "POST", body: JSON.stringify({ accountIds, expectedClipVersion: clip.expectedClipVersion }) },
  );
  return [{ items: deliveries }];
}

export async function queueClips(clips: Clip[], accountIds: string[], time: string) {
  const results: Delivery[] = [];
  const failures = new Map<string, string>();
  for (let i = 0; i < clips.length; i += batchSize) {
    const batch = clips.slice(i, i + batchSize);
    let outcomes: Outcome[];
    try {
      outcomes = await submit(batch, accountIds, time);
    } catch (error) {
      const message = error instanceof Error ? error.message : "Check the schedule before retrying.";
      outcomes = batch.map(() => ({ error: message }));
    }
    batch.forEach((clip, index) => {
      const outcome = outcomes[index];
      if (outcome && "items" in outcome) results.push(...outcome.items);
      else failures.set(clip.key, [clip.title || clip.hook || clip.id,
        outcome?.error || "Check the schedule before retrying."].join(": "));
    });
  }
  return { results, failures };
}

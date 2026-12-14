import { expect, it, vi } from "vitest";
import { apiFetch } from "../lib/api";
import { queueClips } from "./queueClips";

vi.mock("../lib/api", () => ({ apiFetch: vi.fn() }));

it("sends ordered batches and keeps only unsuccessful clips selected", async () => {
  const clips = Array.from({ length: 22 }, (_, i) => ({
    jobId: "video123", key: "key" + i, id: String(i), version: i,
  }));
  const requests: number[] = [];
  vi.mocked(apiFetch).mockImplementation(async (url, options) => {
    expect(url).toBe("/api/schedule/batch");
    const body = JSON.parse(String(options?.body));
    expect(body.scheduledFor).toBeNull();
    requests.push(body.clips.length);
    return { outcomes: body.clips.map(({ clipId }: { clipId: string }) =>
      clipId === "1" ? { error: "Still rendering" } : { items: [{ id: clipId }] },
    ) };
  });
  const { results, failures } = await queueClips(clips, ["yt_1"], "");
  expect(requests).toEqual([20, 2]);
  expect(results.map((item) => item.id)).toEqual(clips.filter((c) => c.id !== "1").map((c) => c.id));
  expect([...failures.keys()]).toEqual(["key1"]);
});
